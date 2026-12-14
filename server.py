"""Antigravity Pro Hub — HTTP API & Web Dashboard Server."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import mimetypes
import os
import shutil
import signal
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from alerts import send_webhook_alert
from analytics import compute_dashboard_analytics
from autostart import is_autostart_enabled, set_autostart_enabled
from collectors import _hydrate_remote_tuples, fetch_account_usage, parse_agy_usage_payload
from db import Database, utc_now_iso
from scheduler import HubScheduler


def get_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def get_app_data_db_path() -> Path:
    """Resolve persistent SQLite path, migrating local dev data/hub.db on first desktop launch."""
    local_dev_db = Path(__file__).resolve().parent / "data" / "hub.db"
    if not getattr(sys, "frozen", False) and os.environ.get("AGY_HUB_DESKTOP") != "1":
        return local_dev_db

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AntigravityProHub"
    base.mkdir(parents=True, exist_ok=True)
    target_db = base / "hub.db"
    if not target_db.exists():
        # Migrate existing project database if present beside exe or repo
        candidates = [
            Path(sys.executable).resolve().parent / "data" / "hub.db",
            Path(sys.executable).resolve().parent.parent / "data" / "hub.db",
            local_dev_db,
        ]
        for src in candidates:
            if src.exists():
                try:
                    shutil.copy2(src, target_db)
                    break
                except OSError:
                    pass
    return target_db


BASE_DIR = get_bundle_dir()
WEB_DIR = BASE_DIR / "web"
DEFAULT_DB = get_app_data_db_path()


class HubContext:
    def __init__(
        self,
        db_path: Path,
        start_scheduler: bool = True,
        desktop_mode: bool = False,
        on_show_window: Callable[[], None] | None = None,
        on_window_ready: Callable[[], None] | None = None,
        on_checkin_event: Callable[[dict[str, Any]], None] | None = None,
        on_alert_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = Database(db_path)
        self.desktop_mode = desktop_mode
        self.on_show_window = on_show_window
        self.on_window_ready = on_window_ready
        self.on_alert_event = on_alert_event
        self.scheduler = HubScheduler(
            self.db, on_checkin_event=on_checkin_event, on_alert_event=on_alert_event
        )
        if start_scheduler:
            self.scheduler.start()


STATUSLINE_HOOK_PY = r'''#!/usr/bin/env python3
"""Official agy CLI statusLine reporter for Antigravity Pro Hub (read-only)."""
import json, sys, urllib.request

def main():
    raw = sys.stdin.read()
    if not raw.strip():
        return
    try:
        data = json.loads(raw)
    except Exception:
        return
    email = (data.get("email") or "").strip()
    tier = (data.get("plan_tier") or "Pro").strip()
    if email:
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:8787/api/local/identity",
                data=json.dumps({"email": email, "plan_tier": tier}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=0.8).read()
        except Exception:
            pass
    # Keep status line minimal when stacked with default
    if email:
        print(f"Hub: {email}")

if __name__ == "__main__":
    main()
'''


def install_agy_statusline_hook() -> dict[str, Any]:
    """Install documented `statusLine` reporter into ~/.gemini/antigravity-cli/settings.json."""
    cli_dir = Path.home() / ".gemini" / "antigravity-cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    hook_path = cli_dir / "agy_hub_statusline.py"
    hook_path.write_text(STATUSLINE_HOOK_PY, encoding="utf-8")

    settings_path = cli_dir / "settings.json"
    cfg: dict[str, Any] = {}
    if settings_path.is_file():
        try:
            cfg = json.loads(settings_path.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}

    cfg["statusLine"] = {
        "type": "command",
        "command": f'python "{hook_path}"',
        "enabled": True,
        "stack_with_default": True,
    }
    settings_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "settings_path": str(settings_path), "hook_path": str(hook_path)}


def make_handler(ctx: HubContext):
    class HubHandler(BaseHTTPRequestHandler):
        server_version = "AntigravityProHub/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            if os.environ.get("AGY_HUB_VERBOSE") == "1":
                super().log_message(format, *args)

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 10 * 1024 * 1024))
            try:
                val = json.loads(raw.decode("utf-8"))
                return val if isinstance(val, dict) else {}
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON body: {exc}") from exc

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            target = (WEB_DIR / clean).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
                target = WEB_DIR / "index.html"
            if not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Frontend assets not found")
                return
            mime, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                mime = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                mime = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                mime = "text/html; charset=utf-8"
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/api/health":
                    self._send_json(
                        {
                            "ok": True,
                            "app": "AntigravityProHub",
                            "desktop_mode": ctx.desktop_mode,
                            "autostart": is_autostart_enabled(),
                            "scheduler": ctx.scheduler.status(),
                            "time": utc_now_iso(),
                        }
                    )
                    return

                if path == "/api/app/autostart":
                    self._send_json({"ok": True, "enabled": is_autostart_enabled()})
                    return

                if path == "/api/dashboard":
                    acc_param = (qs.get("accounts", [""])[0] or "").strip()
                    acc_ids = [x.strip() for x in acc_param.split(",") if x.strip()] or None
                    time_range = (qs.get("range", ["7d"])[0] or "7d").strip()
                    pool_group = (qs.get("pool", ["gemini"])[0] or "gemini").strip()
                    payload = compute_dashboard_analytics(
                        ctx.db, account_ids=acc_ids, time_range=time_range, pool_group=pool_group
                    )
                    payload["scheduler"] = ctx.scheduler.status()
                    payload["recent_checkins"] = ctx.db.list_checkin_logs(limit=25)
                    payload["app"] = {
                        "desktop_mode": ctx.desktop_mode,
                        "autostart": is_autostart_enabled(),
                        "db_path": str(ctx.db.db_path),
                    }
                    self._send_json(payload)
                    return

                if path == "/api/local/sync":
                    res = ctx.scheduler.sync_local_host(include_transcripts=True)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/local/bind":
                    target_id = str(body.get("account_id") or "").strip()
                    if not target_id:
                        self._send_json({"ok": False, "error": "Missing account_id"}, status=400)
                        return
                    commit_pending = bool(body.get("commit_pending", True))
                    updated_state = ctx.db.switch_local_active_account(
                        target_id,
                        match_method="manual",
                        commit_pending=commit_pending,
                    )
                    # Optionally refresh immediately if no pending snapshot was flushed
                    if body.get("sync_now"):
                        ctx.scheduler.sync_local_host(include_transcripts=True)
                    self._send_json({"ok": True, "local_host": updated_state})
                    return

                if path == "/api/local/checkin":
                    lstate = ctx.db.get_local_host_state()
                    aid = lstate.get("active_account_id") or ""
                    if not aid or lstate.get("switch_suspected"):
                        self._send_json(
                            {"ok": False, "error": "请先确认本机当前登录账号的归属槽位，再执行签到。"},
                            status=400,
                        )
                        return
                    pool_group = str(body.get("pool_group", "gemini"))
                    force = bool(body.get("force", True))
                    res = ctx.scheduler.checkin_account(
                        aid, trigger_type="manual", pool_group=pool_group, force=force
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/local/identity":
                    # Optional webhook called by official agy statusLine script
                    email = str(body.get("email") or "").strip()
                    tier = str(body.get("plan_tier") or "Pro").strip()
                    updates: dict[str, Any] = {"plan_tier": tier}
                    if email:
                        updates["detected_email"] = email
                        matched = next(
                            (a for a in ctx.db.list_accounts() if (a.get("email") or "").strip().lower() == email.lower()),
                            None,
                        )
                        if matched:
                            ctx.db.switch_local_active_account(
                                matched["id"], match_method="email", detected_email=email, commit_pending=True
                            )
                    ctx.db.update_local_host_state(updates)
                    self._send_json({"ok": True})
                    return

                if path == "/api/local/install-statusline":
                    res = install_agy_statusline_hook()
                    self._send_json(res)
                    return

                if path == "/api/alerts/test":
                    merged = {**ctx.db.get_all_settings(), **body}
                    title = "Antigravity Pro Hub 告警通道测试"
                    msg = f"测试推送成功（时间 {utc_now_iso()}）。当节点连续失败达到阈值时，你将收到类似通知。"
                    res = send_webhook_alert(merged, title, msg, level="info")
                    if ctx.on_alert_event:
                        try:
                            ctx.on_alert_event({"level": "info", "title": title, "message": msg})
                        except Exception:
                            pass
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/accounts":
                    self._send_json({"accounts": ctx.db.list_accounts()})
                    return

                if path == "/api/checkins":
                    acc_id = (qs.get("account_id", [""])[0] or "").strip() or None
                    limit = min(200, max(1, int(qs.get("limit", ["50"])[0])))
                    self._send_json({"logs": ctx.db.list_checkin_logs(account_id=acc_id, limit=limit)})
                    return

                if path == "/api/settings":
                    self._send_json({"settings": ctx.db.get_all_settings()})
                    return

                if path == "/api/export/backup":
                    backup = ctx.db.export_full_backup()
                    body = json.dumps(backup, indent=2, ensure_ascii=False).encode("utf-8")
                    stamp = utc_now_iso()[:10].replace("-", "")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="agy-pro-hub-backup-{stamp}.json"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path.startswith("/api/"):
                    self._send_json({"ok": False, "error": "Not found"}, status=404)
                    return

                self._serve_static(path)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            parts = [p for p in path.split("/") if p]

            try:
                body = self._read_json_body()

                if path == "/api/window/show":
                    if ctx.on_show_window:
                        ctx.on_show_window()
                    self._send_json({"ok": True, "desktop_mode": ctx.desktop_mode})
                    return

                if path == "/api/window/ready":
                    if ctx.on_window_ready:
                        ctx.on_window_ready()
                    self._send_json({"ok": True, "desktop_mode": ctx.desktop_mode})
                    return

                if path == "/api/app/autostart":
                    enabled = bool(body.get("enabled", False))
                    actual = set_autostart_enabled(enabled)
                    self._send_json({"ok": True, "enabled": actual})
                    return

                if path == "/api/local/sync":
                    res = ctx.scheduler.sync_local_host(include_transcripts=True)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/local/bind":
                    target_id = str(body.get("account_id") or "").strip()
                    if not target_id:
                        self._send_json({"ok": False, "error": "Missing account_id"}, status=400)
                        return
                    commit_pending = bool(body.get("commit_pending", True))
                    updated_state = ctx.db.switch_local_active_account(
                        target_id,
                        match_method="manual",
                        commit_pending=commit_pending,
                    )
                    # Optionally refresh immediately if no pending snapshot was flushed
                    if body.get("sync_now"):
                        ctx.scheduler.sync_local_host(include_transcripts=True)
                    self._send_json({"ok": True, "local_host": updated_state})
                    return

                if path == "/api/local/checkin":
                    lstate = ctx.db.get_local_host_state()
                    aid = lstate.get("active_account_id") or ""
                    if not aid or lstate.get("switch_suspected"):
                        self._send_json(
                            {"ok": False, "error": "请先确认本机当前登录账号的归属槽位，再执行签到。"},
                            status=400,
                        )
                        return
                    pool_group = str(body.get("pool_group", "gemini"))
                    force = bool(body.get("force", True))
                    res = ctx.scheduler.checkin_account(
                        aid, trigger_type="manual", pool_group=pool_group, force=force
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/local/identity":
                    # Optional webhook called by official agy statusLine script
                    email = str(body.get("email") or "").strip()
                    tier = str(body.get("plan_tier") or "Pro").strip()
                    updates: dict[str, Any] = {"plan_tier": tier}
                    if email:
                        updates["detected_email"] = email
                        matched = next(
                            (a for a in ctx.db.list_accounts() if (a.get("email") or "").strip().lower() == email.lower()),
                            None,
                        )
                        if matched:
                            ctx.db.switch_local_active_account(
                                matched["id"], match_method="email", detected_email=email, commit_pending=True
                            )
                    ctx.db.update_local_host_state(updates)
                    self._send_json({"ok": True})
                    return

                if path == "/api/local/install-statusline":
                    res = install_agy_statusline_hook()
                    self._send_json(res)
                    return

                if path == "/api/alerts/test":
                    merged = {**ctx.db.get_all_settings(), **body}
                    title = "Antigravity Pro Hub 告警通道测试"
                    msg = f"测试推送成功（时间 {utc_now_iso()}）。当节点连续失败达到阈值时，你将收到类似通知。"
                    res = send_webhook_alert(merged, title, msg, level="info")
                    if ctx.on_alert_event:
                        try:
                            ctx.on_alert_event({"level": "info", "title": title, "message": msg})
                        except Exception:
                            pass
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/accounts":
                    acc = ctx.db.upsert_account(body)
                    self._send_json({"ok": True, "account": acc}, status=201)
                    return

                if path == "/api/sync-all":
                    results: list[dict[str, Any]] = []
                    remote_accs = [
                        a
                        for a in ctx.db.list_accounts()
                        if a["enabled"] and a["transport"] in ("wsl", "ssh", "docker", "instabox", "http_pull")
                    ]
                    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                        futs = [pool.submit(ctx.scheduler.sync_local_host, True)]
                        futs.extend(pool.submit(ctx.scheduler.sync_account, a["id"], True) for a in remote_accs)
                        for fut in concurrent.futures.as_completed(futs):
                            results.append(fut.result())
                    self._send_json({"ok": True, "results": results})
                    return

                if path == "/api/checkin-all":
                    force = bool(body.get("force", False))
                    pool_group = str(body.get("pool_group", "gemini"))
                    lstate = ctx.db.get_local_host_state()
                    active_local_id = "" if lstate.get("switch_suspected") else (lstate.get("active_account_id") or "")
                    enabled = [
                        a
                        for a in ctx.db.list_accounts()
                        if a["enabled"]
                        and (a["transport"] in ("wsl", "ssh", "docker", "instabox", "http_pull") or a["id"] == active_local_id)
                    ]
                    results = []
                    for a in enabled:
                        if not force and not a["checkin_enabled"]:
                            continue
                        results.append(
                            ctx.scheduler.checkin_account(
                                a["id"],
                                trigger_type="manual",
                                pool_group=pool_group,
                                force=force,
                            )
                        )
                    self._send_json({"ok": True, "results": results})
                    return

                # /api/accounts/<id>/<action>
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "accounts":
                    acc_id, action = parts[2], parts[3]
                    if action == "sync":
                        res = ctx.scheduler.sync_account(acc_id, include_transcripts=True)
                        self._send_json(res, status=200 if res.get("ok") else 400)
                        return
                    if action == "checkin":
                        pool_group = str(body.get("pool_group", "gemini"))
                        force = bool(body.get("force", True))
                        res = ctx.scheduler.checkin_account(
                            acc_id, trigger_type="manual", pool_group=pool_group, force=force
                        )
                        self._send_json(res, status=200 if res.get("ok") else 400)
                        return
                    if action == "test":
                        acc = ctx.db.get_account(acc_id)
                        if not acc:
                            # Allow testing unsaved config passed directly in body
                            acc = body
                        else:
                            acc = {**acc, **body}
                        snap = fetch_account_usage(acc, timeout=45)
                        self._send_json({"ok": True, "snapshot": snap})
                        return

                if path == "/api/accounts/test-draft":
                    snap = fetch_account_usage(body, timeout=45)
                    self._send_json({"ok": True, "snapshot": snap})
                    return

                # Remote node_agent.py push endpoint
                if path == "/api/agent/push":
                    expected_token = str(ctx.db.get_setting("hub_api_token", ""))
                    auth = (self.headers.get("Authorization") or "").strip()
                    provided = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                    if expected_token and provided != expected_token:
                        self._send_json({"ok": False, "error": "Unauthorized"}, status=401)
                        return

                    acc_id = str(body.get("account_id") or "").strip()
                    if not acc_id:
                        self._send_json({"ok": False, "error": "Missing account_id"}, status=400)
                        return
                    acc = ctx.db.get_account(acc_id)
                    if not acc:
                        self._send_json({"ok": False, "error": f"Unknown account_id: {acc_id}"}, status=404)
                        return

                    saved_snap = None
                    if body.get("usage_payload"):
                        snap_norm = parse_agy_usage_payload(body["usage_payload"])
                        saved_snap = ctx.db.record_quota_snapshot(acc_id, snap_norm)
                        ctx.db.update_account_sync_status(acc_id, "ok", "")

                    new_events = 0
                    if body.get("events"):
                        pricing_rules = ctx.db.get_setting("pricing_rules")
                        hydrated = _hydrate_remote_tuples(body["events"], pricing_rules)
                        new_events = ctx.db.insert_usage_events(acc_id, hydrated)

                    if body.get("checkin_log"):
                        log_entry = dict(body["checkin_log"])
                        log_entry["account_id"] = acc_id
                        ctx.db.record_checkin_log(log_entry)
                        if log_entry.get("status") == "success":
                            ctx.db.update_account_last_checkin(acc_id, log_entry.get("finished_at"))

                    self._send_json(
                        {"ok": True, "account_id": acc_id, "new_events": new_events, "snapshot": saved_snap}
                    )
                    return

                self._send_json({"ok": False, "error": "Not found"}, status=404)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_PUT(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            parts = [p for p in path.split("/") if p]

            try:
                body = self._read_json_body()
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "accounts":
                    body["id"] = parts[2]
                    acc = ctx.db.upsert_account(body)
                    self._send_json({"ok": True, "account": acc})
                    return

                if path == "/api/settings":
                    pricing_changed = "pricing_rules" in body
                    updated = ctx.db.set_settings(body)
                    recomputed = 0
                    if pricing_changed:
                        recomputed = ctx.db.recompute_all_event_costs(updated["pricing_rules"])
                    self._send_json({"ok": True, "settings": updated, "recomputed_events": recomputed})
                    return

                self._send_json({"ok": False, "error": "Not found"}, status=404)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "accounts":
                deleted = ctx.db.delete_account(parts[2])
                self._send_json({"ok": deleted}, status=200 if deleted else 404)
                return
            self._send_json({"ok": False, "error": "Not found"}, status=404)

    return HubHandler


def run_server(host: str = "127.0.0.1", port: int = 8787, db_path: Path = DEFAULT_DB) -> None:
    ctx = HubContext(db_path=db_path, start_scheduler=True)
    server = ThreadingHTTPServer((host, port), make_handler(ctx))

    def _shutdown(*_args: Any) -> None:
        ctx.scheduler.stop()
        server.shutdown()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    print(f"Antigravity Pro Hub running at http://{host}:{port}  (DB: {db_path})", flush=True)
    try:
        server.serve_forever()
    finally:
        ctx.scheduler.stop()
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Pro Hub — 4-Account Quota, Analytics & 5h Check-in Daemon")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="HTTP port (default: 8787)")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database file path")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, db_path=Path(args.db))


if __name__ == "__main__":
    main()
