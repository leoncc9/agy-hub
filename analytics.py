"""Quota analytics engine: pool equivalent value, deduction ratios, cache billing structure, and model capacity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from collectors import is_transient_sync_error
from db import Database, is_cycle_active, is_no_5h_free_tier, is_reset_active, parse_iso, utc_now_iso
from pricing import DEFAULT_PRICING_RULES, get_rate_for_timestamp
from scheduler import circular_5h_distance_min, is_in_quiet_hours


RANGE_DAYS: dict[str, float | None] = {
    "current_5h": None,
    "current_cycle": None,
    "24h": 1.0,
    "7d": 7.0,
    "30d": 30.0,
    "all": None,
}

BASELINE_WINDOWS = ("today", "3d", "7d", "30d")


def _baseline_window_start_iso(window_key: str, now_utc: datetime) -> str:
    """Return UTC ISO lower bound for a local coding baseline window (today/3d/7d/30d)."""
    if window_key == "today":
        local_today = now_utc.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return local_today.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    days_map = {"3d": 3, "7d": 7, "30d": 30}
    days = days_map.get(window_key, 30)
    return (now_utc - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

# Fallback billing composition when zero transcript turns exist yet
DEFAULT_BILLING_MIX = {
    "cache_hit_rate": 0.924,
    "share_cache": 0.912,
    "share_input": 0.075,
    "share_output": 0.013,
    "is_measured": False,
}


def _is_excluded_from_local_baseline(acc: dict[str, Any]) -> bool:
    """Return True for remote non-coding accounts that contribute quota
    to pool totals without diluting the local/WSL 30-day coding cache-hit baseline."""
    cfg = acc.get("transport_config") or {}
    if "exclude_from_local_baseline" in cfg and cfg["exclude_from_local_baseline"] is not None:
        return bool(cfg["exclude_from_local_baseline"])
    return acc.get("transport") == "instabox"


def _placeholders(n: int) -> str:
    return ",".join(["?"] * n)


def _confidence_label(weekly_deduction: float, turns: int, mode: str) -> dict[str, str]:
    if weekly_deduction <= 0.0001:
        return {"level": "none", "label": "待采集"}
    if mode == "delta" and weekly_deduction >= 0.50 and turns >= 200:
        return {"level": "high", "label": "高置信度"}
    if weekly_deduction >= 0.20 and turns >= 100:
        return {"level": "high", "label": "高置信度"}
    if weekly_deduction >= 0.05 and turns >= 20:
        return {"level": "medium", "label": "中置信度"}
    return {"level": "low", "label": "初测估算"}


def _local_day_utc_bounds(day_str: str) -> tuple[str, str] | None:
    """Convert a local calendar date `YYYY-MM-DD` into half-open UTC ISO bounds `[start, end)`."""
    s = (day_str or "").strip()
    if len(s) != 10:
        return None
    try:
        y, m, d = int(s[0:4]), int(s[5:7]), int(s[8:10])
        if s[4] != "-" or s[7] != "-":
            return None
        local_start = datetime(y, m, d, 0, 0, 0).astimezone()
        local_end = (datetime(y, m, d, 0, 0, 0) + timedelta(days=1)).astimezone()
    except (ValueError, OSError):
        return None
    start_utc = local_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    end_utc = local_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return start_utc, end_utc


def compute_dashboard_analytics(
    db: Database,
    account_ids: list[str] | None = None,
    time_range: str = "7d",
    pool_group: str = "gemini",
    detail_day: str | None = None,
    baseline_window: str = "30d",
) -> dict[str, Any]:
    """Compute all KPI cards, equivalent model capacity table, account states, and trend series."""
    now = datetime.now(timezone.utc)
    now_iso = utc_now_iso()
    settings = db.get_all_settings()
    pricing_rules = settings.get("pricing_rules") or DEFAULT_PRICING_RULES

    all_accounts = db.list_accounts()
    latest_snaps = db.get_latest_snapshots_map()

    if account_ids:
        selected_set = set(account_ids)
        scoped_accounts = [a for a in all_accounts if a["id"] in selected_set]
    else:
        # Default scope: all enabled accounts (or all if none enabled)
        enabled_accs = [a for a in all_accounts if a["enabled"]]
        scoped_accounts = enabled_accs if enabled_accs else all_accounts

    scoped_ids = [a["id"] for a in scoped_accounts]
    if not scoped_ids:
        scoped_ids = [a["id"] for a in all_accounts]

    # Determine start timestamp for selected range
    range_key = time_range if time_range in RANGE_DAYS else "7d"
    range_days = RANGE_DAYS[range_key]
    range_start_iso = ""
    if range_days is not None:
        range_start_iso = (now - timedelta(days=range_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    weekly_pool_col = "gemini_weekly" if pool_group == "gemini" else "p3_weekly"
    h5_pool_col = "gemini_5h" if pool_group == "gemini" else "p3_5h"
    w_rem_col = f"{weekly_pool_col}_rem"
    w_rst_col = f"{weekly_pool_col}_reset"
    h5_rem_col = f"{h5_pool_col}_rem"
    h5_rst_col = f"{h5_pool_col}_reset"

    def _effective_cycle_start_iso(
        aid: str, pool_col: str, nominal_start_iso: str, upper_ts_iso: str
    ) -> str:
        """Advance cycle start past any mid-cycle bonus/promotional reset (same reset_time, quota refilled)."""
        rows = db.query_rows(
            """
            SELECT from_ts, to_ts, curr_rem
            FROM quota_deltas
            WHERE account_id = ? AND pool = ? AND reset_detected = 1
              AND to_ts > ? AND to_ts <= ?
            ORDER BY to_ts DESC, id DESC
            LIMIT 1
            """,
            (aid, pool_col, nominal_start_iso, upper_ts_iso),
        )
        if not rows:
            return nominal_start_iso
        r = rows[0]
        curr_rem_f = float(r["curr_rem"] if r["curr_rem"] is not None else 0.0)
        cand = str(r["to_ts"] or "") if curr_rem_f >= 0.995 else str(r["from_ts"] or "")
        return cand if (cand and cand > nominal_start_iso) else nominal_start_iso

    def _account_window_start_iso(aid: str, snap: dict[str, Any] | None) -> str | None:
        """Return UTC ISO lower bound for an account under the selected time_range.

        For `current_cycle` and `current_5h`, every account MUST use its own active
        reset window (adjusted for any mid-cycle bonus refill) rather than a shared pool
        minimum; returns None when the account's current cycle is dormant/untouched (100%)
        or expired (0 spend in current cycle). Returns "" for unbounded `all` range.
        """
        if range_key == "current_5h":
            if snap and is_cycle_active(snap.get(h5_rem_col), snap.get(h5_rst_col), now):
                rst_dt = parse_iso(snap.get(h5_rst_col))
                if rst_dt:
                    nom = (rst_dt - timedelta(hours=5, seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    return _effective_cycle_start_iso(aid, h5_pool_col, nom, snap["captured_at"])
            return None
        if range_key == "current_cycle":
            if snap and is_cycle_active(snap.get(w_rem_col), snap.get(w_rst_col), now):
                rst_dt = parse_iso(snap.get(w_rst_col))
                if rst_dt:
                    nom = (rst_dt - timedelta(days=7, seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    return _effective_cycle_start_iso(aid, weekly_pool_col, nom, snap["captured_at"])
            return None
        return range_start_iso

    # ---- 1. Aggregate Usage Events across selected range (for cache structure & total window stats) ----
    if range_key in ("current_5h", "current_cycle"):
        per_acc_clauses: list[str] = []
        ev_params: list[Any] = [pool_group]
        for aid in scoped_ids:
            acc_start = _account_window_start_iso(aid, latest_snaps.get(aid))
            if acc_start is not None:
                per_acc_clauses.append("(account_id = ? AND ts >= ?)")
                ev_params.extend([aid, acc_start])
        if per_acc_clauses:
            ev_where = f"pool_group = ? AND ({' OR '.join(per_acc_clauses)})"
        else:
            ev_where = "1 = 0"
            ev_params = []
    else:
        ph = _placeholders(len(scoped_ids))
        ev_params = [*scoped_ids, pool_group]
        ev_where = f"account_id IN ({ph}) AND pool_group = ?"
        if range_start_iso:
            ev_where += " AND ts >= ?"
            ev_params.append(range_start_iso)

    agg_rows = db.query_rows(
        f"""
        SELECT
            COUNT(*) AS turns,
            COALESCE(SUM(input_tokens), 0) AS input_tokens,
            COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
            COALESCE(SUM(output_tokens), 0) AS output_tokens,
            COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM usage_events
        WHERE {ev_where}
        """,
        tuple(ev_params),
    )
    agg = agg_rows[0] if agg_rows else {}
    turns = int(agg.get("turns") or 0)
    in_tok = int(agg.get("input_tokens") or 0)
    ca_tok = int(agg.get("cache_read_tokens") or 0)
    out_tok = int(agg.get("output_tokens") or 0)
    total_tokens = in_tok + ca_tok + out_tok
    window_cost_usd = float(agg.get("cost_usd") or 0.0)

    # ---- 2. Cache Hit Rate & Billing Structure (Window + Stable 30d/14d Local Coding Baseline) ----
    # Require >= 5 turns and >= 500K tokens to treat window cache mix as representative
    # (prevents 1-2 cold check-in pings with 0% cache from distorting capacity estimates).
    recent_14d = (now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    scoped_is_excluded_bot = (
        all(_is_excluded_from_local_baseline(a) for a in scoped_accounts)
        if scoped_accounts
        else False
    )
    coding_ids = [
        a["id"]
        for a in all_accounts
        if a["enabled"] and not _is_excluded_from_local_baseline(a)
    ]

    def _query_mix(acc_list: list[str] | None, since_iso: str) -> tuple[int, int, int, int]:
        w_parts = ["pool_group = ?"]
        params: list[Any] = [pool_group]
        if acc_list:
            w_parts.append(f"account_id IN ({_placeholders(len(acc_list))})")
            params.extend(acc_list)
        if since_iso:
            w_parts.append("ts >= ?")
            params.append(since_iso)
        row = db.query_rows(
            f"""
            SELECT COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens
            FROM usage_events
            WHERE {' AND '.join(w_parts)}
            """,
            tuple(params),
        )[0]
        pi, pc, po = int(row["input_tokens"] or 0), int(row["cache_read_tokens"] or 0), int(row["output_tokens"] or 0)
        return pi, pc, po, pi + pc + po

    structure_source = "measured"
    structure_tokens = total_tokens
    mix_in, mix_ca, mix_out = in_tok, ca_tok, out_tok
    if total_tokens >= 500_000 and turns >= 5:
        input_total = in_tok + ca_tok
        cache_hit_rate = (ca_tok / input_total) if input_total > 0 else 0.0
        share_cache = ca_tok / total_tokens
        share_input = in_tok / total_tokens
        share_output = out_tok / total_tokens
        structure_measured = True
    else:
        # Priority 2: Selected account(s)' own recent 14d real turns (only if representative >= 500K tok)
        fb_in, fb_ca, fb_out, fb_tot = _query_mix(scoped_ids, recent_14d)
        fb_source = "self_recent"
        if fb_tot < 500_000:
            fb_tot = 0
        # Priority 3: Local/WSL coding accounts' recent 14d real turns (excludes remote bot/non-coding nodes)
        if fb_tot == 0 and not scoped_is_excluded_bot and coding_ids:
            fb_in, fb_ca, fb_out, fb_tot = _query_mix(coding_ids, recent_14d)
            fb_source = "local_recent"
            if fb_tot < 500_000:
                fb_tot = 0
        # Priority 4: Any pool-wide recent 14d turns, then all-time turns
        if fb_tot == 0:
            fb_in, fb_ca, fb_out, fb_tot = _query_mix(None, recent_14d)
            fb_source = "pool_measured"
        if fb_tot == 0:
            fb_in, fb_ca, fb_out, fb_tot = _query_mix(None, "")
            fb_source = "pool_measured"

        if fb_tot > 0:
            cache_hit_rate = (fb_ca / (fb_ca + fb_in)) if (fb_ca + fb_in) > 0 else 0.0
            share_cache = fb_ca / fb_tot
            share_input = fb_in / fb_tot
            share_output = fb_out / fb_tot
            mix_in, mix_ca, mix_out = fb_in, fb_ca, fb_out
            structure_measured = False
            structure_source = fb_source
            structure_tokens = fb_tot
        else:
            cache_hit_rate = DEFAULT_BILLING_MIX["cache_hit_rate"]
            share_cache = DEFAULT_BILLING_MIX["share_cache"]
            share_input = DEFAULT_BILLING_MIX["share_input"]
            share_output = DEFAULT_BILLING_MIX["share_output"]
            mix_in, mix_ca, mix_out = 0, 0, 0
            structure_measured = False
            structure_source = "preset"
            structure_tokens = 0

    # Configurable local coding baseline mix (today / 3d / 7d / 30d).
    # Excludes remote non-coding nodes from polluting local hit rate, while ALL enabled accounts
    # still contribute their full remaining quota to scope_weekly_rem_sum / scope_h5_rem_sum.
    b_win = baseline_window if baseline_window in BASELINE_WINDOWS else "30d"
    b_start_iso = _baseline_window_start_iso(b_win, now)
    recent_30d = _baseline_window_start_iso("30d", now)
    min_req_tokens = 50_000 if b_win == "today" else 500_000

    b_in, b_ca, b_out, b_tot = 0, 0, 0, 0
    b_source = f"pool_{b_win}"

    def _try_baseline(acc_list: list[str] | None, since_iso: str, source_tag: str, min_tok: int) -> bool:
        nonlocal b_in, b_ca, b_out, b_tot, b_source
        qi, qc, qo, qt = _query_mix(acc_list, since_iso)
        if qt >= min_tok:
            b_in, b_ca, b_out, b_tot = qi, qc, qo, qt
            b_source = source_tag
            return True
        return False

    matched_baseline = False
    if scoped_is_excluded_bot:
        matched_baseline = _try_baseline(scoped_ids, b_start_iso, f"self_{b_win}", min_req_tokens)
        if not matched_baseline and b_win != "30d":
            matched_baseline = _try_baseline(scoped_ids, recent_30d, "self_30d", 500_000)
        if not matched_baseline:
            matched_baseline = _try_baseline(scoped_ids, "", "self_all", 500_000)
    elif coding_ids:
        matched_baseline = _try_baseline(coding_ids, b_start_iso, f"local_{b_win}", min_req_tokens)
        if not matched_baseline and b_win != "30d":
            matched_baseline = _try_baseline(coding_ids, recent_30d, "local_30d", 500_000)
        if not matched_baseline:
            matched_baseline = _try_baseline(coding_ids, "", "local_all", 500_000)

    if not matched_baseline:
        matched_baseline = _try_baseline(None, b_start_iso, f"pool_{b_win}", min_req_tokens)
    if not matched_baseline and b_win != "30d":
        matched_baseline = _try_baseline(None, recent_30d, "pool_30d", 500_000)
    if not matched_baseline:
        matched_baseline = _try_baseline(None, "", "pool_all", 1)

    if matched_baseline and b_tot > 0:
        base_cache_hit = (b_ca / (b_ca + b_in)) if (b_ca + b_in) > 0 else 0.0
        base_share_cache = b_ca / b_tot
        base_share_input = b_in / b_tot
        base_share_output = b_out / b_tot
    else:
        base_cache_hit = DEFAULT_BILLING_MIX["cache_hit_rate"]
        base_share_cache = DEFAULT_BILLING_MIX["share_cache"]
        base_share_input = DEFAULT_BILLING_MIX["share_input"]
        base_share_output = DEFAULT_BILLING_MIX["share_output"]
        b_source = "preset"

    # ---- 3. Quota Deductions & Equivalent Pool Value Calibration ----
    # Only calibrate $/100% using accounts that actually report usage_events (so CLI-only/remote bot nodes
    # still count toward remaining capacity without diluting the spend/deduction ratio!).
    ev_acc_rows = db.query_rows(
        f"SELECT DISTINCT account_id FROM usage_events WHERE {ev_where}",
        tuple(ev_params),
    )
    cal_ids = [r["account_id"] for r in ev_acc_rows] or scoped_ids

    # Mode A: Per-account continuous multi-snapshot deltas (refund-aware net sum, aligned per account!)
    # Only applicable to rolling/all windows (`24h`/`7d`/`30d`/`all`); active-cycle views use Mode B.
    acc_w_deltas: dict[str, dict[str, Any]] = {}
    acc_h5_deltas: dict[str, dict[str, Any]] = {}
    if range_key not in ("current_cycle", "current_5h"):
        for aid in cal_ids:
            d_where = "account_id = ? AND pool = ?"
            w_dp: list[Any] = [aid, weekly_pool_col]
            h_dp: list[Any] = [aid, h5_pool_col]
            if range_start_iso:
                d_where += " AND to_ts >= ?"
                w_dp.append(range_start_iso)
                h_dp.append(range_start_iso)
            rw = db.query_rows(
                f"""
                SELECT COALESCE(SUM(delta_fraction), 0.0) AS total_delta,
                       MIN(CASE WHEN reset_detected = 1 AND ABS(delta_fraction) <= 1e-7 THEN NULL ELSE from_ts END) AS min_ts,
                       MAX(CASE WHEN reset_detected = 1 AND ABS(delta_fraction) <= 1e-7 THEN NULL ELSE to_ts END) AS max_ts,
                       COUNT(*) AS cnt
                FROM quota_deltas WHERE {d_where}
                """,
                tuple(w_dp),
            )[0]
            rh = db.query_rows(
                f"""
                SELECT COALESCE(SUM(delta_fraction), 0.0) AS total_delta,
                       MIN(CASE WHEN reset_detected = 1 AND ABS(delta_fraction) <= 1e-7 THEN NULL ELSE from_ts END) AS min_ts,
                       MAX(CASE WHEN reset_detected = 1 AND ABS(delta_fraction) <= 1e-7 THEN NULL ELSE to_ts END) AS max_ts,
                       COUNT(*) AS cnt
                FROM quota_deltas WHERE {d_where}
                """,
                tuple(h_dp),
            )[0]
            # Ignore tiny <0.2% check-in ping deltas so they don't inject noise into $/100% calibration
            if float(rw["total_delta"] or 0.0) >= 0.002 and rw["min_ts"] and rw["max_ts"]:
                acc_w_deltas[aid] = rw
            if float(rh["total_delta"] or 0.0) >= 0.002 and rh["min_ts"] and rh["max_ts"]:
                acc_h5_deltas[aid] = rh

    delta_w_total = 0.0
    delta_h5_total = 0.0
    aligned_cost = 0.0
    aligned_turns = 0
    for aid, rw in acc_w_deltas.items():
        al = db.query_rows(
            """
            SELECT COUNT(*) AS turns, COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_events
            WHERE account_id = ? AND pool_group = ? AND ts >= ? AND ts <= ?
            """,
            (aid, pool_group, rw["min_ts"], rw["max_ts"]),
        )[0]
        c = float(al["cost_usd"] or 0.0)
        if c > 0:
            delta_w_total += float(rw["total_delta"] or 0.0)
            if aid in acc_h5_deltas:
                delta_h5_total += float(acc_h5_deltas[aid]["total_delta"] or 0.0)
            aligned_cost += c
            aligned_turns += int(al["turns"] or 0)

    # Mode B: Current-cycle bootstrap (aligns active cycle usage_events with (1 - remaining_fraction))
    # Two-tier calibration thresholds:
    # - Reliable tier (>=15% weekly / >=25% 5h): immune to Google's transient ~1% pre-reservation holds
    #   and small switch-boundary offsets; preferred for pool calibration and single-account self-calibration.
    # - Early fallback tier (>=5% weekly / >=15% 5h): used ONLY when no account in the same tier has
    #   reached reliable calibration yet (e.g. brand-new Day-0 user).
    RELIABLE_CAL_W_DED = 0.15
    RELIABLE_CAL_W_TURNS = 30
    RELIABLE_CAL_W_COST = 10.0
    RELIABLE_CAL_H5_DED = 0.25
    RELIABLE_CAL_H5_TURNS = 20
    RELIABLE_CAL_H5_COST = 5.0

    EARLY_CAL_W_DED = 0.05
    EARLY_CAL_W_TURNS = 10
    EARLY_CAL_W_COST = 3.0
    EARLY_CAL_H5_DED = 0.15
    EARLY_CAL_H5_TURNS = 10
    EARLY_CAL_H5_COST = 3.0

    MIN_H5_WEEKLY_RATIO = 2.5
    MAX_H5_WEEKLY_RATIO = 6.0
    CYCLE_BOUNDARY_GRACE_SEC = 30

    def _collect_active_cycle_samples(target_ids: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "scope_w_ded": 0.0,
            "scope_w_cost": 0.0,
            "scope_w_turns": 0,
            "scope_h5_ded": 0.0,
            "scope_h5_cost": 0.0,
            "scope_h5_turns": 0,
            "w_samples": [],
            "h5_samples": [],
        }
        for aid in target_ids:
            snap = latest_snaps.get(aid)
            if not snap:
                continue
            # Never let a downgraded Free-tier account (tiny weekly pool, no 5h bucket) skew Pro valuation
            if len(target_ids) > 1 and is_no_5h_free_tier(snap):
                continue
            # Weekly active cycle
            w_rem = snap.get(w_rem_col)
            w_rst = snap.get(w_rst_col)
            if w_rem is not None and is_cycle_active(w_rem, w_rst, now):
                w_used = max(0.0, 1.0 - min(1.0, float(w_rem)))
                out["scope_w_ded"] += w_used
                rst_dt = parse_iso(w_rst)
                if rst_dt and w_used > 1e-5:
                    w_nom = (rst_dt - timedelta(days=7, seconds=CYCLE_BOUNDARY_GRACE_SEC)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    w_start = _effective_cycle_start_iso(aid, weekly_pool_col, w_nom, snap["captured_at"])
                    r = db.query_rows(
                        """
                        SELECT COUNT(*) AS turns, COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                        FROM usage_events
                        WHERE account_id = ? AND pool_group = ? AND ts >= ? AND ts <= ?
                        """,
                        (aid, pool_group, w_start, snap["captured_at"]),
                    )[0]
                    rcost = float(r["cost_usd"] or 0.0)
                    rturns = int(r["turns"] or 0)
                    if rcost > 0:
                        out["scope_w_cost"] += rcost
                        out["scope_w_turns"] += rturns
                    out["w_samples"].append((w_used, rcost, rturns))
            # 5h active cycle
            h5_rem = snap.get(h5_rem_col)
            h5_rst = snap.get(h5_rst_col)
            if h5_rem is not None and is_cycle_active(h5_rem, h5_rst, now):
                h5_used = max(0.0, 1.0 - min(1.0, float(h5_rem)))
                out["scope_h5_ded"] += h5_used
                rst_dt = parse_iso(h5_rst)
                if rst_dt and h5_used > 1e-5:
                    h5_nom = (rst_dt - timedelta(hours=5, seconds=CYCLE_BOUNDARY_GRACE_SEC)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    h5_start = _effective_cycle_start_iso(aid, h5_pool_col, h5_nom, snap["captured_at"])
                    r = db.query_rows(
                        """
                        SELECT COUNT(*) AS turns, COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                        FROM usage_events
                        WHERE account_id = ? AND pool_group = ? AND ts >= ? AND ts <= ?
                        """,
                        (aid, pool_group, h5_start, snap["captured_at"]),
                    )[0]
                    rcost = float(r["cost_usd"] or 0.0)
                    rturns = int(r["turns"] or 0)
                    if rcost > 0:
                        out["scope_h5_cost"] += rcost
                        out["scope_h5_turns"] += rturns
                    out["h5_samples"].append((h5_used, rcost, rturns))
        return out

    def _calibrate_from_samples(
        samples: dict[str, Any],
        min_w_ded: float,
        min_w_turns: int,
        min_w_cost: float,
        min_h5_ded: float,
        min_h5_turns: int,
        min_h5_cost: float,
    ) -> tuple[float | None, float | None, float, float, int]:
        w_ded = 0.0
        w_cost = 0.0
        w_turns = 0
        for ded, cost, t in samples["w_samples"]:
            if ded >= min_w_ded and t >= min_w_turns and cost >= min_w_cost:
                w_ded += ded
                w_cost += cost
                w_turns += t
        w_val = (w_cost / w_ded) if (w_ded >= min_w_ded and w_cost >= min_w_cost) else None

        # Per-account ratio guard on 5h samples prevents a single distorted account from skewing pooled 5h value
        h5_ded = 0.0
        h5_cost = 0.0
        for ded, cost, t in samples["h5_samples"]:
            if ded >= min_h5_ded and t >= min_h5_turns and cost >= min_h5_cost:
                acc_h5_val = cost / ded
                if w_val is not None and not (MIN_H5_WEEKLY_RATIO <= (w_val / acc_h5_val) <= MAX_H5_WEEKLY_RATIO):
                    continue
                h5_ded += ded
                h5_cost += cost
        h5_val = (h5_cost / h5_ded) if (h5_ded >= min_h5_ded and h5_cost >= min_h5_cost) else None
        if h5_val is None and w_val is not None:
            h5_val = w_val / 4.0
        return w_val, h5_val, w_ded, h5_ded, w_turns

    scoped_samples = _collect_active_cycle_samples(scoped_ids)
    scope_active_w_ded = scoped_samples["scope_w_ded"]
    scope_active_w_cost = scoped_samples["scope_w_cost"]
    scope_active_w_turns = scoped_samples["scope_w_turns"]
    scope_active_h5_ded = scoped_samples["scope_h5_ded"]
    scope_active_h5_cost = scoped_samples["scope_h5_cost"]
    scope_active_h5_turns = scoped_samples["scope_h5_turns"]

    rel_w_val, rel_h5_val, boot_w_ded, boot_h5_ded, boot_w_turns = _calibrate_from_samples(
        scoped_samples,
        RELIABLE_CAL_W_DED,
        RELIABLE_CAL_W_TURNS,
        RELIABLE_CAL_W_COST,
        RELIABLE_CAL_H5_DED,
        RELIABLE_CAL_H5_TURNS,
        RELIABLE_CAL_H5_COST,
    )

    # Decide calibration source:
    # Tier 1: Scoped reliable Delta Mode or Bootstrap (>=15% weekly, >=$10, >=30 turns)
    # Tier 2: Same-tier pool reliable baseline (`tier_fallback`) when filtered scope hasn't reached Tier 1 yet
    # Tier 3: Early bootstrap (>=5% weekly, >=$3, >=10 turns) ONLY when no account in the tier has reliable data yet
    calibration_mode = "bootstrap"
    cal_weekly_ded = boot_w_ded
    cal_h5_ded = boot_h5_ded
    cal_turns = boot_w_turns or turns
    display_cost_usd = window_cost_usd
    display_weekly_ded = scope_active_w_ded
    display_h5_ded = scope_active_h5_ded
    display_turns = turns

    weekly_pool_value_usd: float | None = None
    h5_pool_value_usd: float | None = None
    ratio_5h_to_weekly: float | None = None

    use_delta_mode = (
        range_key not in ("current_cycle", "current_5h")
        and delta_w_total >= RELIABLE_CAL_W_DED
        and aligned_cost >= RELIABLE_CAL_W_COST
        and aligned_turns >= RELIABLE_CAL_W_TURNS
        and delta_w_total >= (boot_w_ded * 0.85)
    )

    if use_delta_mode:
        calibration_mode = "delta"
        cal_weekly_ded = delta_w_total
        cal_h5_ded = delta_h5_total
        cal_turns = aligned_turns
        weekly_pool_value_usd = aligned_cost / delta_w_total
        if delta_h5_total >= RELIABLE_CAL_H5_DED:
            cand_ratio = delta_h5_total / delta_w_total
            if MIN_H5_WEEKLY_RATIO <= cand_ratio <= MAX_H5_WEEKLY_RATIO:
                h5_pool_value_usd = aligned_cost / delta_h5_total
                ratio_5h_to_weekly = cand_ratio
        if h5_pool_value_usd is None:
            h5_pool_value_usd = weekly_pool_value_usd / 4.0
            ratio_5h_to_weekly = 4.0
    elif rel_w_val is not None:
        calibration_mode = "bootstrap"
        weekly_pool_value_usd = rel_w_val
        h5_pool_value_usd = rel_h5_val
        if weekly_pool_value_usd and h5_pool_value_usd and h5_pool_value_usd > 0:
            ratio_5h_to_weekly = weekly_pool_value_usd / h5_pool_value_usd

    # Tier 2: Borrow calibrated same-tier baseline from the pool when filtered scope has insufficient burn
    pool_samples: dict[str, Any] | None = None
    if weekly_pool_value_usd is None and account_ids is not None:
        scoped_tiers = {a.get("tier") or "Pro" for a in scoped_accounts}
        same_tier_ids = [
            a["id"]
            for a in all_accounts
            if a["enabled"] and (not scoped_tiers or (a.get("tier") or "Pro") in scoped_tiers)
        ] or [a["id"] for a in all_accounts if a["enabled"]]
        pool_samples = _collect_active_cycle_samples(same_tier_ids)
        fb_w_val, fb_h5_val, _, _, _ = _calibrate_from_samples(
            pool_samples,
            RELIABLE_CAL_W_DED,
            RELIABLE_CAL_W_TURNS,
            RELIABLE_CAL_W_COST,
            RELIABLE_CAL_H5_DED,
            RELIABLE_CAL_H5_TURNS,
            RELIABLE_CAL_H5_COST,
        )
        if fb_w_val is not None:
            calibration_mode = "tier_fallback"
            weekly_pool_value_usd = fb_w_val
            h5_pool_value_usd = fb_h5_val
            if weekly_pool_value_usd and h5_pool_value_usd and h5_pool_value_usd > 0:
                ratio_5h_to_weekly = weekly_pool_value_usd / h5_pool_value_usd

    # Tier 3: Early-bootstrap fallback ONLY when zero accounts in the tier have reached reliable calibration yet
    if weekly_pool_value_usd is None:
        ew_val, eh5_val, ew_ded, eh5_ded, ew_turns = _calibrate_from_samples(
            scoped_samples,
            EARLY_CAL_W_DED,
            EARLY_CAL_W_TURNS,
            EARLY_CAL_W_COST,
            EARLY_CAL_H5_DED,
            EARLY_CAL_H5_TURNS,
            EARLY_CAL_H5_COST,
        )
        if ew_val is not None:
            calibration_mode = "bootstrap"
            cal_weekly_ded = ew_ded
            cal_h5_ded = eh5_ded
            cal_turns = ew_turns
            weekly_pool_value_usd = ew_val
            h5_pool_value_usd = eh5_val
            if weekly_pool_value_usd and h5_pool_value_usd and h5_pool_value_usd > 0:
                ratio_5h_to_weekly = weekly_pool_value_usd / h5_pool_value_usd
        elif pool_samples is not None:
            fb_ew_val, fb_eh5_val, _, _, _ = _calibrate_from_samples(
                pool_samples,
                EARLY_CAL_W_DED,
                EARLY_CAL_W_TURNS,
                EARLY_CAL_W_COST,
                EARLY_CAL_H5_DED,
                EARLY_CAL_H5_TURNS,
                EARLY_CAL_H5_COST,
            )
            if fb_ew_val is not None:
                calibration_mode = "tier_fallback"
                weekly_pool_value_usd = fb_ew_val
                h5_pool_value_usd = fb_eh5_val
                if weekly_pool_value_usd and h5_pool_value_usd and h5_pool_value_usd > 0:
                    ratio_5h_to_weekly = weekly_pool_value_usd / h5_pool_value_usd

    # Finalize window display stats cleanly after calibration value is resolved
    if calibration_mode == "delta":
        # Keep window_cost_usd / turns aligned to the full selected time window (never shrink to a sub-slice)
        display_cost_usd = max(window_cost_usd, aligned_cost)
        display_weekly_ded = delta_w_total
        display_h5_ded = delta_h5_total
        display_turns = max(turns, aligned_turns)
    elif range_key == "current_5h":
        display_cost_usd = scope_active_h5_cost if scope_active_h5_cost > 0 else window_cost_usd
        display_turns = scope_active_h5_turns if scope_active_h5_cost > 0 else turns
        display_h5_ded = scope_active_h5_ded
        # Never leak whole-week cumulative deduction into current_5h view when 5h burn is 0!
        if scope_active_h5_cost > 0 and weekly_pool_value_usd and weekly_pool_value_usd > 0:
            display_weekly_ded = scope_active_h5_cost / weekly_pool_value_usd
        elif display_h5_ded > 0 and ratio_5h_to_weekly and ratio_5h_to_weekly > 0:
            display_weekly_ded = display_h5_ded / ratio_5h_to_weekly
            if display_cost_usd <= 0 and h5_pool_value_usd:
                display_cost_usd = display_h5_ded * h5_pool_value_usd
        else:
            display_weekly_ded = 0.0
    elif range_key == "current_cycle":
        if scope_active_w_cost > 0:
            display_cost_usd = scope_active_w_cost
            display_turns = scope_active_w_turns
        elif display_cost_usd <= 0 and display_weekly_ded > 0 and weekly_pool_value_usd:
            display_cost_usd = display_weekly_ded * weekly_pool_value_usd
    elif display_cost_usd <= 0 and display_weekly_ded > 0 and weekly_pool_value_usd:
        display_cost_usd = display_weekly_ded * weekly_pool_value_usd

    confidence = (
        {"level": "low", "label": "同档 Pro 参考"}
        if calibration_mode == "tier_fallback"
        else _confidence_label(cal_weekly_ded, cal_turns, calibration_mode)
    )

    # ---- 4. Remaining Quota Across Selected Scope ----
    # Note: for cached accounts whose 5h/weekly reset_time has ALREADY passed, remaining has refreshed to 100%!
    # When viewing the multi-account pool, exclude downgraded Free-tier accounts (no 5h bucket) so their
    # small Free weekly pool doesn't inflate Pro pool remaining totals.
    exclude_free_from_pool_sum = account_ids is None and any(
        latest_snaps.get(aid) and not is_no_5h_free_tier(latest_snaps.get(aid)) for aid in scoped_ids
    )
    scope_weekly_rem_sum = 0.0
    scope_h5_rem_sum = 0.0
    active_snap_accounts = 0
    for aid in scoped_ids:
        snap = latest_snaps.get(aid)
        if not snap:
            continue
        if exclude_free_from_pool_sum and is_no_5h_free_tier(snap):
            continue
        active_snap_accounts += 1
        if snap.get(w_rem_col) is not None:
            w_rst_dt = parse_iso(snap.get(w_rst_col))
            if w_rst_dt and w_rst_dt.year > 1971 and now >= w_rst_dt:
                scope_weekly_rem_sum += 1.0
            else:
                scope_weekly_rem_sum += max(0.0, min(1.0, float(snap[w_rem_col])))
        if snap.get(h5_rem_col) is not None:
            h5_rst_dt = parse_iso(snap.get(h5_rst_col))
            if h5_rst_dt and h5_rst_dt.year > 1971 and now >= h5_rst_dt:
                scope_h5_rem_sum += 1.0
            else:
                scope_h5_rem_sum += max(0.0, min(1.0, float(snap[h5_rem_col])))

    # ---- 5. Equivalent Model Token Capacity Table (Window Mix & Stable 30d Local Baseline) ----
    sorted_families = sorted(
        pricing_rules.items(), key=lambda kv: int(kv[1].get("order", 99))
    )

    def _build_capacity_table(s_in: float, s_out: float, s_ca: float) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for fam_key, fam_meta in sorted_families:
            if fam_meta.get("pool_group", "gemini") != pool_group:
                continue
            if not fam_meta.get("show_in_capacity_table", True):
                continue
            rate = get_rate_for_timestamp(fam_key, now_iso, pricing_rules)
            weighted_price = (
                s_in * rate.input_per_1m
                + s_out * rate.output_per_1m
                + s_ca * rate.cache_read_per_1m
            )
            weekly_cap = (
                (weekly_pool_value_usd / weighted_price) * 1_000_000.0
                if (weekly_pool_value_usd is not None and weighted_price > 0)
                else None
            )
            h5_cap = (
                (h5_pool_value_usd / weighted_price) * 1_000_000.0
                if (h5_pool_value_usd is not None and weighted_price > 0)
                else None
            )
            scope_rem_weekly_tokens = (
                weekly_cap * scope_weekly_rem_sum
                if (weekly_cap is not None and active_snap_accounts > 0)
                else None
            )
            scope_rem_h5_tokens = (
                h5_cap * scope_h5_rem_sum
                if (h5_cap is not None and active_snap_accounts > 0)
                else None
            )
            rows.append(
                {
                    "family": fam_key,
                    "display_name": fam_meta.get("display_name", fam_key),
                    "weighted_price_per_1m": round(weighted_price, 4),
                    "input_per_1m": rate.input_per_1m,
                    "output_per_1m": rate.output_per_1m,
                    "cache_read_per_1m": rate.cache_read_per_1m,
                    "weekly_capacity_tokens": weekly_cap,
                    "h5_capacity_tokens": h5_cap,
                    "scope_remaining_tokens": scope_rem_weekly_tokens,
                    "scope_remaining_h5_tokens": scope_rem_h5_tokens,
                }
            )
        return rows

    table_models = _build_capacity_table(share_input, share_output, share_cache)
    table_models_baseline = _build_capacity_table(base_share_input, base_share_output, base_share_cache)

    # ---- 6. Daily Spend & Model Breakdown for Charts (grouped by local calendar date) ----
    daily_rows = db.query_rows(
        f"""
        SELECT date(ts, 'localtime') AS day,
               COUNT(*) AS turns,
               COALESCE(SUM(input_tokens + cache_read_tokens + output_tokens), 0) AS total_tokens,
               COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM usage_events
        WHERE {ev_where}
        GROUP BY date(ts, 'localtime')
        ORDER BY day ASC
        """,
        tuple(ev_params),
    )

    model_rows = db.query_rows(
        f"""
        SELECT model_family,
               COUNT(*) AS turns,
               COALESCE(SUM(input_tokens), 0) AS input_tokens,
               COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
               COALESCE(SUM(output_tokens), 0) AS output_tokens,
               COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM usage_events
        WHERE {ev_where}
        GROUP BY model_family
        ORDER BY cost_usd DESC
        """,
        tuple(ev_params),
    )

    # Available local dates across the selected account scope & pool (for calendar dots & min/max)
    ph_scope = _placeholders(len(scoped_ids))
    avail_day_rows = db.query_rows(
        f"""
        SELECT DISTINCT date(ts, 'localtime') AS day
        FROM usage_events
        WHERE account_id IN ({ph_scope}) AND pool_group = ?
        ORDER BY day ASC
        """,
        tuple([*scoped_ids, pool_group]),
    )
    available_days = [str(r["day"]) for r in avail_day_rows if r.get("day")]
    available_date_bounds = {
        "min_day": available_days[0] if available_days else "",
        "max_day": available_days[-1] if available_days else "",
    }

    # Keep the daily trend chart rich (>=7 recent days) even when top time_range is a short window (24h/current_5h/current_cycle)
    chart_daily_series = daily_rows
    if len(daily_rows) < 7 and available_days:
        recent_start_day = available_days[-14] if len(available_days) >= 14 else available_days[0]
        rs_bounds = _local_day_utc_bounds(recent_start_day)
        if rs_bounds:
            chart_daily_series = db.query_rows(
                f"""
                SELECT date(ts, 'localtime') AS day,
                       COUNT(*) AS turns,
                       COALESCE(SUM(input_tokens + cache_read_tokens + output_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM usage_events
                WHERE account_id IN ({ph_scope}) AND pool_group = ? AND ts >= ?
                GROUP BY date(ts, 'localtime')
                ORDER BY day ASC
                """,
                tuple([*scoped_ids, pool_group, rs_bounds[0]]),
            )

    # Optional single-day drill-down (independent of top time_range so any historical date can be inspected)
    day_detail: dict[str, Any] | None = None
    day_bounds = _local_day_utc_bounds(detail_day or "")
    if detail_day and day_bounds is not None:
        day_str = detail_day.strip()
        d_start_utc, d_end_utc = day_bounds
        day_params = [*scoped_ids, pool_group, d_start_utc, d_end_utc]
        day_agg = db.query_rows(
            f"""
            SELECT COUNT(*) AS turns,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_events
            WHERE account_id IN ({ph_scope}) AND pool_group = ? AND ts >= ? AND ts < ?
            """,
            tuple(day_params),
        )[0]
        d_turns = int(day_agg["turns"] or 0)
        d_in = int(day_agg["input_tokens"] or 0)
        d_ca = int(day_agg["cache_read_tokens"] or 0)
        d_out = int(day_agg["output_tokens"] or 0)
        d_tot = d_in + d_ca + d_out
        d_cost = float(day_agg["cost_usd"] or 0.0)
        d_hit = round((d_ca / (d_ca + d_in)) * 100.0, 1) if (d_ca + d_in) > 0 else None

        day_models = db.query_rows(
            f"""
            SELECT model_family,
                   COUNT(*) AS turns,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_events
            WHERE account_id IN ({ph_scope}) AND pool_group = ? AND ts >= ? AND ts < ?
            GROUP BY model_family
            ORDER BY cost_usd DESC
            """,
            tuple(day_params),
        )

        # If selected date is not inside the visible last-14 bars, provide a 14-day context series containing it
        visible_day_set = {str(r.get("day") or "") for r in chart_daily_series[-14:]}
        context_series: list[dict[str, Any]] | None = None
        if day_str not in visible_day_set:
            sel_dt = datetime(int(day_str[0:4]), int(day_str[5:7]), int(day_str[8:10]))
            today_local = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            ctx_end_dt = min(today_local, sel_dt + timedelta(days=3))
            ctx_start_dt = ctx_end_dt - timedelta(days=13)
            if sel_dt < ctx_start_dt:
                ctx_start_dt = sel_dt
            c_start_b = _local_day_utc_bounds(ctx_start_dt.strftime("%Y-%m-%d"))
            c_end_b = _local_day_utc_bounds(ctx_end_dt.strftime("%Y-%m-%d"))
            if c_start_b and c_end_b:
                context_series = db.query_rows(
                    f"""
                    SELECT date(ts, 'localtime') AS day,
                           COUNT(*) AS turns,
                           COALESCE(SUM(input_tokens + cache_read_tokens + output_tokens), 0) AS total_tokens,
                           COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                    FROM usage_events
                    WHERE account_id IN ({ph_scope}) AND pool_group = ? AND ts >= ? AND ts < ?
                    GROUP BY date(ts, 'localtime')
                    ORDER BY day ASC
                    """,
                    tuple([*scoped_ids, pool_group, c_start_b[0], c_end_b[1]]),
                )

        day_detail = {
            "day": day_str,
            "turns": d_turns,
            "total_tokens": d_tot,
            "cost_usd": round(d_cost, 4),
            "cache_hit_rate_pct": d_hit,
            "billing_mix": {
                "share_cache": round(d_ca / d_tot, 4) if d_tot > 0 else 0.0,
                "share_input": round(d_in / d_tot, 4) if d_tot > 0 else 0.0,
                "share_output": round(d_out / d_tot, 4) if d_tot > 0 else 0.0,
                "input_tokens": d_in,
                "cache_read_tokens": d_ca,
                "output_tokens": d_out,
            },
            "model_breakdown": day_models,
            "context_series": context_series,
        }

    # ---- 7. Per-Account Enriched Pool Cards + Decoupled Local Host State ----
    local_state = db.get_local_host_state()
    active_local_id = local_state.get("active_account_id") or ""
    switch_suspected = bool(local_state.get("switch_suspected"))

    checkin_delay = int(settings.get("checkin_after_reset_delay_sec") or 60)
    enriched_accounts: list[dict[str, Any]] = []
    for acc in all_accounts:
        aid = acc["id"]
        snap = latest_snaps.get(aid)
        g5_rst = snap.get("gemini_5h_reset") if snap else ""
        gw_rst = snap.get("gemini_weekly_reset") if snap else ""
        g5_active = is_cycle_active(snap.get("gemini_5h_rem"), g5_rst, now) if snap else False
        gw_active = is_cycle_active(snap.get("gemini_weekly_rem"), gw_rst, now) if snap else False

        is_local_active = (aid == active_local_id) and not switch_suspected
        has_remote_node = acc["transport"] in ("wsl", "ssh", "docker", "instabox", "http_pull", "http_push")
        can_operate_now = acc["enabled"] and (is_local_active or acc["transport"] in ("wsl", "ssh", "docker", "instabox", "http_pull"))

        # Compute effective remaining % when cached reset_time already passed
        effective_snap = dict(snap) if snap else None
        if effective_snap:
            g5_dt = parse_iso(g5_rst)
            if g5_dt and g5_dt.year > 1971 and now >= g5_dt:
                effective_snap["gemini_5h_rem_effective"] = 1.0
                effective_snap["gemini_5h_expired"] = True
            else:
                effective_snap["gemini_5h_rem_effective"] = effective_snap.get("gemini_5h_rem")
                effective_snap["gemini_5h_expired"] = False
            gw_dt = parse_iso(gw_rst)
            if gw_dt and gw_dt.year > 1971 and now >= gw_dt:
                effective_snap["gemini_weekly_rem_effective"] = 1.0
            else:
                effective_snap["gemini_weekly_rem_effective"] = effective_snap.get("gemini_weekly_rem")

        no_5h_pool = is_no_5h_free_tier(snap)
        next_checkin_at = ""
        checkin_state = "unconfigured"
        if acc["enabled"] and snap:
            if no_5h_pool:
                checkin_state = "no_5h_pool"
            elif g5_active:
                rst_dt = parse_iso(g5_rst)
                if rst_dt:
                    next_checkin_at = (rst_dt + timedelta(seconds=checkin_delay)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                checkin_state = "active_cycle"
            else:
                checkin_state = "needs_checkin"
                next_checkin_at = now_iso if acc["checkin_enabled"] else ""
        elif acc["enabled"]:
            checkin_state = "pending_sync"

        # Account's own token spend in selected range (strictly per-account active cycle for current_cycle/current_5h)
        acc_start = _account_window_start_iso(aid, snap)
        if acc_start is None:
            acc_ev = {"turns": 0, "total_tokens": 0, "cost_usd": 0.0}
        else:
            acc_ev_where = "account_id = ? AND pool_group = ?"
            acc_ev_params: list[Any] = [aid, pool_group]
            if acc_start:
                acc_ev_where += " AND ts >= ?"
                acc_ev_params.append(acc_start)
            acc_ev = db.query_rows(
                f"""
                SELECT COUNT(*) AS turns,
                       COALESCE(SUM(input_tokens + cache_read_tokens + output_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM usage_events WHERE {acc_ev_where}
                """,
                tuple(acc_ev_params),
            )[0]

        last_log = db.get_last_checkin_log(aid, "gemini")
        fail_streak = int(acc.get("consecutive_failures") or 0)
        sync_err_text = str(acc.get("last_sync_error") or "")
        sync_error_severity = "none"
        if acc.get("last_sync_status") == "error" and sync_err_text:
            if fail_streak <= 1 and is_transient_sync_error(sync_err_text):
                sync_error_severity = "transient"
            else:
                sync_error_severity = "error"
        enriched_accounts.append(
            {
                **acc,
                "snapshot": effective_snap,
                "is_local_active": is_local_active,
                "has_remote_node": has_remote_node,
                "can_operate_now": can_operate_now,
                "gemini_5h_active": g5_active,
                "gemini_weekly_active": gw_active,
                "no_5h_pool": no_5h_pool,
                "checkin_state": checkin_state,
                "next_checkin_at": next_checkin_at,
                "sync_error_severity": sync_error_severity,
                "range_stats": {
                    "turns": int(acc_ev["turns"] or 0),
                    "total_tokens": int(acc_ev["total_tokens"] or 0),
                    "cost_usd": round(float(acc_ev["cost_usd"] or 0.0), 4),
                },
                "last_checkin_log": last_log,
            }
        )

    active_acc_obj = next((a for a in enriched_accounts if a["id"] == active_local_id), None)
    local_display_snap = (
        local_state.get("pending_snapshot")
        if switch_suspected and isinstance(local_state.get("pending_snapshot"), dict)
        else (local_state.get("last_snapshot") or (active_acc_obj["snapshot"] if active_acc_obj else None))
    )

    # Check if optional official agy statusLine reporter is installed
    cli_settings_path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    statusline_installed = False
    if cli_settings_path.is_file():
        try:
            import json as _json

            cli_cfg = _json.loads(cli_settings_path.read_text(encoding="utf-8"))
            cmd_str = str(((cli_cfg.get("statusLine") or {}).get("command") or ""))
            statusline_installed = "agy_hub_statusline" in cmd_str
        except Exception:
            pass

    local_host_payload = {
        "active_account_id": active_local_id,
        "active_account_name": active_acc_obj["name"] if active_acc_obj else "未绑定",
        "active_account_email": (active_acc_obj["email"] if active_acc_obj else "") or local_state.get("detected_email") or "",
        "detected_email": local_state.get("detected_email") or "",
        "plan_tier": local_state.get("plan_tier") or "Pro",
        "match_method": local_state.get("match_method") or "initial",
        "last_sync_at": local_state.get("last_sync_at") or "",
        "last_sync_status": local_state.get("last_sync_status") or "ready",
        "last_sync_error": local_state.get("last_sync_error") or "",
        "switch_suspected": switch_suspected,
        "switch_reason": local_state.get("switch_reason") or "",
        "switched_at": local_state.get("switched_at") or "",
        "snapshot": local_display_snap,
        "gemini_5h_active": is_cycle_active(local_display_snap.get("gemini_5h_rem"), local_display_snap.get("gemini_5h_reset"), now) if isinstance(local_display_snap, dict) else False,
        "statusline_installed": statusline_installed,
        "recent_sessions": db.list_local_sessions(limit=10),
    }

    # ---- 8. Smart Next-Account Switch Recommender ----
    scored_candidates: list[dict[str, Any]] = []
    for acc in enriched_accounts:
        if not acc["enabled"] or acc.get("no_5h_pool"):
            continue
        s = acc.get("snapshot")
        if not s:
            continue
        w_rem = float(s.get("gemini_weekly_rem_effective") if s.get("gemini_weekly_rem_effective") is not None else (s.get("gemini_weekly_rem") or 0.0))
        h5_rem = float(s.get("gemini_5h_rem_effective") if s.get("gemini_5h_rem_effective") is not None else (s.get("gemini_5h_rem") or 0.0))
        if w_rem <= 0.01 or h5_rem <= 0.01:
            continue

        score = 0.0
        reasons: list[str] = []

        # Factor 1: Expiring 5h pool with remaining burst quota (burn before free refill!)
        h5_dt = parse_iso(s.get("gemini_5h_reset"))
        if h5_dt and h5_dt.year > 1971 and h5_dt > now:
            hrs_left = (h5_dt - now).total_seconds() / 3600.0
            if h5_rem >= 0.15 and hrs_left <= 2.5:
                urgency = (2.5 - hrs_left) / 2.5
                score += 45.0 * h5_rem * (0.4 + 0.6 * urgency)
                reasons.append(f"5h 余量 {h5_rem*100:.0f}% 且 {hrs_left:.1f}h 后重置")
            else:
                score += 20.0 * h5_rem
        else:
            # Fresh 100% 5h pool ready to start
            score += 22.0 * h5_rem

        # Factor 2: Expiring weekly pool urgency (weekly_rem / days_left)
        w_dt = parse_iso(s.get("gemini_weekly_reset"))
        if w_dt and w_dt.year > 1971 and w_dt > now:
            days_left = max(0.25, (w_dt - now).total_seconds() / 86400.0)
            burn_rate_need = w_rem / days_left
            score += min(50.0, burn_rate_need * 35.0)
            if days_left <= 2.5 and w_rem >= 0.25:
                reasons.append(f"周池余 {w_rem*100:.0f}% 且 {days_left:.1f} 天后过期")
        else:
            score += 18.0 * w_rem
            if w_rem >= 0.99:
                reasons.append("100% 未激活")

        if not reasons:
            reasons.append(f"5h {h5_rem*100:.0f}% · 周池 {w_rem*100:.0f}%")

        scored_candidates.append(
            {
                "account_id": acc["id"],
                "account_name": acc["name"],
                "is_local_active": acc["is_local_active"],
                "score": round(score, 2),
                "weekly_rem_pct": round(w_rem * 100.0, 1),
                "h5_rem_pct": round(h5_rem * 100.0, 1),
                "reason": "，".join(reasons),
            }
        )

    scored_candidates.sort(key=lambda x: x["score"], reverse=True)
    best_overall = scored_candidates[0] if scored_candidates else None
    best_next = next((c for c in scored_candidates if not c["is_local_active"]), None)
    recommendation = {
        "best_overall": best_overall,
        "best_next_switch": best_next,
        "ranked": scored_candidates,
    }

    # ---- 9. Stagger Spacing Health Check & 5h Visual Timeline (mod 5h circular gap) ----
    stagger_enabled = bool(settings.get("stagger_enabled", True))
    target_gap_min = max(10, min(120, int(settings.get("stagger_min_gap_min", 60))))

    # Only accounts with auto check-in enabled participate in stagger spacing / cluster alerts,
    # while ALL active 5h accounts appear on `timeline_slots` for visual clarity.
    stagger_active_times: list[tuple[str, str, datetime]] = []
    timeline_slots: list[dict[str, Any]] = []
    for acc in enriched_accounts:
        s = acc.get("snapshot")
        if not (acc["enabled"] and s and is_cycle_active(s.get("gemini_5h_rem"), s.get("gemini_5h_reset"), now)):
            continue
        dt = parse_iso(s.get("gemini_5h_reset"))
        if not dt:
            continue
        rem_min = max(0.0, min(300.0, (dt - now).total_seconds() / 60.0))
        h5_rem_val = s.get("gemini_5h_rem_effective")
        if h5_rem_val is None:
            h5_rem_val = s.get("gemini_5h_rem")
        timeline_slots.append(
            {
                "account_id": acc["id"],
                "account_name": acc["name"],
                "reset_at": dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "remaining_min": round(rem_min, 1),
                "position_pct": round((rem_min / 300.0) * 100.0, 2),
                "h5_rem_pct": round(float(h5_rem_val or 0.0) * 100.0, 1),
                "is_local_active": bool(acc["is_local_active"]),
                "checkin_enabled": bool(acc["checkin_enabled"]),
            }
        )
        if acc["checkin_enabled"]:
            stagger_active_times.append((acc["id"], acc["name"], dt))

    timeline_slots.sort(key=lambda x: x["remaining_min"])

    min_pair_gap_min: float | None = None
    clustered_pair: list[str] = []
    for i in range(len(stagger_active_times)):
        for j in range(i + 1, len(stagger_active_times)):
            g = circular_5h_distance_min(stagger_active_times[i][2], stagger_active_times[j][2])
            if min_pair_gap_min is None or g < min_pair_gap_min:
                min_pair_gap_min = round(g, 1)
                clustered_pair = [stagger_active_times[i][1], stagger_active_times[j][1]]

    # Compute `stagger_wait_until` for dormant accounts whose auto check-in is currently deferred by stagger
    for acc in enriched_accounts:
        acc["stagger_wait_until"] = ""
        if not (
            stagger_enabled
            and acc["enabled"]
            and acc["checkin_enabled"]
            and not acc["gemini_5h_active"]
            and not acc.get("no_5h_pool")
        ):
            continue
        other_dts = [dt for oid, _, dt in stagger_active_times if oid != acc["id"]]
        if not other_dts:
            continue
        if all(circular_5h_distance_min(now + timedelta(hours=5), odt) >= target_gap_min for odt in other_dts):
            continue
        # Search forward in 1-minute increments across the 5h clock for the earliest valid stagger slot
        for offset_min in range(1, 301):
            cand_reset = now + timedelta(hours=5, minutes=offset_min)
            if all(circular_5h_distance_min(cand_reset, odt) >= target_gap_min for odt in other_dts):
                acc["stagger_wait_until"] = (now + timedelta(minutes=offset_min)).strftime("%Y-%m-%dT%H:%M:%SZ")
                break

    stagger_status = {
        "enabled": stagger_enabled,
        "target_gap_min": target_gap_min,
        "active_5h_count": len(stagger_active_times),
        "min_gap_min": min_pair_gap_min,
        "clustered": bool(min_pair_gap_min is not None and min_pair_gap_min < 30.0),
        "clustered_pair": clustered_pair,
        "quiet_hours_active": is_in_quiet_hours(settings),
        "timeline_slots": timeline_slots,
    }

    return {
        "generated_at": now_iso,
        "scope_account_ids": scoped_ids,
        "time_range": range_key,
        "pool_group": pool_group,
        "baseline_window": b_win,
        "calibration_mode": calibration_mode,
        "local_host": local_host_payload,
        "recommendation": recommendation,
        "stagger_status": stagger_status,
        "kpis": {
            "weekly_pool_value_usd": round(weekly_pool_value_usd, 2) if weekly_pool_value_usd is not None else None,
            "confidence": confidence,
            "h5_pool_value_usd": round(h5_pool_value_usd, 2) if h5_pool_value_usd is not None else None,
            "ratio_5h_to_weekly": round(ratio_5h_to_weekly, 2) if ratio_5h_to_weekly is not None else None,
            "window_cost_usd": round(display_cost_usd, 2),
            "window_weekly_deduction_pct": round(display_weekly_ded * 100.0, 1),
            "window_h5_deduction_pct": round(display_h5_ded * 100.0, 1),
            "window_turns": display_turns,
            "cache_hit_rate_pct": round(cache_hit_rate * 100.0, 1),
            "structure_measured": structure_measured,
            "structure_source": structure_source,
            "structure_tokens": structure_tokens,
            "total_tokens": total_tokens,
            "billing_mix": {
                "share_cache": round(share_cache, 4),
                "share_input": round(share_input, 4),
                "share_output": round(share_output, 4),
                "input_tokens": mix_in,
                "cache_read_tokens": mix_ca,
                "output_tokens": mix_out,
            },
            "baseline_mix": {
                "cache_hit_rate_pct": round(base_cache_hit * 100.0, 1),
                "share_cache": round(base_share_cache, 4),
                "share_input": round(base_share_input, 4),
                "share_output": round(base_share_output, 4),
                "tokens": b_tot,
                "source": b_source,
                "window": b_win,
                "fallback": not b_source.endswith(f"_{b_win}"),
            },
            "scope_weekly_rem_sum": round(scope_weekly_rem_sum, 4),
            "scope_h5_rem_sum": round(scope_h5_rem_sum, 4),
            "scope_account_count": len(scoped_ids),
            "active_snap_accounts": active_snap_accounts,
        },
        "capacity_table": table_models,
        "capacity_table_baseline": table_models_baseline,
        "daily_series": daily_rows,
        "chart_daily_series": chart_daily_series,
        "model_breakdown": model_rows,
        "available_days": available_days,
        "available_date_bounds": available_date_bounds,
        "day_detail": day_detail,
        "accounts": enriched_accounts,
        "settings": {
            "global_checkin_enabled": bool(settings.get("global_checkin_enabled", True)),
            "poll_interval_sec": int(settings.get("poll_interval_sec", 300)),
            "checkin_after_reset_delay_sec": checkin_delay,
            "checkin_jitter_min_sec": int(settings.get("checkin_jitter_min_sec", 30)),
            "checkin_jitter_max_sec": int(settings.get("checkin_jitter_max_sec", 180)),
            "checkin_cooldown_sec": int(settings.get("checkin_cooldown_sec", 1800)),
            "checkin_min_weekly_pct": float(settings.get("checkin_min_weekly_pct", 5.0)),
            "checkin_prompt": str(settings.get("checkin_prompt", "Reply with OK only.")),
            "stagger_enabled": bool(settings.get("stagger_enabled", True)),
            "stagger_min_gap_min": int(settings.get("stagger_min_gap_min", 60)),
            "quiet_hours_enabled": bool(settings.get("quiet_hours_enabled", False)),
            "quiet_hours_start": str(settings.get("quiet_hours_start", "01:00")),
            "quiet_hours_end": str(settings.get("quiet_hours_end", "06:00")),
            "alert_failure_threshold": int(settings.get("alert_failure_threshold", 3)),
            "alert_webhook_url": str(settings.get("alert_webhook_url", "")),
            "hub_api_token": str(settings.get("hub_api_token", "")),
        },
    }
