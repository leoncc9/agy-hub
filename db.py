"""SQLite storage layer for AGY Hub."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from pricing import DEFAULT_PRICING_RULES, compute_turn_cost_usd, merge_default_pricing_rules, normalize_model_family


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = ts.strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def is_reset_active(reset_iso: str | None, now: datetime | None = None) -> bool:
    """Return True if a reset timestamp represents a future date (non-epoch)."""
    dt = parse_iso(reset_iso)
    if dt is None or dt.year <= 1971:
        return False
    ref = now or datetime.now(timezone.utc)
    return dt > ref


def is_cycle_active(
    remaining_fraction: float | None,
    reset_iso: str | None,
    now: datetime | None = None,
) -> bool:
    """Return True iff the quota window is truly locked and counting down.

    Antigravity returns a rolling placeholder `reset_time = now + 5h` when a bucket
    is untouched at 100% (`remaining_fraction >= 0.999999`); that window has NOT
    entered its reset cycle yet and still needs a check-in to start ticking.
    """
    if remaining_fraction is not None and float(remaining_fraction) >= 0.999999:
        return False
    return is_reset_active(reset_iso, now)


def is_no_5h_free_tier(snap: dict[str, Any] | None) -> bool:
    """Return True when Google returned a weekly Gemini pool without any 5h bucket (e.g. Free tier)."""
    if not isinstance(snap, dict):
        return False
    return snap.get("gemini_weekly_rem") is not None and snap.get("gemini_5h_rem") is None


# Same-cycle promotional/holiday bonus resets (e.g. Google refilling quota back to ~100%
# WITHOUT changing reset_time) produce large upward jumps, unlike transient ~1-3% pre-hold refunds.
MID_CYCLE_RESET_MIN_JUMP = 0.08
MID_CYCLE_RESET_FULL_REM = 0.985
MID_CYCLE_RESET_FULL_JUMP = 0.045
DELTA_LOGIC_VERSION = 2


def compute_pool_delta(
    prev_rem: float | None,
    curr_rem: float | None,
    prev_reset: str,
    curr_reset: str,
) -> tuple[float, bool] | None:
    """Compute (delta_fraction, reset_detected) between consecutive snapshots of one quota pool.

    Distinguishes small transient Google pre-reservation refunds (<=4.5%, recorded as negative
    rebound deltas) from mid-cycle promotional/admin quota refills where remaining jumps back up
    sharply while `reset_time` stays unchanged (recorded as `reset_detected=True` so historical
    consumption is preserved rather than erased by a massive negative delta).
    """
    if prev_rem is None or curr_rem is None:
        return None
    # Clamp rare backend overfills (e.g. 1.0061 right after a bonus refill) to [0.0, 1.0]
    p_rem_f = min(1.0, max(0.0, float(prev_rem)))
    c_rem_f = min(1.0, max(0.0, float(curr_rem)))

    p_dt = parse_iso(prev_reset or "")
    c_dt = parse_iso(curr_reset or "")
    p_valid = p_dt is not None and p_dt.year > 1971
    c_valid = c_dt is not None and c_dt.year > 1971
    same_cycle = p_valid and c_valid and abs((c_dt - p_dt).total_seconds()) <= 120
    reset_moved_forward = p_valid and c_valid and (c_dt - p_dt).total_seconds() > 120
    # True dormant transitions require the dormant side to actually be near-full (>=98.5%);
    # otherwise a temporary blank reset_time while mid-cycle (e.g. weekly hit 0%) is NOT a reset!
    returned_to_dormant = p_valid and not c_valid and c_rem_f >= MID_CYCLE_RESET_FULL_REM and (c_rem_f - p_rem_f) > 0.005
    activated_from_dormant = (not p_valid) and c_valid and p_rem_f >= MID_CYCLE_RESET_FULL_REM and c_rem_f < 0.99999

    reset_detected = False
    delta = 0.0
    if same_cycle:
        rebound = c_rem_f - p_rem_f
        if rebound > MID_CYCLE_RESET_MIN_JUMP or (
            c_rem_f >= MID_CYCLE_RESET_FULL_REM and rebound > MID_CYCLE_RESET_FULL_JUMP
        ):
            reset_detected = True
            if c_rem_f < 0.99999:
                delta = max(0.0, 1.0 - c_rem_f)
        else:
            diff = p_rem_f - c_rem_f
            if abs(diff) > 1e-7:
                delta = diff
    elif reset_moved_forward or returned_to_dormant or activated_from_dormant:
        # Ignore rolling placeholder reset_time drift while untouched at 100% -> 100%
        if p_rem_f >= 0.999999 and c_rem_f >= 0.999999:
            return None
        reset_detected = True
        if c_rem_f < 0.99999:
            delta = max(0.0, 1.0 - c_rem_f)
    elif (c_rem_f - p_rem_f) > 0.05:
        reset_detected = True
        if c_rem_f < 0.99999:
            delta = max(0.0, 1.0 - c_rem_f)
    elif abs(p_rem_f - c_rem_f) > 1e-7:
        delta = p_rem_f - c_rem_f

    if abs(delta) > 1e-7 or reset_detected:
        return (delta, reset_detected)
    return None


def default_brain_dir() -> str:
    home = Path.home()
    return str(home / ".gemini" / "antigravity" / "brain")


DEFAULT_PROMPT_POOL = [
    "Reply with OK only.",
    "Ping, reply 1.",
    "Say ok.",
    "Reply done.",
    "1+1=? number only.",
    "Respond yes.",
]

DEFAULT_SETTINGS: dict[str, Any] = {
    "global_checkin_enabled": True,
    "poll_interval_sec": 300,
    "checkin_after_reset_delay_sec": 60,
    "checkin_jitter_min_sec": 30,
    "checkin_jitter_max_sec": 180,
    "checkin_cooldown_sec": 1800,
    "checkin_min_weekly_pct": 5.0,
    "checkin_prompt": "Reply with OK only.",
    "checkin_prompt_pool": DEFAULT_PROMPT_POOL,
    "checkin_timeout_sec": 90,
    "stagger_enabled": True,
    "stagger_min_gap_min": 60,
    "quiet_hours_enabled": False,
    "quiet_hours_start": "01:00",
    "quiet_hours_end": "06:00",
    "alert_failure_threshold": 3,
    "alert_webhook_url": "",
    "alert_webhook_type": "auto",
    "alert_telegram_chat_id": "",
    "pricing_rules": DEFAULT_PRICING_RULES,
}

_QUOTA_POOLS: tuple[tuple[str, str, str], ...] = (
    ("gemini_weekly", "gemini_weekly_rem", "gemini_weekly_reset"),
    ("gemini_5h", "gemini_5h_rem", "gemini_5h_reset"),
    ("p3_weekly", "p3_weekly_rem", "p3_weekly_reset"),
    ("p3_5h", "p3_5h_rem", "p3_5h_reset"),
)

_INSERT_USAGE_EVENT_SQL = """
    INSERT OR IGNORE INTO usage_events (
        account_id, source_key, conversation_id, ts,
        model, model_family, pool_group,
        input_tokens, cache_read_tokens, output_tokens, cost_usd
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _default_local_host_state(active_account_id: str = "", switched_at: str = "") -> dict[str, Any]:
    return {
        "active_account_id": active_account_id,
        "match_method": "initial",
        "detected_email": "",
        "plan_tier": "Pro",
        "agy_bin": "agy",
        "brain_dir": default_brain_dir(),
        "last_sync_at": "",
        "last_sync_status": "ready",
        "last_sync_error": "",
        "last_snapshot": None,
        "switch_suspected": False,
        "pending_snapshot": None,
        "switch_reason": "",
        "switched_at": switched_at,
    }


class Database:
    """Thread-safe SQLite wrapper."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_defaults()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT DEFAULT '',
                    tier TEXT DEFAULT 'Pro',
                    transport TEXT NOT NULL DEFAULT 'local',
                    transport_config TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    checkin_enabled INTEGER NOT NULL DEFAULT 1,
                    checkin_model TEXT NOT NULL DEFAULT 'gemini-4-hydrogen-low',
                    checkin_3p_enabled INTEGER NOT NULL DEFAULT 0,
                    checkin_3p_model TEXT NOT NULL DEFAULT 'claude-sonnet-5-5-low',
                    last_sync_at TEXT DEFAULT '',
                    last_sync_status TEXT DEFAULT 'unconfigured',
                    last_sync_error TEXT DEFAULT '',
                    last_checkin_at TEXT DEFAULT '',
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    last_alert_at TEXT DEFAULT '',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quota_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    gemini_weekly_rem REAL,
                    gemini_weekly_reset TEXT DEFAULT '',
                    gemini_5h_rem REAL,
                    gemini_5h_reset TEXT DEFAULT '',
                    p3_weekly_rem REAL,
                    p3_weekly_reset TEXT DEFAULT '',
                    p3_5h_rem REAL,
                    p3_5h_reset TEXT DEFAULT '',
                    raw_json TEXT DEFAULT '',
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_qsnap_acc_ts
                    ON quota_snapshots(account_id, captured_at);
                CREATE INDEX IF NOT EXISTS idx_qsnap_acc_id
                    ON quota_snapshots(account_id, id);

                CREATE TABLE IF NOT EXISTS quota_deltas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    pool TEXT NOT NULL,
                    from_ts TEXT NOT NULL,
                    to_ts TEXT NOT NULL,
                    delta_fraction REAL NOT NULL,
                    prev_rem REAL,
                    curr_rem REAL,
                    reset_detected INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_qdelta_acc_pool_ts
                    ON quota_deltas(account_id, pool, to_ts);
                CREATE INDEX IF NOT EXISTS idx_qdelta_acc_pool_reset_ts
                    ON quota_deltas(account_id, pool, reset_detected, to_ts);

                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    conversation_id TEXT DEFAULT '',
                    ts TEXT NOT NULL,
                    model TEXT NOT NULL,
                    model_family TEXT NOT NULL,
                    pool_group TEXT NOT NULL DEFAULT 'gemini',
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    UNIQUE(account_id, source_key),
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_uevents_acc_pool_ts
                    ON usage_events(account_id, pool_group, ts);
                CREATE INDEX IF NOT EXISTS idx_uevents_pool_ts
                    ON usage_events(pool_group, ts);
                CREATE INDEX IF NOT EXISTS idx_uevents_acc_ts
                    ON usage_events(account_id, ts);
                CREATE INDEX IF NOT EXISTS idx_uevents_source_key
                    ON usage_events(source_key);

                CREATE TABLE IF NOT EXISTS checkin_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    pool_group TEXT NOT NULL DEFAULT 'gemini',
                    trigger_type TEXT NOT NULL DEFAULT 'auto_smart',
                    model TEXT NOT NULL DEFAULT 'gemini-4-hydrogen-low',
                    started_at TEXT NOT NULL,
                    finished_at TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'success',
                    before_5h_rem REAL,
                    before_5h_reset TEXT DEFAULT '',
                    after_5h_rem REAL,
                    after_5h_reset TEXT DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    message TEXT DEFAULT '',
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_clogs_acc_ts
                    ON checkin_logs(account_id, started_at);
                CREATE INDEX IF NOT EXISTS idx_clogs_acc_pool_ts
                    ON checkin_logs(account_id, pool_group, started_at);
                CREATE INDEX IF NOT EXISTS idx_clogs_started_at
                    ON checkin_logs(started_at);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS local_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT DEFAULT '',
                    match_method TEXT DEFAULT 'manual',
                    detected_email TEXT DEFAULT '',
                    weekly_reset_fp TEXT DEFAULT '',
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_lsess_started ON local_sessions(started_at);
                """
            )

    def _seed_defaults(self) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            # Safe idempotent column migrations for existing databases
            acc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
            if "consecutive_failures" not in acc_cols:
                conn.execute("ALTER TABLE accounts ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0")
            if "last_alert_at" not in acc_cols:
                conn.execute("ALTER TABLE accounts ADD COLUMN last_alert_at TEXT DEFAULT ''")

            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                ("hub_api_token", json.dumps(secrets.token_urlsafe(24))),
            )

            # Merge any newly added built-in model families (e.g. gemini-helium) into existing DBs
            # without overwriting user-edited pricing rules, and re-attribute matching past turns.
            pr_row = conn.execute("SELECT value FROM settings WHERE key = 'pricing_rules'").fetchone()
            if pr_row:
                try:
                    stored_pr = json.loads(pr_row["value"])
                except json.JSONDecodeError:
                    stored_pr = None
                merged_pr, added_fams = merge_default_pricing_rules(stored_pr)
                if added_fams:
                    conn.execute(
                        "UPDATE settings SET value = ? WHERE key = 'pricing_rules'",
                        (json.dumps(merged_pr, ensure_ascii=False),),
                    )
                    added_set = set(added_fams)
                    ev_rows = conn.execute(
                        "SELECT id, model, model_family, ts, input_tokens, cache_read_tokens, output_tokens FROM usage_events"
                    ).fetchall()
                    reclass_updates = []
                    for r in ev_rows:
                        new_fam, _ = normalize_model_family(r["model"])
                        if new_fam in added_set and new_fam != r["model_family"]:
                            fam, grp, cost = compute_turn_cost_usd(
                                r["model"],
                                r["ts"],
                                r["input_tokens"],
                                r["cache_read_tokens"],
                                r["output_tokens"],
                                merged_pr,
                            )
                            reclass_updates.append((fam, grp, cost, r["id"]))
                    if reclass_updates:
                        conn.executemany(
                            "UPDATE usage_events SET model_family=?, pool_group=?, cost_usd=? WHERE id=?",
                            reclass_updates,
                        )

            count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
            if count == 0:
                # Start cleanly with 1 local Pro account so single-account users work out of the box;
                # multi-account users can add more pool slots anytime via "+ 添加池账号".
                default_accounts = [
                    (
                        "pro-1",
                        "Pro #1",
                        "",
                        "Pro",
                        "local_only",
                        json.dumps({}, ensure_ascii=False),
                        1,
                        1,
                        "gemini-4-hydrogen-low",
                        0,
                        "claude-sonnet-5-5-low",
                        "ready",
                        1,
                        now,
                    ),
                ]
                conn.executemany(
                    """
                    INSERT INTO accounts (
                        id, name, email, tier, transport, transport_config,
                        enabled, checkin_enabled, checkin_model,
                        checkin_3p_enabled, checkin_3p_model,
                        last_sync_status, sort_order, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    default_accounts,
                )
            else:
                # Migrate legacy v1 hardcoded local account cleanly into decoupled pool model
                conn.execute(
                    "UPDATE accounts SET transport = 'local_only', name = 'Pro #1' "
                    "WHERE id = 'pro-1' AND transport = 'local' AND name = 'Pro #1 (本机)'"
                )
                conn.execute(
                    "UPDATE accounts SET transport = 'local_only' WHERE transport = 'local'"
                )
                for slot_id, clean_name in (("pro-2", "Pro #2"), ("pro-3", "Pro #3"), ("pro-4", "Pro #4")):
                    conn.execute(
                        "UPDATE accounts SET name = ?, enabled = 1, transport = 'local_only' "
                        "WHERE id = ? AND name LIKE '%(待接入)%' AND last_sync_status = 'unconfigured'",
                        (clean_name, slot_id),
                    )

            # Seed default local host state (decoupled from any fixed slot)
            default_local_state = _default_local_host_state(active_account_id="pro-1", switched_at=now)
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES ('local_host_state', ?)",
                (json.dumps(default_local_state, ensure_ascii=False),),
            )
            ls_count = conn.execute("SELECT COUNT(*) FROM local_sessions").fetchone()[0]
            if ls_count == 0:
                first_acc = conn.execute(
                    "SELECT id FROM accounts ORDER BY sort_order ASC, created_at ASC LIMIT 1"
                ).fetchone()
                if first_acc:
                    conn.execute(
                        "INSERT INTO local_sessions(account_id, started_at, match_method) VALUES (?, ?, ?)",
                        (first_acc["id"], "2020-01-01T00:00:00Z", "initial"),
                    )

            # One-time auto-heal migration: rebuild quota_deltas whenever delta logic upgrades
            # (e.g. v2 handles mid-cycle bonus resets where remaining jumps to 100% with same reset_time).
            dv_row = conn.execute("SELECT value FROM settings WHERE key = 'delta_logic_version'").fetchone()
            try:
                cur_dv = int(json.loads(dv_row["value"])) if dv_row else 0
            except Exception:
                cur_dv = 0
            if cur_dv < DELTA_LOGIC_VERSION:
                snap_cnt = conn.execute("SELECT COUNT(*) FROM quota_snapshots").fetchone()[0]
                if snap_cnt > 1:
                    self._rebuild_quota_deltas_conn(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES ('delta_logic_version', ?)",
                    (json.dumps(DELTA_LOGIC_VERSION),),
                )

    # ---- Settings ----

    @staticmethod
    def _read_all_settings_conn(conn: sqlite3.Connection) -> dict[str, Any]:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        result = dict(DEFAULT_SETTINGS)
        for r in rows:
            try:
                result[r["key"]] = json.loads(r["value"])
            except json.JSONDecodeError:
                result[r["key"]] = r["value"]
        return result

    def get_all_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            return self._read_all_settings_conn(conn)

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return row["value"]

    def set_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
            return self._read_all_settings_conn(conn)

    # ---- Accounts ----

    def _row_to_account(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["transport_config"] = json.loads(d.get("transport_config") or "{}")
        except json.JSONDecodeError:
            d["transport_config"] = {}
        d["enabled"] = bool(d["enabled"])
        d["checkin_enabled"] = bool(d["checkin_enabled"])
        d["checkin_3p_enabled"] = bool(d["checkin_3p_enabled"])
        return d

    def _list_accounts_conn(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM accounts ORDER BY sort_order ASC, created_at ASC"
        ).fetchall()
        return [self._row_to_account(r) for r in rows]

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return self._list_accounts_conn(conn)

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return self._row_to_account(row) if row else None

    def upsert_account(self, data: dict[str, Any]) -> dict[str, Any]:
        acc_id = (data.get("id") or "").strip() or f"pro-{secrets.token_hex(3)}"
        now = utc_now_iso()

        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
            existing = self._row_to_account(row) if row else None

            name = (data.get("name") or (existing["name"] if existing else acc_id)).strip()
            email = (data.get("email") if "email" in data else (existing["email"] if existing else "")).strip()
            tier = (data.get("tier") if "tier" in data else (existing["tier"] if existing else "Pro")).strip()
            transport = (data.get("transport") if "transport" in data else (existing["transport"] if existing else "local")).strip()
            tcfg = data.get("transport_config") if "transport_config" in data else (existing["transport_config"] if existing else {})
            enabled = int(bool(data["enabled"])) if "enabled" in data else int(existing["enabled"] if existing else True)
            checkin_enabled = int(bool(data["checkin_enabled"])) if "checkin_enabled" in data else int(existing["checkin_enabled"] if existing else True)
            checkin_model = (data.get("checkin_model") or (existing["checkin_model"] if existing else "gemini-4-hydrogen-low")).strip()
            checkin_3p_enabled = int(bool(data["checkin_3p_enabled"])) if "checkin_3p_enabled" in data else int(existing["checkin_3p_enabled"] if existing else False)
            checkin_3p_model = (data.get("checkin_3p_model") or (existing["checkin_3p_model"] if existing else "claude-sonnet-5-5-low")).strip()
            sort_order = int(data["sort_order"]) if "sort_order" in data else int(existing["sort_order"] if existing else 99)

            if existing:
                conn.execute(
                    """
                    UPDATE accounts
                    SET name=?, email=?, tier=?, transport=?, transport_config=?,
                        enabled=?, checkin_enabled=?, checkin_model=?,
                        checkin_3p_enabled=?, checkin_3p_model=?, sort_order=?
                    WHERE id=?
                    """,
                    (
                        name, email, tier, transport, json.dumps(tcfg, ensure_ascii=False),
                        enabled, checkin_enabled, checkin_model,
                        checkin_3p_enabled, checkin_3p_model, sort_order, acc_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO accounts (
                        id, name, email, tier, transport, transport_config,
                        enabled, checkin_enabled, checkin_model,
                        checkin_3p_enabled, checkin_3p_model,
                        last_sync_status, sort_order, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        acc_id, name, email, tier, transport, json.dumps(tcfg, ensure_ascii=False),
                        enabled, checkin_enabled, checkin_model,
                        checkin_3p_enabled, checkin_3p_model,
                        "ready" if enabled else "unconfigured", sort_order, now,
                    ),
                )
            saved_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
            return self._row_to_account(saved_row)  # type: ignore[arg-type]

    def delete_account(self, account_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return cur.rowcount > 0

    def update_account_sync_status(
        self, account_id: str, status: str, error: str = "", sync_at: str | None = None
    ) -> dict[str, int]:
        """Update sync status & maintain consecutive_failures counter. Returns {prev_failures, failures}."""
        ts = sync_at or utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT consecutive_failures FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            prev_fail = int(row["consecutive_failures"]) if row else 0
            if status == "ok":
                new_fail = 0
            elif status == "error":
                new_fail = prev_fail + 1
            else:
                new_fail = prev_fail
            conn.execute(
                "UPDATE accounts SET last_sync_at=?, last_sync_status=?, last_sync_error=?, consecutive_failures=? WHERE id=?",
                (ts, status, error[:1000], new_fail, account_id),
            )
            return {"prev_failures": prev_fail, "failures": new_fail}

    def record_account_failure(self, account_id: str, error: str) -> dict[str, int]:
        return self.update_account_sync_status(account_id, "error", error)

    def mark_account_alert_sent(self, account_id: str, ts: str | None = None) -> None:
        val = ts if ts is not None else utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE accounts SET last_alert_at = ? WHERE id = ?", (val, account_id))

    def export_full_backup(self) -> dict[str, Any]:
        """Export a self-contained JSON backup of accounts, snapshots, deltas, check-in logs, sessions, and settings."""
        with self._lock, self._connect() as conn:
            return {
                "exported_at": utc_now_iso(),
                "version": 2,
                "settings": self._read_all_settings_conn(conn),
                "accounts": self._list_accounts_conn(conn),
                "local_sessions": [dict(r) for r in conn.execute("SELECT * FROM local_sessions ORDER BY id ASC").fetchall()],
                "quota_snapshots": [dict(r) for r in conn.execute("SELECT * FROM quota_snapshots ORDER BY id ASC").fetchall()],
                "quota_deltas": [dict(r) for r in conn.execute("SELECT * FROM quota_deltas ORDER BY id ASC").fetchall()],
                "checkin_logs": [dict(r) for r in conn.execute("SELECT * FROM checkin_logs ORDER BY id ASC").fetchall()],
                "usage_events_summary": [
                    dict(r)
                    for r in conn.execute(
                        "SELECT account_id, model_family, pool_group, COUNT(*) AS turns, "
                        "SUM(input_tokens) AS input_tokens, SUM(cache_read_tokens) AS cache_read_tokens, "
                        "SUM(output_tokens) AS output_tokens, SUM(cost_usd) AS cost_usd "
                        "FROM usage_events GROUP BY account_id, model_family, pool_group"
                    ).fetchall()
                ],
            }

    def update_account_last_checkin(self, account_id: str, ts: str | None = None) -> None:
        ts = ts or utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE accounts SET last_checkin_at=? WHERE id=?", (ts, account_id))

    # ---- Quota Snapshots & Deltas ----

    def get_latest_snapshot(self, account_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM quota_snapshots WHERE account_id=? ORDER BY captured_at DESC, id DESC LIMIT 1",
                (account_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_latest_snapshots_map(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT q.* FROM quota_snapshots q
                INNER JOIN (
                    SELECT account_id, MAX(id) AS max_id
                    FROM quota_snapshots
                    GROUP BY account_id
                ) m ON q.id = m.max_id
                """
            ).fetchall()
        return {r["account_id"]: dict(r) for r in rows}

    @staticmethod
    def _insert_snapshot_deltas_conn(
        conn: sqlite3.Connection,
        account_id: str,
        prev: dict[str, Any],
        curr: dict[str, Any],
        curr_captured_at: str,
    ) -> int:
        inserted = 0
        for pool_name, rem_col, reset_col in _QUOTA_POOLS:
            p_rem = prev.get(rem_col)
            c_rem = curr.get(rem_col)
            res = compute_pool_delta(
                p_rem, c_rem, prev.get(reset_col) or "", curr.get(reset_col) or ""
            )
            if res is not None:
                delta, reset_detected = res
                conn.execute(
                    """
                    INSERT INTO quota_deltas (
                        account_id, pool, from_ts, to_ts,
                        delta_fraction, prev_rem, curr_rem, reset_detected
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        pool_name,
                        prev["captured_at"],
                        curr_captured_at,
                        delta,
                        float(p_rem),
                        float(c_rem),
                        int(reset_detected),
                    ),
                )
                inserted += 1
        return inserted

    def record_quota_snapshot(self, account_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Insert a quota snapshot and automatically compute positive consumption deltas."""
        captured_at = snapshot.get("captured_at") or utc_now_iso()

        with self._lock, self._connect() as conn:
            prev_row = conn.execute(
                "SELECT * FROM quota_snapshots WHERE account_id=? ORDER BY captured_at DESC, id DESC LIMIT 1",
                (account_id,),
            ).fetchone()
            prev = dict(prev_row) if prev_row else None

            cur = conn.execute(
                """
                INSERT INTO quota_snapshots (
                    account_id, captured_at,
                    gemini_weekly_rem, gemini_weekly_reset,
                    gemini_5h_rem, gemini_5h_reset,
                    p3_weekly_rem, p3_weekly_reset,
                    p3_5h_rem, p3_5h_reset,
                    raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    captured_at,
                    snapshot.get("gemini_weekly_rem"),
                    snapshot.get("gemini_weekly_reset") or "",
                    snapshot.get("gemini_5h_rem"),
                    snapshot.get("gemini_5h_reset") or "",
                    snapshot.get("p3_weekly_rem"),
                    snapshot.get("p3_weekly_reset") or "",
                    snapshot.get("p3_5h_rem"),
                    snapshot.get("p3_5h_reset") or "",
                    snapshot.get("raw_json") or "",
                ),
            )
            snap_id = cur.lastrowid

            if prev is not None:
                self._insert_snapshot_deltas_conn(conn, account_id, prev, snapshot, captured_at)

        saved = dict(snapshot)
        saved["id"] = snap_id
        saved["account_id"] = account_id
        saved["captured_at"] = captured_at
        return saved

    @classmethod
    def _rebuild_quota_deltas_conn(cls, conn: sqlite3.Connection) -> int:
        inserted = 0
        conn.execute("DELETE FROM quota_deltas")
        acc_ids = [
            r["account_id"]
            for r in conn.execute("SELECT DISTINCT account_id FROM quota_snapshots").fetchall()
        ]
        for aid in acc_ids:
            snaps = conn.execute(
                "SELECT * FROM quota_snapshots WHERE account_id = ? ORDER BY captured_at ASC, id ASC",
                (aid,),
            ).fetchall()
            for idx in range(1, len(snaps)):
                prev = dict(snaps[idx - 1])
                curr = dict(snaps[idx])
                inserted += cls._insert_snapshot_deltas_conn(conn, aid, prev, curr, curr["captured_at"])
        return inserted

    def rebuild_quota_deltas(self) -> int:
        """Recompute all quota_deltas cleanly from quota_snapshots using current refund-aware reset logic."""
        with self._lock, self._connect() as conn:
            return self._rebuild_quota_deltas_conn(conn)

    # ---- Usage Events ----

    def insert_usage_events(self, account_id: str, events: list[dict[str, Any]]) -> int:
        """Bulk insert usage events idempotently. Returns number of newly inserted rows."""
        if not events:
            return 0
        rows = [
            (
                account_id,
                e["source_key"],
                e.get("conversation_id", ""),
                e["ts"],
                e["model"],
                e["model_family"],
                e["pool_group"],
                int(e["input_tokens"]),
                int(e["cache_read_tokens"]),
                int(e["output_tokens"]),
                float(e["cost_usd"]),
            )
            for e in events
        ]
        with self._lock, self._connect() as conn:
            before = conn.total_changes
            conn.executemany(_INSERT_USAGE_EVENT_SQL, rows)
            return conn.total_changes - before

    def get_latest_usage_event_ts(self, account_id: str | None = None) -> str:
        """Return the latest recorded usage_events timestamp (optionally scoped to one account)."""
        with self._lock, self._connect() as conn:
            if account_id:
                row = conn.execute(
                    "SELECT MAX(ts) AS max_ts FROM usage_events WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
            else:
                row = conn.execute("SELECT MAX(ts) AS max_ts FROM usage_events").fetchone()
        return str((row["max_ts"] if row else "") or "")

    def recompute_all_event_costs(self, pricing_rules: dict[str, Any]) -> int:
        """Recompute cost_usd for all stored usage events when pricing rules change."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, model, ts, input_tokens, cache_read_tokens, output_tokens FROM usage_events"
            ).fetchall()
            updates = []
            for r in rows:
                fam, grp, cost = compute_turn_cost_usd(
                    r["model"],
                    r["ts"],
                    r["input_tokens"],
                    r["cache_read_tokens"],
                    r["output_tokens"],
                    pricing_rules,
                )
                updates.append((fam, grp, cost, r["id"]))
            conn.executemany(
                "UPDATE usage_events SET model_family=?, pool_group=?, cost_usd=? WHERE id=?",
                updates,
            )
        return len(updates)

    # ---- Check-in Logs ----

    def record_checkin_log(self, log: dict[str, Any]) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO checkin_logs (
                    account_id, pool_group, trigger_type, model,
                    started_at, finished_at, status,
                    before_5h_rem, before_5h_reset,
                    after_5h_rem, after_5h_reset,
                    tokens_used, cost_usd, duration_sec, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log["account_id"],
                    log.get("pool_group", "gemini"),
                    log.get("trigger_type", "auto_smart"),
                    log.get("model", "gemini-4-hydrogen-low"),
                    log.get("started_at") or utc_now_iso(),
                    log.get("finished_at") or utc_now_iso(),
                    log.get("status", "success"),
                    log.get("before_5h_rem"),
                    log.get("before_5h_reset") or "",
                    log.get("after_5h_rem"),
                    log.get("after_5h_reset") or "",
                    int(log.get("tokens_used") or 0),
                    float(log.get("cost_usd") or 0.0),
                    float(log.get("duration_sec") or 0.0),
                    (log.get("message") or "")[:1000],
                ),
            )
            return int(cur.lastrowid)

    def list_checkin_logs(self, account_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if account_id:
                rows = conn.execute(
                    """
                    SELECT c.*, a.name AS account_name
                    FROM checkin_logs c
                    LEFT JOIN accounts a ON c.account_id = a.id
                    WHERE c.account_id = ?
                    ORDER BY c.started_at DESC, c.id DESC
                    LIMIT ?
                    """,
                    (account_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.*, a.name AS account_name
                    FROM checkin_logs c
                    LEFT JOIN accounts a ON c.account_id = a.id
                    ORDER BY c.started_at DESC, c.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_last_checkin_log(self, account_id: str, pool_group: str = "gemini") -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM checkin_logs
                WHERE account_id = ? AND pool_group = ?
                ORDER BY started_at DESC, id DESC
                LIMIT 1
                """,
                (account_id, pool_group),
            ).fetchone()
        return dict(row) if row else None

    # ---- Local Host State & Session Ownership ----

    def get_local_host_state(self) -> dict[str, Any]:
        default_state = _default_local_host_state()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = 'local_host_state'").fetchone()
            if row:
                try:
                    stored = json.loads(row["value"])
                    if isinstance(stored, dict):
                        default_state.update(stored)
                except json.JSONDecodeError:
                    pass
            # Ensure active_account_id still exists
            aid = default_state.get("active_account_id")
            if aid:
                exists = conn.execute("SELECT 1 FROM accounts WHERE id = ?", (aid,)).fetchone()
                if not exists:
                    first = conn.execute(
                        "SELECT id FROM accounts ORDER BY sort_order ASC, created_at ASC LIMIT 1"
                    ).fetchone()
                    default_state["active_account_id"] = first["id"] if first else ""
        return default_state

    def update_local_host_state(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_local_host_state()
        cur.update(updates)
        self.set_settings({"local_host_state": cur})
        return cur

    def switch_local_active_account(
        self,
        account_id: str,
        match_method: str = "manual",
        detected_email: str = "",
        weekly_reset_fp: str = "",
        commit_pending: bool = True,
        effective_started_at: str | None = None,
    ) -> dict[str, Any]:
        """Bind local host to `account_id`, record session boundary, and optionally flush pending snapshot."""
        acc = self.get_account(account_id)
        if not acc:
            raise ValueError(f"Unknown account: {account_id}")
        now = utc_now_iso()
        now_dt = parse_iso(now)
        prev_state = self.get_local_host_state()
        prev_id = prev_state.get("active_account_id") or ""
        pending = prev_state.get("pending_snapshot") if commit_pending else None

        session_start = now
        with self._lock, self._connect() as conn:
            if prev_id != account_id:
                open_row = conn.execute(
                    "SELECT started_at FROM local_sessions WHERE ended_at = '' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                min_start_dt = parse_iso(open_row["started_at"]) if open_row else None
                if prev_id:
                    ev_row = conn.execute(
                        "SELECT MAX(ts) AS max_ts FROM usage_events WHERE account_id = ? AND ts <= ?",
                        (prev_id, now),
                    ).fetchone()
                    prev_ev_dt = parse_iso(ev_row["max_ts"]) if (ev_row and ev_row["max_ts"]) else None
                    if prev_ev_dt is not None:
                        ev_floor = prev_ev_dt + timedelta(seconds=1)
                        if min_start_dt is None or ev_floor > min_start_dt:
                            min_start_dt = ev_floor

                prev_sync_iso = (
                    (prev_state.get("pre_switch_sync_at") or "")
                    if prev_state.get("switch_suspected")
                    else (prev_state.get("last_sync_at") or "")
                )
                prev_sync_dt = parse_iso(prev_sync_iso)

                cand_dt: datetime | None = None
                if effective_started_at:
                    cand_dt = parse_iso(effective_started_at)
                elif isinstance(pending, dict) and parse_iso(pending.get("captured_at")):
                    pend_dt = parse_iso(pending.get("captured_at"))
                    if (
                        pend_dt is not None
                        and prev_sync_dt is not None
                        and 0 < (pend_dt - prev_sync_dt).total_seconds() <= 1800
                    ):
                        cand_dt = max(prev_sync_dt, pend_dt - timedelta(seconds=120))
                    else:
                        cand_dt = pend_dt
                elif match_method == "manual" and prev_sync_dt is not None and now_dt is not None:
                    # Short 120s grace backfill catches turns executed right after switching accounts
                    # before clicking bind, without ever crossing prev_id's last confirmed sync or turn.
                    cand_dt = max(prev_sync_dt, now_dt - timedelta(seconds=120))

                if cand_dt is not None and now_dt is not None:
                    if min_start_dt is not None and cand_dt < min_start_dt:
                        cand_dt = min_start_dt
                    if cand_dt > now_dt:
                        cand_dt = now_dt
                    session_start = cand_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

                conn.execute(
                    "UPDATE local_sessions SET ended_at = ? WHERE ended_at = ''",
                    (session_start,),
                )
                conn.execute(
                    """
                    INSERT INTO local_sessions (
                        account_id, started_at, ended_at, match_method, detected_email, weekly_reset_fp
                    ) VALUES (?, ?, '', ?, ?, ?)
                    """,
                    (account_id, session_start, match_method, detected_email, weekly_reset_fp),
                )
            # If email was detected and account has no email yet, populate it helpfully
            if detected_email and not acc.get("email"):
                conn.execute("UPDATE accounts SET email = ? WHERE id = ?", (detected_email, account_id))

        saved_snap = None
        if isinstance(pending, dict):
            saved_snap = self.record_quota_snapshot(account_id, pending)
            self.update_account_sync_status(account_id, "ok", "", sync_at=saved_snap.get("captured_at"))

        updates: dict[str, Any] = {
            "active_account_id": account_id,
            "match_method": match_method,
            "switch_suspected": False,
            "pending_snapshot": None,
            "pre_switch_sync_at": "",
            "switch_reason": "",
            "switched_at": session_start if prev_id != account_id else (prev_state.get("switched_at") or now),
        }
        if detected_email:
            updates["detected_email"] = detected_email
        if saved_snap:
            updates["last_snapshot"] = saved_snap
            updates["last_sync_at"] = saved_snap.get("captured_at") or now
            updates["last_sync_status"] = "ok"
            updates["last_sync_error"] = ""
        return self.update_local_host_state(updates)

    def list_local_sessions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*, a.name AS account_name, a.email AS account_email
                FROM local_sessions s
                LEFT JOIN accounts a ON s.account_id = a.id
                ORDER BY s.started_at DESC, s.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def insert_local_usage_events(self, events: list[dict[str, Any]], fallback_account_id: str) -> int:
        """Route local transcript events to the account active on this PC at each event's timestamp.
        Never duplicates an already-attributed source_key across accounts."""
        if not events:
            return 0
        with self._lock, self._connect() as conn:
            sessions = conn.execute(
                "SELECT account_id, started_at, ended_at FROM local_sessions ORDER BY started_at ASC, id ASC"
            ).fetchall()
            # Probe only candidate source_keys in batches via idx_uevents_source_key instead of scanning all rows
            candidate_keys = list({e["source_key"] for e in events})
            existing_keys: set[str] = set()
            for offset in range(0, len(candidate_keys), 500):
                batch = candidate_keys[offset : offset + 500]
                ph = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT source_key FROM usage_events WHERE source_key IN ({ph})",
                    batch,
                ).fetchall():
                    existing_keys.add(r[0])

            def _owner_for_ts(ts: str) -> str:
                chosen = fallback_account_id
                for s in sessions:
                    if ts >= s["started_at"] and (not s["ended_at"] or ts <= s["ended_at"]):
                        chosen = s["account_id"]
                return chosen

            to_insert = []
            for e in events:
                sk = e["source_key"]
                if sk in existing_keys:
                    continue
                existing_keys.add(sk)
                owner = _owner_for_ts(e["ts"])
                if not owner:
                    continue
                to_insert.append(
                    (
                        owner,
                        sk,
                        e.get("conversation_id", ""),
                        e["ts"],
                        e["model"],
                        e["model_family"],
                        e["pool_group"],
                        int(e["input_tokens"]),
                        int(e["cache_read_tokens"]),
                        int(e["output_tokens"]),
                        float(e["cost_usd"]),
                    )
                )
            if not to_insert:
                return 0
            before = conn.total_changes
            conn.executemany(_INSERT_USAGE_EVENT_SQL, to_insert)
            return conn.total_changes - before

    # ---- Query helpers for analytics ----

    def query_rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
