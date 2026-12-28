"""Background sync, local account-switch detector, and smart 5-hour quota check-in daemon."""

from __future__ import annotations

import concurrent.futures
import hashlib
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from alerts import send_webhook_alert
from collectors import (
    fetch_account_transcripts,
    fetch_account_usage,
    fetch_local_usage,
    scan_local_transcripts,
    trigger_account_checkin,
)
from db import DEFAULT_PROMPT_POOL, Database, is_cycle_active, is_no_5h_free_tier, is_reset_active, parse_iso, utc_now_iso
from wsl_proxy_bridge import close_idle_wsl_proxy_bridges


REMOTE_POLL_TRANSPORTS = {"wsl", "ssh", "docker", "http_pull", "instabox"}
WSL_SERIAL_TRANSPORTS = {"wsl", "instabox"}


def _same_timestamp(ts_a: str | None, ts_b: str | None, tol_sec: float = 5.0) -> bool:
    da = parse_iso(ts_a)
    db = parse_iso(ts_b)
    if da is None or db is None:
        return False
    if da.year <= 1971 or db.year <= 1971:
        return False
    return abs((da - db).total_seconds()) <= tol_sec


def is_in_quiet_hours(settings: dict[str, Any], local_now: datetime | None = None) -> bool:
    """Check whether current local wall-clock time falls inside configured quiet hours."""
    if not settings.get("quiet_hours_enabled"):
        return False
    start_s = str(settings.get("quiet_hours_start") or "01:00").strip()
    end_s = str(settings.get("quiet_hours_end") or "06:00").strip()
    try:
        sh, sm = [int(x) for x in start_s.split(":")[:2]]
        eh, em = [int(x) for x in end_s.split(":")[:2]]
    except ValueError:
        return False
    ref = local_now or datetime.now()
    cur_m = ref.hour * 60 + ref.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= cur_m < end_m
    # Overnight window (e.g. 23:00 -> 06:00)
    return cur_m >= start_m or cur_m < end_m


def deterministic_jitter_sec(account_id: str, reset_iso: str, min_sec: int, max_sec: int) -> int:
    """Stable per-(account, cycle) jitter in [min_sec, max_sec] so polling doesn't thrash."""
    lo = max(0, int(min_sec))
    hi = max(lo, int(max_sec))
    if lo == hi:
        return lo
    digest = hashlib.sha256(f"{account_id}:{reset_iso or 'dormant'}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return lo + (val % (hi - lo + 1))


def pick_checkin_prompt(settings: dict[str, Any]) -> str:
    pool = settings.get("checkin_prompt_pool")
    if isinstance(pool, list):
        clean = [str(p).strip() for p in pool if str(p).strip()]
        if clean:
            return random.choice(clean)
    return str(settings.get("checkin_prompt") or DEFAULT_PROMPT_POOL[0])


def circular_5h_distance_min(dt_a: datetime, dt_b: datetime) -> float:
    """Circular distance in minutes between two timestamps modulo 5 hours (300 minutes)."""
    mod = 300.0
    pa = (dt_a.timestamp() / 60.0) % mod
    pb = (dt_b.timestamp() / 60.0) % mod
    diff = abs(pa - pb)
    return min(diff, mod - diff)


class HubScheduler:
    """Coordinates local-host monitoring (with auto switch detection), remote pool syncing, and smart 5h check-ins."""

    def __init__(
        self,
        db: Database,
        on_checkin_event: Callable[[dict[str, Any]], None] | None = None,
        on_alert_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.on_checkin_event = on_checkin_event
        self.on_alert_event = on_alert_event
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._account_locks: dict[str, threading.Lock] = {}
        self._local_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._last_poll_mono: dict[str, float] = {}
        self._last_local_poll_mono: float = 0.0
        self._local_fail_streak: int = 0
        self._last_checkin_attempt_mono: dict[str, float] = {}
        self._last_checkin_success_mono: dict[str, float] = {}
        self.started_at: str = utc_now_iso()
        self.last_tick_at: str = ""

    def _get_lock(self, account_id: str) -> threading.Lock:
        with self._locks_guard:
            if account_id not in self._account_locks:
                self._account_locks[account_id] = threading.Lock()
            return self._account_locks[account_id]

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="agy-pro-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def status(self) -> dict[str, Any]:
        settings = self.db.get_all_settings()
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "started_at": self.started_at,
            "last_tick_at": self.last_tick_at,
            "global_checkin_enabled": bool(settings.get("global_checkin_enabled", True)),
            "poll_interval_sec": int(settings.get("poll_interval_sec", 300)),
        }

    def _loop(self) -> None:
        if self._stop_event.wait(1.0):
            return
        while not self._stop_event.is_set():
            self.last_tick_at = utc_now_iso()
            try:
                self._tick()
            except Exception:
                pass
            self._stop_event.wait(15.0)

    # ---- Account Fingerprint Matching & Switch Guard ----

    def evaluate_local_snapshot_owner(
        self, snap: dict[str, Any], now: datetime | None = None
    ) -> dict[str, Any]:
        """Determine which pool account owns a newly fetched local snapshot without polluting old accounts.

        Returns dict with keys:
          - action: "record" | "auto_switch" | "suspect_switch"
          - account_id: target account_id (for record / auto_switch)
          - match_method: "email" | "fingerprint_auto" | "current" | "manual"
          - reason: human-readable explanation if auto_switch or suspect_switch
        """
        ref_now = now or datetime.now(timezone.utc)
        lstate = self.db.get_local_host_state()
        cur_id = lstate.get("active_account_id") or ""
        accounts = self.db.list_accounts()
        latest_map = self.db.get_latest_snapshots_map()

        # 1. Exact email match if detected via statusLine
        det_email = (lstate.get("detected_email") or "").strip().lower()
        if det_email:
            for acc in accounts:
                if (acc.get("email") or "").strip().lower() == det_email:
                    if acc["id"] != cur_id:
                        return {
                            "action": "auto_switch",
                            "account_id": acc["id"],
                            "match_method": "email",
                            "reason": f"检测到本机登录邮箱变更为 {det_email}，已自动匹配 {acc['name']}",
                        }
                    return {"action": "record", "account_id": cur_id, "match_method": "email", "reason": ""}

        snap_w_rst = snap.get("gemini_weekly_reset") or ""
        snap_5h_rst = snap.get("gemini_5h_reset") or ""
        snap_w_rem = snap.get("gemini_weekly_rem")

        # 2. Check if weekly reset_time fingerprint uniquely matches any pool account
        matched_ids: list[str] = []
        if is_reset_active(snap_w_rst, ref_now):
            for acc in accounts:
                ps = latest_map.get(acc["id"])
                if not ps:
                    continue
                if _same_timestamp(ps.get("gemini_weekly_reset"), snap_w_rst, tol_sec=5.0):
                    matched_ids.append(acc["id"])

        if cur_id and cur_id in matched_ids:
            return {"action": "record", "account_id": cur_id, "match_method": "fingerprint_auto", "reason": ""}

        if len(matched_ids) == 1:
            target = matched_ids[0]
            acc_obj = self.db.get_account(target)
            tname = acc_obj["name"] if acc_obj else target
            return {
                "action": "auto_switch",
                "account_id": target,
                "match_method": "fingerprint_auto",
                "reason": f"周重置时间戳指纹匹配池中 {tname}，已自动切换本机归属",
            }

        # 3. Also check 5h reset fingerprint if weekly didn't match
        if is_reset_active(snap_5h_rst, ref_now):
            m5 = [
                acc["id"]
                for acc in accounts
                if latest_map.get(acc["id"])
                and _same_timestamp(latest_map[acc["id"]].get("gemini_5h_reset"), snap_5h_rst, tol_sec=5.0)
            ]
            if len(m5) == 1 and m5[0] != cur_id:
                target = m5[0]
                acc_obj = self.db.get_account(target)
                tname = acc_obj["name"] if acc_obj else target
                return {
                    "action": "auto_switch",
                    "account_id": target,
                    "match_method": "fingerprint_auto",
                    "reason": f"5h 重置时间戳指纹匹配池中 {tname}，已自动切换本机归属",
                }

        # 4. Guard against polluting cur_id when cur_id's weekly cycle is still active in the future
        prev = latest_map.get(cur_id) if cur_id else None
        if prev:
            prev_w_rst = prev.get("gemini_weekly_reset") or ""
            prev_w_dt = parse_iso(prev_w_rst)
            prev_w_rem = prev.get("gemini_weekly_rem")
            snap_w_dt = parse_iso(snap_w_rst)

            # Still well before cur_id's scheduled weekly reset?
            still_in_old_week = bool(
                prev_w_dt and prev_w_dt.year > 1971 and (prev_w_dt - ref_now).total_seconds() > 120
            )
            if still_in_old_week:
                # Case A: new weekly_reset is a totally different active timestamp (> 120s apart)
                if snap_w_dt and snap_w_dt.year > 1971 and abs((snap_w_dt - prev_w_dt).total_seconds()) > 120:
                    return {
                        "action": "suspect_switch",
                        "account_id": cur_id,
                        "match_method": "suspect",
                        "reason": f"原账号周重置时间为 {prev_w_rst}，但本机现返回 {snap_w_rst}，疑似已切换为账号池中的其他账号",
                    }
                # Case B: old account was partially consumed (<99.5%), but local suddenly shows dormant epoch 1970 (100% untouched)
                if (snap_w_dt is None or snap_w_dt.year <= 1971) and prev_w_rem is not None and float(prev_w_rem) < 0.995:
                    return {
                        "action": "suspect_switch",
                        "account_id": cur_id,
                        "match_method": "suspect",
                        "reason": f"原账号周池余量 {float(prev_w_rem)*100:.1f}%，本机当前显示 100% 未激活状态，疑似已切换新号",
                    }
                # Case C: remaining weekly quota jumped upward by > 2% before weekly reset expired
                if (
                    prev_w_rem is not None
                    and snap_w_rem is not None
                    and (float(snap_w_rem) - float(prev_w_rem)) > 0.02
                ):
                    return {
                        "action": "suspect_switch",
                        "account_id": cur_id,
                        "match_method": "suspect",
                        "reason": f"原账号未到周重置时间，但周池余量由 {float(prev_w_rem)*100:.1f}% 跳升至 {float(snap_w_rem)*100:.1f}%，疑似已切号",
                    }

        if not cur_id and accounts:
            cur_id = accounts[0]["id"]
        return {"action": "record", "account_id": cur_id, "match_method": lstate.get("match_method") or "manual", "reason": ""}

    def sync_local_host(self, include_transcripts: bool = True) -> dict[str, Any]:
        """Poll this PC's official `agy usage --json`, detect account switches, and route transcripts cleanly."""
        if not self._local_lock.acquire(blocking=False):
            return {"ok": False, "busy": True, "error": "本机正在同步中，请稍候"}

        try:
            self._last_local_poll_mono = time.monotonic()
            lstate = self.db.get_local_host_state()
            self.db.update_local_host_state({"last_sync_status": "syncing", "last_sync_error": ""})

            agy_bin = str(lstate.get("agy_bin") or "agy")
            brain_dir = str(lstate.get("brain_dir") or "~/.gemini/antigravity/brain")
            settings = self.db.get_all_settings()
            pricing_rules = settings.get("pricing_rules")

            snap = fetch_local_usage(agy_bin=agy_bin)
            decision = self.evaluate_local_snapshot_owner(snap)
            action = decision["action"]

            if action == "suspect_switch":
                # Do NOT overwrite previous account; quarantine snapshot until user confirms target pool slot!
                self.db.update_local_host_state(
                    {
                        "last_sync_at": snap["captured_at"],
                        "last_sync_status": "switch_suspected",
                        "last_sync_error": "",
                        "switch_suspected": True,
                        "pending_snapshot": snap,
                        "pre_switch_sync_at": lstate.get("pre_switch_sync_at") or lstate.get("last_sync_at") or "",
                        "switch_reason": decision["reason"],
                    }
                )
                return {
                    "ok": True,
                    "switch_suspected": True,
                    "reason": decision["reason"],
                    "snapshot": snap,
                    "new_events": 0,
                }

            target_id = decision["account_id"]
            if action == "auto_switch" and target_id:
                eff_start: str | None = None
                prev_sync_iso = (
                    (lstate.get("pre_switch_sync_at") or "")
                    if lstate.get("switch_suspected")
                    else (lstate.get("last_sync_at") or "")
                )
                prev_sync_dt = parse_iso(prev_sync_iso)
                snap_dt = parse_iso(snap.get("captured_at")) or datetime.now(timezone.utc)
                # 1. Exact 5h cycle activation time if target_id woke up inside (prev_sync_dt, snap_dt]
                if is_cycle_active(snap.get("gemini_5h_rem"), snap.get("gemini_5h_reset"), snap_dt):
                    h5_rst_dt = parse_iso(snap.get("gemini_5h_reset"))
                    if h5_rst_dt:
                        h5_start_dt = h5_rst_dt - timedelta(hours=5, seconds=30)
                        if (prev_sync_dt is None or h5_start_dt >= prev_sync_dt) and h5_start_dt <= snap_dt:
                            if (snap_dt - h5_start_dt).total_seconds() <= 3600:
                                eff_start = h5_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                # 2. Otherwise align boundary to previous confirmed local sync (within 2x poll interval)
                if eff_start is None and prev_sync_dt is not None:
                    max_back = max(int(settings.get("poll_interval_sec") or 300) * 2, 1800)
                    if 0 < (snap_dt - prev_sync_dt).total_seconds() <= max_back:
                        eff_start = prev_sync_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                self.db.switch_local_active_account(
                    target_id,
                    match_method=decision["match_method"],
                    weekly_reset_fp=snap.get("gemini_weekly_reset") or "",
                    commit_pending=False,
                    effective_started_at=eff_start,
                )

            saved_snap = None
            new_events = 0
            if target_id:
                saved_snap = self.db.record_quota_snapshot(target_id, snap)
                health = self.db.update_account_sync_status(target_id, "ok", "", sync_at=saved_snap["captured_at"])
                self._handle_health_transition(target_id, health)
                self._last_poll_mono[target_id] = time.monotonic()
                if include_transcripts:
                    events = scan_local_transcripts(brain_dir, pricing_rules=pricing_rules)
                    new_events = self.db.insert_local_usage_events(events, fallback_account_id=target_id)

            self.db.update_local_host_state(
                {
                    "active_account_id": target_id,
                    "match_method": decision["match_method"],
                    "last_sync_at": snap["captured_at"],
                    "last_sync_status": "ok",
                    "last_sync_error": "",
                    "last_snapshot": saved_snap or snap,
                    "switch_suspected": False,
                    "pending_snapshot": None,
                    "switch_reason": "",
                }
            )
            self._local_fail_streak = 0
            return {
                "ok": True,
                "account_id": target_id,
                "auto_switched": action == "auto_switch",
                "reason": decision["reason"],
                "snapshot": saved_snap or snap,
                "new_events": new_events,
            }
        except Exception as exc:
            self._local_fail_streak += 1
            self.db.update_local_host_state(
                {"last_sync_at": utc_now_iso(), "last_sync_status": "error", "last_sync_error": str(exc)}
            )
            aid = (self.db.get_local_host_state().get("active_account_id") or "")
            if aid:
                acc_obj = self.db.get_account(aid)
                # Avoid double-counting local PC errors onto an account that has its own independent remote node
                if acc_obj and acc_obj.get("transport") not in REMOTE_POLL_TRANSPORTS:
                    health = self.db.record_account_failure(aid, str(exc))
                    self._handle_health_transition(aid, health, str(exc))
            return {"ok": False, "error": str(exc)}
        finally:
            self._local_lock.release()

    @staticmethod
    def _reset_refresh_backoff_sec(failures: int, poll_interval: int) -> float:
        """Throttle expired-reset refresh retries with exponential backoff (60s -> 120s -> 240s -> ... -> poll_interval)."""
        if failures <= 0:
            return min(float(poll_interval), 60.0)
        return float(min(poll_interval, 60 * (2 ** min(int(failures), 5))))

    def _tick(self) -> None:
        settings = self.db.get_all_settings()
        poll_interval = max(30, int(settings.get("poll_interval_sec", 300)))
        global_checkin = bool(settings.get("global_checkin_enabled", True))
        after_reset_delay = max(10, int(settings.get("checkin_after_reset_delay_sec", 60)))
        cooldown_sec = max(60, int(settings.get("checkin_cooldown_sec", 1800)))

        now = datetime.now(timezone.utc)
        now_mono = time.monotonic()

        # ---- 1. Local Host Sync & Smart Check-in ----
        lstate = self.db.get_local_host_state()
        lsnap = lstate.get("last_snapshot")
        local_elapsed = now_mono - self._last_local_poll_mono
        local_due_poll = self._last_local_poll_mono <= 0.0 or local_elapsed >= poll_interval
        local_retry_gap = self._reset_refresh_backoff_sec(self._local_fail_streak, poll_interval)
        local_due_reset = False
        if isinstance(lsnap, dict):
            rst_dt = parse_iso(lsnap.get("gemini_5h_reset"))
            if rst_dt and rst_dt.year > 1971 and now >= (rst_dt + timedelta(seconds=after_reset_delay)):
                local_due_reset = local_elapsed >= local_retry_gap
        local_sync_ok = lstate.get("last_sync_status") != "error"
        if local_due_poll or local_due_reset or (lsnap is None and local_elapsed >= local_retry_gap):
            res = self.sync_local_host(include_transcripts=True)
            local_sync_ok = bool(res.get("ok"))
            if res.get("ok") and not res.get("switch_suspected"):
                lsnap = res.get("snapshot")
                lstate = self.db.get_local_host_state()

        active_local_id = lstate.get("active_account_id") or ""
        if (
            global_checkin
            and local_sync_ok
            and active_local_id
            and not lstate.get("switch_suspected")
            and isinstance(lsnap, dict)
        ):
            active_acc = self.db.get_account(active_local_id)
            if active_acc and active_acc["enabled"] and active_acc["checkin_enabled"]:
                if self._needs_gemini_checkin(active_local_id, lsnap, now, after_reset_delay, cooldown_sec):
                    self.checkin_account(active_local_id, trigger_type="auto_smart", pool_group="gemini")
            if active_acc and active_acc["enabled"] and active_acc.get("checkin_3p_enabled"):
                if self._needs_3p_checkin(active_local_id, lsnap, now, after_reset_delay, cooldown_sec):
                    self.checkin_account(active_local_id, trigger_type="auto_smart", pool_group="3p")

        # ---- 2. Remote Background Nodes (WSL / SSH / Docker / HTTP Pull) ----
        wsl_touched = False
        for acc in self.db.list_accounts():
            if not acc["enabled"]:
                continue
            aid = acc["id"]
            if acc["transport"] not in REMOTE_POLL_TRANSPORTS:
                continue

            snap = self.db.get_latest_snapshot(aid)
            last_p = self._last_poll_mono.get(aid, 0.0)
            elapsed = now_mono - last_p
            due_for_poll = last_p <= 0.0 or elapsed >= poll_interval
            retry_gap = self._reset_refresh_backoff_sec(int(acc.get("consecutive_failures") or 0), poll_interval)
            due_for_reset_refresh = False
            if snap:
                rst_dt = parse_iso(snap.get("gemini_5h_reset"))
                if rst_dt and rst_dt.year > 1971 and now >= (rst_dt + timedelta(seconds=after_reset_delay)):
                    due_for_reset_refresh = elapsed >= retry_gap

            node_sync_ok = acc.get("last_sync_status") != "error"
            if due_for_poll or due_for_reset_refresh or (snap is None and elapsed >= retry_gap):
                if acc["transport"] in WSL_SERIAL_TRANSPORTS:
                    wsl_touched = True
                res = self.sync_account(aid, include_transcripts=True)
                node_sync_ok = bool(res.get("ok"))
                if res.get("ok"):
                    snap = res.get("snapshot")

            if global_checkin and node_sync_ok and acc["checkin_enabled"] and snap:
                if self._needs_gemini_checkin(aid, snap, now, after_reset_delay, cooldown_sec):
                    if acc["transport"] in WSL_SERIAL_TRANSPORTS:
                        wsl_touched = True
                    self.checkin_account(aid, trigger_type="auto_smart", pool_group="gemini")

            if global_checkin and node_sync_ok and acc.get("checkin_3p_enabled") and snap:
                if self._needs_3p_checkin(aid, snap, now, after_reset_delay, cooldown_sec):
                    if acc["transport"] in WSL_SERIAL_TRANSPORTS:
                        wsl_touched = True
                    self.checkin_account(aid, trigger_type="auto_smart", pool_group="3p")

        if wsl_touched:
            close_idle_wsl_proxy_bridges()

    def _handle_health_transition(
        self, account_id: str, health: dict[str, int], error_msg: str = ""
    ) -> None:
        """Fire desktop + webhook alert when consecutive failures hit threshold, and recovery notice on ok."""
        settings = self.db.get_all_settings()
        threshold = max(1, int(settings.get("alert_failure_threshold") or 3))
        acc = self.db.get_account(account_id)
        name = acc["name"] if acc else account_id
        prev_f = int(health.get("prev_failures", 0))
        cur_f = int(health.get("failures", 0))

        if cur_f >= threshold:
            # Rate-limit repeated alerts to once per 6 hours per account
            last_alert = parse_iso(acc.get("last_alert_at") if acc else "")
            now = datetime.now(timezone.utc)
            should_alert = (
                cur_f == threshold
                or last_alert is None
                or (now - last_alert).total_seconds() >= 6 * 3600
            )
            if should_alert:
                self.db.mark_account_alert_sent(account_id, utc_now_iso())
                title = f"AGY Hub · 节点异常 ({name})"
                msg = (
                    f"账号 {name} ({account_id}) 已连续失败 {cur_f} 次，请检查登录态或代理连通性。\n"
                    f"最近报错: {error_msg[:260]}"
                )
                send_webhook_alert(settings, title, msg, level="error")
                if self.on_alert_event:
                    try:
                        self.on_alert_event({"level": "error", "title": title, "message": msg, "account_id": account_id})
                    except Exception:
                        pass
        elif cur_f == 0 and prev_f >= threshold:
            self.db.mark_account_alert_sent(account_id, "")
            title = f"AGY Hub · 节点已恢复 ({name})"
            msg = f"账号 {name} ({account_id}) 在连续失败 {prev_f} 次后已恢复正常同步。"
            send_webhook_alert(settings, title, msg, level="info")
            if self.on_alert_event:
                try:
                    self.on_alert_event({"level": "info", "title": title, "message": msg, "account_id": account_id})
                except Exception:
                    pass

    def _is_stagger_deferred(
        self,
        account_id: str,
        now: datetime,
        settings: dict[str, Any],
    ) -> bool:
        """If stagger mode is enabled, defer check-in when another pool account's 5h reset is too close (mod 5h)."""
        if not settings.get("stagger_enabled", True):
            return False
        min_gap = max(10, min(120, int(settings.get("stagger_min_gap_min") or 60)))
        proposed_reset = now + timedelta(hours=5)

        latest_map = self.db.get_latest_snapshots_map()
        for other in self.db.list_accounts():
            oid = other["id"]
            if oid == account_id or not other["enabled"] or not other.get("checkin_enabled", True):
                continue
            osnap = latest_map.get(oid)
            if osnap and is_cycle_active(osnap.get("gemini_5h_rem"), osnap.get("gemini_5h_reset"), now):
                orst = parse_iso(osnap.get("gemini_5h_reset"))
                if orst and circular_5h_distance_min(proposed_reset, orst) < min_gap:
                    return True
            # Only reserve stagger slot for another account if its check-in actually SUCCEEDED
            # (a failed offline attempt on one account must never block other healthy accounts for 60m).
            last_ok = self._last_checkin_success_mono.get(f"{oid}:gemini", 0.0)
            if last_ok > 0 and (time.monotonic() - last_ok) < (min_gap * 60):
                return True
        return False

    def _needs_gemini_checkin(
        self,
        account_id: str,
        snap: dict[str, Any],
        now: datetime,
        after_reset_delay: int,
        cooldown_sec: int,
        settings: dict[str, Any] | None = None,
        local_now: datetime | None = None,
    ) -> bool:
        cfg = settings if settings is not None else self.db.get_all_settings()
        # Accounts without a 5h quota bucket (e.g. downgraded to Free tier) must never auto-checkin.
        if snap.get("gemini_5h_rem") is None:
            return False
        if is_cycle_active(snap.get("gemini_5h_rem"), snap.get("gemini_5h_reset"), now):
            return False
        if is_in_quiet_hours(cfg, local_now=local_now):
            return False

        # Low weekly reserve guard (default 5%)
        min_weekly_frac = max(0.001, float(cfg.get("checkin_min_weekly_pct", 5.0)) / 100.0)
        w_rem = snap.get("gemini_weekly_rem")
        if w_rem is not None and float(w_rem) <= min_weekly_frac:
            return False

        # Reset buffer + deterministic anti-pattern jitter (only applies to past expired reset_time, NOT sliding future placeholders!)
        rst_str = snap.get("gemini_5h_reset") or ""
        rst_dt = parse_iso(rst_str)
        if rst_dt and rst_dt.year > 1971 and rst_dt <= now:
            j_min = int(cfg.get("checkin_jitter_min_sec", 0))
            j_max = int(cfg.get("checkin_jitter_max_sec", 0))
            jitter = deterministic_jitter_sec(account_id, rst_str, j_min, j_max) if j_max > 0 else 0
            total_delay = max(after_reset_delay, jitter)
            if now < (rst_dt + timedelta(seconds=total_delay)):
                return False

        last_log = self.db.get_last_checkin_log(account_id, "gemini")
        eff_cooldown = min(cooldown_sec, 300) if (last_log and last_log.get("status") == "error") else cooldown_sec
        if (time.monotonic() - self._last_checkin_attempt_mono.get(f"{account_id}:gemini", 0.0)) < eff_cooldown:
            return False
        if last_log:
            last_dt = parse_iso(last_log.get("started_at"))
            if last_dt and (now - last_dt).total_seconds() < eff_cooldown:
                return False

        # Smart staggered check-in spacing across pool accounts
        if self._is_stagger_deferred(account_id, now, cfg):
            return False
        return True

    def _needs_3p_checkin(
        self,
        account_id: str,
        snap: dict[str, Any],
        now: datetime,
        after_reset_delay: int,
        cooldown_sec: int,
        settings: dict[str, Any] | None = None,
        local_now: datetime | None = None,
    ) -> bool:
        cfg = settings if settings is not None else self.db.get_all_settings()
        if snap.get("p3_5h_rem") is None:
            return False
        if is_cycle_active(snap.get("p3_5h_rem"), snap.get("p3_5h_reset"), now):
            return False
        if is_in_quiet_hours(cfg, local_now=local_now):
            return False
        min_weekly_frac = max(0.001, float(cfg.get("checkin_min_weekly_pct", 5.0)) / 100.0)
        w_rem = snap.get("p3_weekly_rem")
        if w_rem is not None and float(w_rem) <= min_weekly_frac:
            return False
        rst_str = snap.get("p3_5h_reset") or ""
        rst_dt = parse_iso(rst_str)
        if rst_dt and rst_dt.year > 1971 and rst_dt <= now:
            j_min = int(cfg.get("checkin_jitter_min_sec", 0))
            j_max = int(cfg.get("checkin_jitter_max_sec", 0))
            jitter = deterministic_jitter_sec(f"{account_id}:3p", rst_str, j_min, j_max) if j_max > 0 else 0
            total_delay = max(after_reset_delay, jitter)
            if now < (rst_dt + timedelta(seconds=total_delay)):
                return False
        if (time.monotonic() - self._last_checkin_attempt_mono.get(f"{account_id}:3p", 0.0)) < cooldown_sec:
            return False
        last_log = self.db.get_last_checkin_log(account_id, "3p")
        if last_log:
            last_dt = parse_iso(last_log.get("started_at"))
            if last_dt and (now - last_dt).total_seconds() < cooldown_sec:
                return False
        return True

    def _effective_execution_account(self, acc: dict[str, Any]) -> dict[str, Any]:
        """Resolve how to run `agy` for a pool account: remote node if configured, else local PC if active locally."""
        if acc["transport"] in REMOTE_POLL_TRANSPORTS:
            return acc
        lstate = self.db.get_local_host_state()
        if (
            acc["id"] == lstate.get("active_account_id")
            and not lstate.get("switch_suspected")
        ):
            return {
                **acc,
                "transport": "local",
                "transport_config": {
                    "agy_bin": lstate.get("agy_bin") or "agy",
                    "brain_dir": lstate.get("brain_dir") or "~/.gemini/antigravity/brain",
                },
            }
        return acc

    def sync_account(self, account_id: str, include_transcripts: bool = True) -> dict[str, Any]:
        acc = self.db.get_account(account_id)
        if not acc:
            return {"ok": False, "error": f"Account not found: {account_id}"}

        # If this is a local_only account currently active on this PC, route through sync_local_host (with switch guard!)
        lstate = self.db.get_local_host_state()
        if acc["transport"] == "local_only" and account_id == lstate.get("active_account_id"):
            return self.sync_local_host(include_transcripts=include_transcripts)

        lock = self._get_lock(account_id)
        if not lock.acquire(blocking=False):
            return {"ok": False, "busy": True, "error": "该节点正在同步或签到中，请稍候"}

        try:
            self._last_poll_mono[account_id] = time.monotonic()
            self.db.update_account_sync_status(account_id, "syncing", "")
            settings = self.db.get_all_settings()
            pricing_rules = settings.get("pricing_rules")

            snap_raw = fetch_account_usage(acc)
            saved_snap = self.db.record_quota_snapshot(account_id, snap_raw)

            new_events = 0
            if include_transcripts:
                since_ts = ""
                latest_ev_ts = self.db.get_latest_usage_event_ts(account_id)
                if latest_ev_ts:
                    ev_dt = parse_iso(latest_ev_ts)
                    if ev_dt:
                        since_ts = (ev_dt - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
                try:
                    events = fetch_account_transcripts(
                        acc, pricing_rules=pricing_rules, since_ts=since_ts
                    )
                    new_events = self.db.insert_usage_events(account_id, events)
                except Exception:
                    new_events = 0

            health = self.db.update_account_sync_status(account_id, "ok", "")
            self._handle_health_transition(account_id, health)
            return {
                "ok": True,
                "account_id": account_id,
                "snapshot": saved_snap,
                "new_events": new_events,
            }
        except Exception as exc:
            health = self.db.update_account_sync_status(account_id, "error", str(exc))
            self._handle_health_transition(account_id, health, str(exc))
            return {"ok": False, "account_id": account_id, "error": str(exc)}
        finally:
            lock.release()

    def sync_all_enabled(self) -> list[dict[str, Any]]:
        """Sync local host and non-WSL remotes in parallel, while running WSL nodes serially to cap WSL peak RAM."""
        remote_accs = [
            acc
            for acc in self.db.list_accounts()
            if acc["enabled"] and acc["transport"] in REMOTE_POLL_TRANSPORTS
        ]
        wsl_accs = [a for a in remote_accs if a["transport"] in WSL_SERIAL_TRANSPORTS]
        other_accs = [a for a in remote_accs if a["transport"] not in WSL_SERIAL_TRANSPORTS]
        results: list[dict[str, Any]] = []

        def _sync_wsl_serially() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            try:
                for a in wsl_accs:
                    out.append(self.sync_account(a["id"], True))
            finally:
                close_idle_wsl_proxy_bridges()
            return out

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futs = [pool.submit(self.sync_local_host, True)]
            futs.extend(pool.submit(self.sync_account, a["id"], True) for a in other_accs)
            wsl_fut = pool.submit(_sync_wsl_serially) if wsl_accs else None
            for fut in concurrent.futures.as_completed(futs):
                results.append(fut.result())
            if wsl_fut is not None:
                results.extend(wsl_fut.result())
        return results

    def checkin_all_eligible(
        self, force: bool = False, pool_group: str = "gemini"
    ) -> list[dict[str, Any]]:
        """Check in all enabled operable accounts (skipping disabled auto-checkin unless forced)."""
        lstate = self.db.get_local_host_state()
        active_local_id = "" if lstate.get("switch_suspected") else (lstate.get("active_account_id") or "")
        latest_snaps = self.db.get_latest_snapshots_map()
        eligible = [
            a
            for a in self.db.list_accounts()
            if a["enabled"]
            and (a["transport"] in REMOTE_POLL_TRANSPORTS or a["id"] == active_local_id)
            and (force or a["checkin_enabled"])
            and not (pool_group == "gemini" and is_no_5h_free_tier(latest_snaps.get(a["id"])))
        ]
        results: list[dict[str, Any]] = []
        for a in eligible:
            results.append(
                self.checkin_account(
                    a["id"],
                    trigger_type="manual",
                    pool_group=pool_group,
                    force=force,
                )
            )
        return results

    def checkin_account(
        self,
        account_id: str,
        trigger_type: str = "manual",
        pool_group: str = "gemini",
        force: bool = False,
    ) -> dict[str, Any]:
        acc = self.db.get_account(account_id)
        if not acc:
            return {"ok": False, "error": f"Account not found: {account_id}"}
        exec_acc = self._effective_execution_account(acc)
        if exec_acc["transport"] == "local_only":
            return {
                "ok": False,
                "account_id": account_id,
                "error": f"{acc['name']} 当前未在本机登录且未绑定后台 WSL/SSH 节点，无法签到。",
            }

        lock = self._get_lock(account_id)
        if not lock.acquire(blocking=False):
            return {"ok": False, "busy": True, "error": "该节点正在执行同步或签到，请稍候"}

        started_at = utc_now_iso()
        self._last_checkin_attempt_mono[f"{account_id}:{pool_group}"] = time.monotonic()
        settings = self.db.get_all_settings()
        pricing_rules = settings.get("pricing_rules")
        prompt = pick_checkin_prompt(settings)
        timeout = int(settings.get("checkin_timeout_sec") or 90)
        model = acc["checkin_model"] if pool_group == "gemini" else acc["checkin_3p_model"]

        before_snap = self.db.get_latest_snapshot(account_id)
        rem_col = "gemini_5h_rem" if pool_group == "gemini" else "p3_5h_rem"
        rst_col = "gemini_5h_reset" if pool_group == "gemini" else "p3_5h_reset"
        before_rem = before_snap.get(rem_col) if before_snap else None
        before_rst = before_snap.get(rst_col) if before_snap else ""

        if before_snap and before_rem is None and (
            (pool_group == "gemini" and is_no_5h_free_tier(before_snap))
            or (pool_group == "3p" and before_snap.get("p3_weekly_rem") is None and before_snap.get("gemini_weekly_rem") is not None)
        ):
            lock.release()
            return {
                "ok": False,
                "account_id": account_id,
                "error": f"{acc['name']} 当前无 5h 额度池（可能已掉 Pro 订阅退回免费版），已阻止签到以免白扣周池额度。",
            }

        try:
            if not force and trigger_type != "manual":
                try:
                    live = fetch_account_usage(exec_acc)
                    saved_live = self.db.record_quota_snapshot(account_id, live)
                    before_rem = saved_live.get(rem_col)
                    before_rst = saved_live.get(rst_col) or ""
                    if is_cycle_active(before_rem, before_rst):
                        self.db.record_checkin_log(
                            {
                                "account_id": account_id,
                                "pool_group": pool_group,
                                "trigger_type": trigger_type,
                                "model": model,
                                "started_at": started_at,
                                "finished_at": utc_now_iso(),
                                "status": "skipped",
                                "before_5h_rem": before_rem,
                                "before_5h_reset": before_rst,
                                "after_5h_rem": before_rem,
                                "after_5h_reset": before_rst,
                                "message": "5h reset cycle already active; skipped",
                            }
                        )
                        return {"ok": True, "skipped": True, "message": "5h cycle already active"}
                except Exception:
                    pass

            res = trigger_account_checkin(
                exec_acc,
                model=model,
                prompt=prompt,
                timeout=timeout,
                pricing_rules=pricing_rules,
            )

            time.sleep(2.5)
            after_rem = before_rem
            after_rst = before_rst
            try:
                after_snap = fetch_account_usage(exec_acc)
                saved_after = self.db.record_quota_snapshot(account_id, after_snap)
                after_rem = saved_after.get(rem_col)
                after_rst = saved_after.get(rst_col) or ""
                self.db.update_account_sync_status(account_id, "ok", "")
                if exec_acc["transport"] == "local":
                    self.db.update_local_host_state({"last_snapshot": saved_after, "last_sync_at": saved_after["captured_at"]})
            except Exception:
                pass

            finished_at = utc_now_iso()
            if res["status"] == "success":
                self._last_checkin_success_mono[f"{account_id}:{pool_group}"] = time.monotonic()
            self.db.update_account_last_checkin(account_id, finished_at)
            log_id = self.db.record_checkin_log(
                {
                    "account_id": account_id,
                    "pool_group": pool_group,
                    "trigger_type": trigger_type,
                    "model": model,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "status": res["status"],
                    "before_5h_rem": before_rem,
                    "before_5h_reset": before_rst,
                    "after_5h_rem": after_rem,
                    "after_5h_reset": after_rst,
                    "tokens_used": res["tokens_used"],
                    "cost_usd": res["cost_usd"],
                    "duration_sec": res["duration_sec"],
                    "message": res["message"],
                }
            )
            result_payload = {
                "ok": res["status"] == "success",
                "log_id": log_id,
                "account_id": account_id,
                "account_name": acc["name"],
                "trigger_type": trigger_type,
                "after_5h_reset": after_rst,
                "after_5h_rem": after_rem,
                **res,
            }
            if self.on_checkin_event:
                try:
                    self.on_checkin_event(result_payload)
                except Exception:
                    pass
            return result_payload
        except Exception as exc:
            finished_at = utc_now_iso()
            health = self.db.record_account_failure(account_id, f"check-in: {exc}")
            self._handle_health_transition(account_id, health, f"5h 签到失败: {exc}")
            self.db.record_checkin_log(
                {
                    "account_id": account_id,
                    "pool_group": pool_group,
                    "trigger_type": trigger_type,
                    "model": model,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "status": "error",
                    "before_5h_rem": before_rem,
                    "before_5h_reset": before_rst,
                    "message": str(exc),
                }
            )
            err_payload = {
                "ok": False,
                "account_id": account_id,
                "account_name": acc["name"],
                "trigger_type": trigger_type,
                "error": str(exc),
            }
            if self.on_checkin_event:
                try:
                    self.on_checkin_event(err_payload)
                except Exception:
                    pass
            return err_payload
        finally:
            lock.release()
