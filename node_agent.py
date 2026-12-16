#!/usr/bin/env python3
"""Standalone zero-dependency remote node agent for Antigravity Pro Hub.

Run on any VPS, WSL user, Docker container, or secondary machine where official `agy` is logged in:

Mode 1 (Pull HTTP Server — recommended when Hub can reach this node over LAN/VPN/localhost):
    python3 node_agent.py --serve --host 0.0.0.0 --port 8791 --token YOUR_SECRET

Mode 2 (Push Daemon — recommended when node is behind NAT; also supports local smart 5h check-in):
    python3 node_agent.py --push --hub http://127.0.0.1:8787 --account pro-4 --token HUB_API_TOKEN --auto-checkin
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Disable agy CLI background auto-updater during headless background polling / check-ins
os.environ["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"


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


def resolve_agy(agy_bin: str) -> str:
    found = shutil.which(agy_bin)
    if found:
        return found
    for extra in ("~/.local/bin/agy", "~/.agy/bin/agy", "/usr/local/bin/agy"):
        p = os.path.expanduser(extra)
        if os.path.isfile(p):
            return p
    return agy_bin


def extract_json(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e > s:
        return json.loads(text[s : e + 1])
    raise ValueError(f"Non-JSON output: {text[:200]}")


def _popen_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = si
    return kwargs


def run_agy_usage(agy_bin: str) -> dict[str, Any]:
    proc = subprocess.run(
        [resolve_agy(agy_bin), "usage", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        **_popen_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or f"rc={proc.returncode}").strip())
    return extract_json(proc.stdout)


def run_agy_checkin(agy_bin: str, model: str, prompt: str, timeout: int = 90) -> dict[str, Any]:
    proc = subprocess.run(
        [
            resolve_agy(agy_bin),
            "-p",
            prompt,
            "--model",
            model,
            "--disable-slash-commands",
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout}s",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout + 20,
        **_popen_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or f"rc={proc.returncode}").strip())
    return extract_json(proc.stdout)


def scan_transcript_tuples(brain_dir: str, since_ts: str = "") -> list[list[Any]]:
    raw = os.path.expanduser(brain_dir or "~/.gemini/antigravity/brain")
    roots = [raw]
    if raw.endswith("/antigravity/brain"):
        roots.append(raw[: -len("/antigravity/brain")] + "/antigravity-cli/brain")
    elif raw.endswith("/antigravity-cli/brain"):
        roots.append(raw[: -len("/antigravity-cli/brain")] + "/antigravity/brain")
    else:
        roots.append(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
    out: list[list[Any]] = []
    seen: set[str] = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        pattern = os.path.join(root, "*", ".system_generated", "logs", "transcript.jsonl")
        for fpath in glob.glob(pattern):
            if fpath in seen:
                continue
            seen.add(fpath)
            parts = fpath.replace("\\", "/").split("/")
            conv_id = parts[-4] if len(parts) >= 4 else "unknown"
            last_m = None
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                    for idx, line in enumerate(fh):
                        if not line.strip():
                            continue
                        try:
                            d = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if d.get("model"):
                            last_m = str(d["model"])
                        if d.get("input_tokens") is None and d.get("output_tokens") is None:
                            continue
                        ts = str(d.get("created_at") or "").strip()
                        if not ts or (since_ts and ts < since_ts):
                            continue
                        i = int(d.get("input_tokens") or 0)
                        c = int(d.get("cache_read_tokens") or 0)
                        o = int(d.get("output_tokens") or 0)
                        if i + c + o <= 0:
                            continue
                        m = str(d.get("model") or last_m or "gemini-4-neon")
                        st = d.get("step_index", idx)
                        out.append([f"{conv_id}:{st}:{ts}", conv_id, ts, m, i, c, o])
            except OSError:
                continue
    return out


def serve_pull_mode(host: str, port: int, token: str, agy_bin: str, brain_dir: str) -> None:
    class AgentHandler(BaseHTTPRequestHandler):
        def _auth_ok(self) -> bool:
            if not token:
                return True
            hdr = (self.headers.get("Authorization") or "").strip()
            return hdr == f"Bearer {token}"

        def _json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._json({"error": "Unauthorized"}, 401)
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                if parsed.path == "/health":
                    self._json({"ok": True, "time": utc_now_iso()})
                elif parsed.path == "/usage":
                    self._json(run_agy_usage(agy_bin))
                elif parsed.path == "/transcripts":
                    since = qs.get("since", [""])[0]
                    self._json({"events": scan_transcript_tuples(brain_dir, since)})
                else:
                    self._json({"error": "Not found"}, 404)
            except Exception as exc:
                self._json({"error": str(exc)}, 500)

        def do_POST(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._json({"error": "Unauthorized"}, 401)
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            try:
                if self.path == "/checkin":
                    model = str(body.get("model") or "gemini-4-hydrogen-low")
                    prompt = str(body.get("prompt") or "Reply with OK only.")
                    timeout = int(body.get("timeout") or 90)
                    self._json(run_agy_checkin(agy_bin, model, prompt, timeout))
                else:
                    self._json({"error": "Not found"}, 404)
            except Exception as exc:
                self._json({"error": str(exc)}, 500)

    srv = ThreadingHTTPServer((host, port), AgentHandler)
    print(f"node_agent listening on http://{host}:{port}", flush=True)
    srv.serve_forever()


def _extract_gemini_5h_reset(usage_payload: dict[str, Any]) -> tuple[float | None, str]:
    groups = ((usage_payload.get("command") or {}).get("data") or {}).get("groups") or []
    for g in groups:
        for b in g.get("buckets") or []:
            if (b.get("id") or "").lower() == "gemini-5h":
                rem = b.get("remaining_fraction")
                return (float(rem) if rem is not None else None), str(b.get("reset_time") or "")
    return None, ""


def run_push_loop(
    hub_url: str,
    account_id: str,
    token: str,
    agy_bin: str,
    brain_dir: str,
    interval: int,
    auto_checkin: bool,
    checkin_model: str,
) -> None:
    endpoint = hub_url.rstrip("/") + "/api/agent/push"
    last_checkin_mono = 0.0
    print(f"node_agent pushing to {endpoint} as {account_id} every {interval}s", flush=True)

    while True:
        try:
            usage = run_agy_usage(agy_bin)
            events = scan_transcript_tuples(brain_dir)
            checkin_log = None

            if auto_checkin:
                rem, rst = _extract_gemini_5h_reset(usage)
                rst_dt = parse_iso(rst)
                now = datetime.now(timezone.utc)
                active = bool(rst_dt and rst_dt.year > 1971 and rst_dt > now)
                if not active and (time.monotonic() - last_checkin_mono) >= 1800:
                    last_checkin_mono = time.monotonic()
                    started = utc_now_iso()
                    t0 = time.monotonic()
                    try:
                        res = run_agy_checkin(agy_bin, checkin_model, "Reply with OK only.")
                        time.sleep(2.5)
                        usage = run_agy_usage(agy_bin)
                        after_rem, after_rst = _extract_gemini_5h_reset(usage)
                        checkin_log = {
                            "pool_group": "gemini",
                            "trigger_type": "auto_smart",
                            "model": checkin_model,
                            "started_at": started,
                            "finished_at": utc_now_iso(),
                            "status": "success",
                            "before_5h_rem": rem,
                            "before_5h_reset": rst,
                            "after_5h_rem": after_rem,
                            "after_5h_reset": after_rst,
                            "tokens_used": int((res.get("usage") or {}).get("total_tokens") or 0),
                            "duration_sec": round(time.monotonic() - t0, 2),
                            "message": str(res.get("response") or "OK")[:200],
                        }
                    except Exception as exc:
                        checkin_log = {
                            "pool_group": "gemini",
                            "trigger_type": "auto_smart",
                            "model": checkin_model,
                            "started_at": started,
                            "finished_at": utc_now_iso(),
                            "status": "error",
                            "before_5h_rem": rem,
                            "before_5h_reset": rst,
                            "message": str(exc)[:300],
                        }

            payload: dict[str, Any] = {
                "account_id": account_id,
                "usage_payload": usage,
                "events": events,
            }
            if checkin_log:
                payload["checkin_log"] = checkin_log

            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(f"[{utc_now_iso()}] push ok: {resp.read().decode('utf-8', 'replace')[:180]}", flush=True)
        except Exception as exc:
            print(f"[{utc_now_iso()}] push error: {exc}", flush=True)
        time.sleep(max(30, interval))


def main() -> None:
    p = argparse.ArgumentParser(description="Antigravity Pro Hub Remote Node Agent")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true", help="Run HTTP pull server mode")
    mode.add_argument("--push", action="store_true", help="Run HTTP push daemon mode")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8791)
    p.add_argument("--hub", default="http://127.0.0.1:8787")
    p.add_argument("--account", default="pro-2")
    p.add_argument("--token", default="")
    p.add_argument("--agy-bin", default="agy")
    p.add_argument("--brain-dir", default="~/.gemini/antigravity/brain")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--auto-checkin", action="store_true")
    p.add_argument("--checkin-model", default="gemini-4-hydrogen-low")
    args = p.parse_args()

    if args.serve:
        serve_pull_mode(args.host, args.port, args.token, args.agy_bin, args.brain_dir)
    else:
        run_push_loop(
            args.hub,
            args.account,
            args.token,
            args.agy_bin,
            args.brain_dir,
            args.interval,
            args.auto_checkin,
            args.checkin_model,
        )


if __name__ == "__main__":
    main()
