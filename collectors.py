"""Official agy CLI & transcript collectors across Local, WSL, SSH, Docker, and HTTP Agent transports."""

from __future__ import annotations

import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from db import parse_iso, utc_now_iso
from pricing import compute_turn_cost_usd
from win_hidden_exec import run_on_hidden_desktop
from wsl_proxy_bridge import (
    _resolve_wsl_exe,
    detect_windows_system_proxy,
    get_wsl_proxy_url,
    invalidate_wsl_proxy_bridge,
    is_wsl_proxy_bridge_alive,
)

# Prevent official `agy` CLI from spawning detached `--bg-updater` -> `agy --version`
# during silent background quota polling / check-ins (on Windows 11 with Windows Terminal
# as Default Terminal, that detached grandchild triggers a visible DCOM terminal flash).
os.environ["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"

if sys.platform == "win32":
    # Ask wsl.exe to emit UTF-8 diagnostic output instead of UTF-16LE with embedded NUL bytes
    os.environ.setdefault("WSL_UTF8", "1")


def _popen_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = si
    return kwargs


def _extract_json_object(stdout: str) -> dict[str, Any]:
    """Parse the JSON object emitted by `agy usage --json` or `agy -p --output-format json`."""
    text = (stdout or "").strip()
    if not text:
        raise ValueError("Empty stdout from agy command")
    # Try whole payload first
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Try line by line from bottom (skipping progress banners if any)
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    # Fallback slice from first { to last }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(text[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"Could not parse JSON from agy output: {text[:240]}")


def parse_agy_usage_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize `agy usage --json` envelope into flat quota snapshot fields."""
    status = payload.get("status")
    if status and status != "SUCCESS":
        raise RuntimeError(payload.get("error") or f"agy usage returned status={status}")

    groups = ((payload.get("command") or {}).get("data") or {}).get("groups")
    if groups is None:
        # Also accept pre-flattened snapshot payload from HTTP agent
        if "gemini_weekly_rem" in payload or "gemini_5h_rem" in payload:
            return {
                "captured_at": payload.get("captured_at") or utc_now_iso(),
                "gemini_weekly_rem": payload.get("gemini_weekly_rem"),
                "gemini_weekly_reset": payload.get("gemini_weekly_reset") or "",
                "gemini_5h_rem": payload.get("gemini_5h_rem"),
                "gemini_5h_reset": payload.get("gemini_5h_reset") or "",
                "p3_weekly_rem": payload.get("p3_weekly_rem"),
                "p3_weekly_reset": payload.get("p3_weekly_reset") or "",
                "p3_5h_rem": payload.get("p3_5h_rem"),
                "p3_5h_reset": payload.get("p3_5h_reset") or "",
                "raw_json": json.dumps(payload, ensure_ascii=False),
            }
        raise ValueError("Missing command.data.groups in agy usage JSON")

    buckets_by_id: dict[str, dict[str, Any]] = {}
    for g in groups:
        g_name = (g.get("name") or "").lower()
        for b in g.get("buckets") or []:
            bid = (b.get("id") or "").lower()
            if bid:
                buckets_by_id[bid] = b
            else:
                win = (b.get("window") or "").lower()
                if "gemini" in g_name and win in ("weekly", "5h"):
                    buckets_by_id[f"gemini-{win}"] = b
                elif ("claude" in g_name or "gpt" in g_name or "3p" in g_name) and win in ("weekly", "5h"):
                    buckets_by_id[f"3p-{win}"] = b

    def _bucket(key: str) -> tuple[float | None, str]:
        b = buckets_by_id.get(key)
        if not b:
            return None, ""
        rem = b.get("remaining_fraction")
        rem_f = float(rem) if rem is not None else None
        rst = str(b.get("reset_time") or "")
        return rem_f, rst

    gw_rem, gw_rst = _bucket("gemini-weekly")
    g5_rem, g5_rst = _bucket("gemini-5h")
    p3w_rem, p3w_rst = _bucket("3p-weekly")
    p35_rem, p35_rst = _bucket("3p-5h")

    return {
        "captured_at": utc_now_iso(),
        "gemini_weekly_rem": gw_rem,
        "gemini_weekly_reset": gw_rst,
        "gemini_5h_rem": g5_rem,
        "gemini_5h_reset": g5_rst,
        "p3_weekly_rem": p3w_rem,
        "p3_weekly_reset": p3w_rst,
        "p3_5h_rem": p35_rem,
        "p3_5h_reset": p35_rst,
        "raw_json": json.dumps(payload, ensure_ascii=False),
    }


def _expand_brain_dirs(brain_dir: str) -> list[str]:
    """Return both Antigravity App (`antigravity/brain`) and CLI (`antigravity-cli/brain`) directories."""
    raw = os.path.expanduser(brain_dir or "~/.gemini/antigravity/brain")
    dirs = [raw]
    norm = raw.replace("\\", "/")
    if norm.endswith("/antigravity/brain"):
        dirs.append(raw[: -len("antigravity/brain")] + os.path.join("antigravity-cli", "brain"))
    elif norm.endswith("/antigravity-cli/brain"):
        dirs.append(raw[: -len("antigravity-cli/brain")] + os.path.join("antigravity", "brain"))
    else:
        dirs.append(str(Path.home() / ".gemini" / "antigravity-cli" / "brain"))
    seen: set[str] = set()
    result: list[str] = []
    for d in dirs:
        key = os.path.normcase(os.path.normpath(d))
        if key not in seen:
            seen.add(key)
            result.append(d)
    return result


def scan_local_transcripts(
    brain_dir: str,
    pricing_rules: dict[str, Any] | None = None,
    since_ts: str = "",
) -> list[dict[str, Any]]:
    """Scan both Antigravity App and CLI transcript.jsonl files into normalized usage events."""
    events: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    since_epoch = 0.0
    if since_ts:
        dt = parse_iso(since_ts)
        if dt:
            since_epoch = dt.timestamp() - 3600.0
    for root_dir in _expand_brain_dirs(brain_dir):
        if not root_dir or not os.path.isdir(root_dir):
            continue
        pattern = os.path.join(root_dir, "*", ".system_generated", "logs", "transcript.jsonl")
        for fpath in glob.glob(pattern):
            norm_f = os.path.normcase(os.path.abspath(fpath))
            if norm_f in seen_files:
                continue
            seen_files.add(norm_f)
            if since_epoch > 0:
                try:
                    if os.path.getmtime(fpath) < since_epoch:
                        continue
                except OSError:
                    pass
            parts = Path(fpath).parts
            conv_id = parts[-4] if len(parts) >= 4 else Path(fpath).parent.name
            last_model: str | None = None
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                    for line_no, line in enumerate(fh):
                        if not line.strip():
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if rec.get("model"):
                            last_model = str(rec["model"])
                        if rec.get("input_tokens") is None and rec.get("output_tokens") is None:
                            continue
                        ts = str(rec.get("created_at") or "").strip()
                        if not ts:
                            continue
                        if since_ts and ts < since_ts:
                            continue
                        in_t = int(rec.get("input_tokens") or 0)
                        ca_t = int(rec.get("cache_read_tokens") or 0)
                        out_t = int(rec.get("output_tokens") or 0)
                        if in_t + ca_t + out_t <= 0:
                            continue
                        raw_model = str(rec.get("model") or last_model or "gemini-4-neon")
                        family, pool_group, cost = compute_turn_cost_usd(
                            raw_model, ts, in_t, ca_t, out_t, pricing_rules
                        )
                        step_idx = rec.get("step_index", line_no)
                        events.append(
                            {
                                "source_key": f"{conv_id}:{step_idx}:{ts}",
                                "conversation_id": conv_id,
                                "ts": ts,
                                "model": raw_model,
                                "model_family": family,
                                "pool_group": pool_group,
                                "input_tokens": in_t,
                                "cache_read_tokens": ca_t,
                                "output_tokens": out_t,
                                "cost_usd": cost,
                            }
                        )
            except OSError:
                continue
    return events


REMOTE_TRANSCRIPT_SCANNER_PY = r"""
import datetime, glob, json, os, sys
raw = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/.gemini/antigravity/brain")
since = sys.argv[2] if len(sys.argv) > 2 else ""
since_epoch = 0.0
if since:
    try:
        s = since[:-1] + "+00:00" if since.endswith("Z") else since
        since_epoch = datetime.datetime.fromisoformat(s).timestamp() - 3600.0
    except Exception:
        since_epoch = 0.0
roots = [raw]
if raw.endswith("/antigravity/brain"):
    roots.append(raw[:-len("/antigravity/brain")] + "/antigravity-cli/brain")
elif raw.endswith("/antigravity-cli/brain"):
    roots.append(raw[:-len("/antigravity-cli/brain")] + "/antigravity/brain")
else:
    roots.append(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
out = []
seen = set()
for brain in roots:
    if not os.path.isdir(brain):
        continue
    for fpath in glob.glob(os.path.join(brain, "*", ".system_generated", "logs", "transcript.jsonl")):
        if fpath in seen:
            continue
        seen.add(fpath)
        if since_epoch > 0:
            try:
                if os.path.getmtime(fpath) < since_epoch:
                    continue
            except OSError:
                pass
        parts = fpath.replace("\\", "/").split("/")
        conv_id = parts[-4] if len(parts) >= 4 else "unknown"
        last_m = None
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                for idx, line in enumerate(fh):
                    if not line.strip(): continue
                    try: d = json.loads(line)
                    except Exception: continue
                    if d.get("model"): last_m = str(d["model"])
                    if d.get("input_tokens") is None and d.get("output_tokens") is None: continue
                    ts = str(d.get("created_at") or "").strip()
                    if not ts or (since and ts < since): continue
                    i = int(d.get("input_tokens") or 0)
                    c = int(d.get("cache_read_tokens") or 0)
                    o = int(d.get("output_tokens") or 0)
                    if i + c + o <= 0: continue
                    m = str(d.get("model") or last_m or "gemini-4-neon")
                    st = d.get("step_index", idx)
                    out.append([f"{conv_id}:{st}:{ts}", conv_id, ts, m, i, c, o])
        except OSError:
            continue
print(json.dumps(out))
""".strip()


def _hydrate_remote_tuples(
    tuples: list[list[Any]], pricing_rules: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for row in tuples:
        if not isinstance(row, list) or len(row) < 7:
            continue
        source_key, conv_id, ts, raw_model, in_t, ca_t, out_t = row[:7]
        in_i, ca_i, out_i = int(in_t), int(ca_t), int(out_t)
        family, pool_group, cost = compute_turn_cost_usd(
            str(raw_model), str(ts), in_i, ca_i, out_i, pricing_rules
        )
        events.append(
            {
                "source_key": str(source_key),
                "conversation_id": str(conv_id),
                "ts": str(ts),
                "model": str(raw_model),
                "model_family": family,
                "pool_group": pool_group,
                "input_tokens": in_i,
                "cache_read_tokens": ca_i,
                "output_tokens": out_i,
                "cost_usd": cost,
            }
        )
    return events


def _run_subprocess(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    exec_cmd = list(cmd)
    if exec_cmd and sys.platform == "win32" and exec_cmd[0].lower() in ("wsl", "wsl.exe"):
        exec_cmd[0] = _resolve_wsl_exe(exec_cmd[0])
    if sys.platform == "win32":
        hidden_res = run_on_hidden_desktop(exec_cmd, timeout=timeout)
        if hidden_res is not None:
            return hidden_res
    try:
        return subprocess.run(
            exec_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_popen_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        exe_label = Path(exec_cmd[0]).name if exec_cmd else "command"
        raise TimeoutError(f"执行超时（{exe_label} >{timeout}s），请检查远端或 WSL 节点响应") from exc


def _resolve_local_agy(agy_bin: str) -> str:
    candidate = (agy_bin or "agy").strip()
    found = shutil.which(candidate)
    if found:
        return found
    if sys.platform == "win32":
        fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        if fallback.exists():
            return str(fallback)
    return candidate


def _build_remote_wrapper(
    transport: str,
    cfg: dict[str, Any],
    remote_bash_cmd: str,
    *,
    ssh_endpoint_override: tuple[str, int] | None = None,
    ssh_connect_timeout: int = 15,
    ssh_connection_attempts: int = 2,
) -> list[str]:
    """Wrap a bash command for WSL, SSH, or Docker execution."""
    if transport == "wsl":
        distro = (cfg.get("wsl_distro") or "").strip()
        user = (cfg.get("wsl_user") or "").strip()
        cmd = ["wsl.exe"]
        if distro:
            cmd += ["-d", distro]
        if user:
            cmd += ["-u", user]
        cmd += ["--", "bash", "-lc", remote_bash_cmd]
        return cmd

    if transport == "ssh":
        host = (cfg.get("ssh_host") or "").strip()
        if not host:
            raise ValueError("SSH transport requires ssh_host")
        user = (cfg.get("ssh_user") or "").strip()
        port = str(cfg.get("ssh_port") or 22)
        key = (cfg.get("ssh_key") or "").strip()
        known_hosts = (cfg.get("ssh_known_hosts") or "").strip()
        run_as = (cfg.get("ssh_run_as") or "").strip()
        remote_home = (cfg.get("remote_home") or "").strip()
        connect_host = ssh_endpoint_override[0] if ssh_endpoint_override else host
        connect_port = str(ssh_endpoint_override[1]) if ssh_endpoint_override else port
        target = f"{user}@{connect_host}" if user else connect_host
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={max(3, int(ssh_connect_timeout))}",
            "-o",
            f"ConnectionAttempts={max(1, int(ssh_connection_attempts))}",
            "-o",
            "ServerAliveInterval=10",
            "-o",
            "ServerAliveCountMax=3",
            "-p",
            connect_port,
        ]
        if ssh_endpoint_override:
            host_key_alias = host if str(port) == "22" else f"[{host}]:{port}"
            cmd += ["-o", f"HostKeyAlias={host_key_alias}"]
        if known_hosts:
            kh_path = os.path.expanduser(known_hosts)
            kh_opt = f'UserKnownHostsFile="{kh_path}"' if " " in kh_path else f"UserKnownHostsFile={kh_path}"
            cmd += ["-o", kh_opt, "-o", "StrictHostKeyChecking=yes"]
        else:
            cmd += ["-o", "StrictHostKeyChecking=accept-new"]
        if key:
            cmd += ["-i", os.path.expanduser(key)]
        inner_cmd = f"export HOME={shlex.quote(remote_home)}; {remote_bash_cmd}" if remote_home else remote_bash_cmd
        if run_as and run_as != user:
            q_user = shlex.quote(run_as)
            q_inner = shlex.quote(inner_cmd)
            remote_exec = (
                f'if [ "$(id -u)" -eq 0 ]; then '
                f"runuser -u {q_user} -- bash -lc {q_inner}; "
                f"else sudo -n -u {q_user} -- bash -lc {q_inner}; fi"
            )
        else:
            remote_exec = f"bash -lc {shlex.quote(inner_cmd)}"
        cmd += [target, remote_exec]
        return cmd

    if transport == "docker":
        container = (cfg.get("docker_container") or "").strip()
        if not container:
            raise ValueError("Docker transport requires docker_container")
        user = (cfg.get("docker_user") or "").strip()
        cmd = ["docker", "exec"]
        if user:
            cmd += ["-u", user]
        cmd += [container, "bash", "-lc", remote_bash_cmd]
        return cmd

    if transport == "instabox":
        box_name = (cfg.get("box_name") or "").strip()
        if not box_name:
            raise ValueError("InstaBox transport requires box_name (e.g. mybox)")
        distro = (cfg.get("wsl_distro") or "Ubuntu-24.04").strip()
        wsl_user = (cfg.get("wsl_user") or "").strip()
        ib_bin = (cfg.get("ib_bin") or "ib").strip()
        remote_home = (cfg.get("remote_home") or "/data/home").strip()
        cmd = ["wsl.exe"]
        if distro:
            cmd += ["-d", distro]
        if wsl_user:
            cmd += ["-u", wsl_user]
        wrapped = f"export HOME={shlex.quote(remote_home)}; {remote_bash_cmd}"
        cmd += ["--", ib_bin, "exec", box_name, "--timeout", "90", "--", wrapped]
        return cmd

    raise ValueError(f"Unsupported remote shell transport: {transport}")


def _http_json_request(
    url: str,
    method: str = "GET",
    token: str = "",
    body: dict[str, Any] | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


_TRANSIENT_NET_MARKERS = (
    ": eof",
    "unexpected eof",
    "connection reset by peer",
    "software caused connection abort",
    "broken pipe",
    "tls handshake timeout",
    "i/o timeout",
    "temporary failure in name resolution",
    "connection timed out",
    "operation timed out",
    "timed out",
    "ssh_dispatch_run_fatal",
    "kex_exchange_identification",
    "connection closed by",
    "client_loop: send disconnect",
    "network is unreachable",
    "network is down",
    "host is unreachable",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway timeout",
)

_HARD_SYNC_ERROR_MARKERS = (
    "was revoked",
    "http 401",
    "http 403",
    "permission denied",
    "user location is not supported",
    "location_not_eligible",
    "not installed",
    "requires ",
    "host key verification failed",
)

_SOFT_SYNC_ERROR_MARKERS = (
    "执行超时",
    "please sign in",
    "authentication required",
    "proxyconnect",
    "error connecting to proxy",
    "could not resolve hostname",
    "no route to host",
)


def _clean_cli_error_text(raw_err: str) -> str:
    """Strip Windows wsl.exe UTF-16LE/UTF-8 localhost-proxy boilerplate so real agy errors stay readable."""
    text = raw_err or ""
    if not text:
        return ""
    # Strip complete UTF-16LE wsl.exe diagnostic lines before line-splitting (CJK UTF-16LE bytes can contain 0x0A/0x0D)
    if "\x00" in text:
        def _drop_utf16_wsl_banner(m: re.Match[str]) -> str:
            compact = m.group(0).replace("\x00", "").lower()
            if "localhost" in compact or "nat" in compact or "proxy" in compact:
                return ""
            return m.group(0).replace("\x00", "")

        text = re.sub(r"w\x00s\x00l\x00:.*?(?:\r\x00\n\x00|\n\x00)", _drop_utf16_wsl_banner, text, flags=re.DOTALL | re.IGNORECASE)
        text = text.replace("\x00", "")
    kept: list[str] = []
    for line in text.replace("\r\n", "\n").splitlines():
        s = line.strip()
        low = s.lower()
        if low.startswith("wsl:") and (
            "localhost" in low or "代理" in s or "proxy" in low or "nat" in low
        ):
            continue
        if s:
            kept.append(s)
    return "\n".join(kept).strip()


def _is_transient_network_error(raw_err: str) -> bool:
    low = _clean_cli_error_text(raw_err).lower()
    if "please sign in" in low or "authentication required" in low:
        return False
    return any(m in low for m in _TRANSIENT_NET_MARKERS)


def is_transient_sync_error(raw_err: str) -> bool:
    """Return True for transient network / SSH / post-wake proxy errors that usually self-heal."""
    low = _clean_cli_error_text(raw_err).lower()
    if not low or low.startswith("check-in:"):
        return False
    if any(m in low for m in _HARD_SYNC_ERROR_MARKERS):
        return False
    return any(m in low for m in _TRANSIENT_NET_MARKERS) or any(
        m in low for m in _SOFT_SYNC_ERROR_MARKERS
    )


def _is_proxy_bridge_error(raw_err: str) -> bool:
    low = _clean_cli_error_text(raw_err).lower()
    return (
        "proxyconnect" in low
        or ("127.0.0.1:" in low and "connection refused" in low)
        or "error connecting to proxy" in low
    )


def _wsl_proxy_env_prefix(cfg: dict[str, Any]) -> str:
    """When Windows System Proxy is active, bridge it into WSL2 NAT via hidden stdio tunnel."""
    if sys.platform != "win32":
        return ""
    if cfg.get("disable_proxy_bridge") or os.environ.get("AGY_HUB_DISABLE_WSL_PROXY_BRIDGE") == "1":
        return ""
    distro = (cfg.get("wsl_distro") or "").strip()
    proxy_url = get_wsl_proxy_url(distro=distro)
    if not proxy_url:
        return ""
    q_url = shlex.quote(proxy_url)
    return (
        f"export HTTP_PROXY={q_url} HTTPS_PROXY={q_url} "
        f"http_proxy={q_url} https_proxy={q_url} "
        f"NO_PROXY='localhost,127.0.0.1,::1' no_proxy='localhost,127.0.0.1,::1'; "
    )


def _format_agy_error(prefix: str, raw_err: str) -> str:
    msg = _clean_cli_error_text(raw_err)[:400]
    low = msg.lower()
    if "please sign in" in low or "authentication required" in low:
        return (
            f"{prefix}: {msg}\n"
            "提示：若刚开机或刚切代理，常见于外网/TUN 未连通导致 OAuth 刷新失败，代理恢复后会自动恢复；若代理正常仍报此错请重新登录。"
        )
    return f"{prefix}: {msg}"


def fetch_local_usage(agy_bin: str = "agy", timeout: int = 60) -> dict[str, Any]:
    """Fetch live quota snapshot directly from this PC's official `agy usage --json`."""
    exe = _resolve_local_agy(agy_bin)
    cmd = [exe, "usage", "--json"]
    proc = _run_subprocess(cmd, timeout=timeout)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        if _is_transient_network_error(err):
            time.sleep(1.5)
            proc = _run_subprocess(cmd, timeout=timeout)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(_format_agy_error("local agy usage failed", err))
    payload = _extract_json_object(proc.stdout)
    return parse_agy_usage_payload(payload)


def _linux_agy_prefix(agy_bin: str) -> str:
    """Resolve native Linux agy binary cleanly (never accidentally invoking Windows /mnt/c/.../agy.exe in WSL)."""
    b = (agy_bin or "agy").strip()
    env_guard = "export AGY_CLI_DISABLE_AUTO_UPDATE=true;"
    if b == "agy":
        return f'{env_guard} AGY_CMD="$HOME/.local/bin/agy"; [ -x "$AGY_CMD" ] || AGY_CMD="$(PATH=/usr/local/bin:/usr/bin:/bin command -v agy || true)"; [ -n "$AGY_CMD" ] || {{ echo "Native Linux agy not installed in $HOME/.local/bin/agy" >&2; exit 127; }}; "$AGY_CMD"'
    return f'{env_guard} PATH="$HOME/.local/bin:$HOME/.agy/bin:/usr/local/bin:/usr/bin:/bin"; {shlex.quote(b)}'


def _connect_via_proxy(
    target_host: str,
    target_port: int,
    proxy_scheme: str,
    proxy_host: str,
    proxy_port: int,
    timeout: float = 12.0,
) -> socket.socket:
    """Open a TCP tunnel to (target_host, target_port) through an HTTP CONNECT or SOCKS5 proxy."""
    sock = socket.create_connection((proxy_host, int(proxy_port)), timeout=timeout)
    try:
        sock.settimeout(timeout)
        if proxy_scheme in ("socks5h", "socks5"):
            sock.sendall(b"\x05\x01\x00")
            resp = sock.recv(2)
            if len(resp) < 2 or resp[0] != 5 or resp[1] != 0:
                raise OSError(f"SOCKS5 handshake rejected: {resp!r}")
            host_bytes = target_host.encode("idna")
            if len(host_bytes) > 255:
                raise ValueError("Target hostname too long for SOCKS5")
            req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + int(target_port).to_bytes(2, "big")
            sock.sendall(req)
            hdr = sock.recv(4)
            if len(hdr) < 4 or hdr[0] != 5 or hdr[1] != 0:
                raise OSError(f"SOCKS5 CONNECT failed: {hdr!r}")
            atyp = hdr[3]
            if atyp == 1:
                sock.recv(6)
            elif atyp == 3:
                ln = sock.recv(1)
                if ln:
                    sock.recv(ln[0] + 2)
            elif atyp == 4:
                sock.recv(18)
        else:
            host_hdr = f"[{target_host}]:{int(target_port)}" if ":" in target_host else f"{target_host}:{int(target_port)}"
            req = f"CONNECT {host_hdr} HTTP/1.1\r\nHost: {host_hdr}\r\nProxy-Connection: Keep-Alive\r\n\r\n".encode("ascii")
            sock.sendall(req)
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError("Proxy closed before CONNECT response")
                buf.extend(chunk)
                if len(buf) > 16384:
                    raise OSError("Proxy CONNECT header too large")
            status_line = buf.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            if " 200" not in status_line:
                raise OSError(f"Proxy CONNECT failed: {status_line}")
        sock.settimeout(None)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


@contextmanager
def _open_ssh_proxy_tunnel(
    target_host: str,
    target_port: int,
    proxy_scheme: str,
    proxy_host: str,
    proxy_port: int,
) -> Iterator[int]:
    """In-process loopback TCP tunnel for OpenSSH -> Windows System Proxy (zero ProxyCommand / zero console flash)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.5)
    local_port = int(srv.getsockname()[1])
    stop_ev = threading.Event()
    active_socks: list[socket.socket] = []
    socks_lock = threading.Lock()

    def _pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while not stop_ev.is_set():
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _handle_client(client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            upstream = _connect_via_proxy(target_host, target_port, proxy_scheme, proxy_host, proxy_port)
            with socks_lock:
                active_socks.extend([client, upstream])
            t1 = threading.Thread(target=_pump, args=(client, upstream), daemon=True)
            t2 = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except OSError:
            pass
        finally:
            for s in (client, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _accept_loop() -> None:
        while not stop_ev.is_set():
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=_handle_client, args=(c,), daemon=True).start()

    t_acc = threading.Thread(target=_accept_loop, name="agy-ssh-proxy-tunnel", daemon=True)
    t_acc.start()
    try:
        yield local_port
    finally:
        stop_ev.set()
        try:
            srv.close()
        except OSError:
            pass
        with socks_lock:
            for s in active_socks:
                try:
                    s.close()
                except OSError:
                    pass
            active_socks.clear()


def _detect_ssh_fallback_proxy(cfg: dict[str, Any]) -> tuple[str, str, int] | None:
    if sys.platform != "win32":
        return None
    if cfg.get("disable_proxy_fallback") or os.environ.get("AGY_HUB_DISABLE_SSH_PROXY_FALLBACK") == "1":
        return None
    detected = detect_windows_system_proxy(check_reachable=True)
    if detected and detected[0] in ("http", "socks5h", "socks5"):
        return detected
    return None


def _run_ssh_command(
    cfg: dict[str, Any],
    remote_cmd: str,
    timeout: int,
    *,
    retry_transient_any_rc: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run an SSH command directly first; on transient timeout/drop, auto-fallback through Windows System Proxy."""
    fallback_proxy = _detect_ssh_fallback_proxy(cfg)
    # When a local system proxy fallback is ready, fail direct port 22 faster (10s x 1) so fallback heals quickly.
    cmd = _build_remote_wrapper(
        "ssh",
        cfg,
        remote_cmd,
        ssh_connect_timeout=10 if fallback_proxy else 15,
        ssh_connection_attempts=1 if fallback_proxy else 2,
    )
    proc = _run_subprocess(cmd, timeout=timeout)
    if proc.returncode == 0:
        return proc

    err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
    can_retry = (
        _is_transient_network_error(err)
        if retry_transient_any_rc
        else (proc.returncode == 255 and _is_transient_network_error(err))
    )
    if not can_retry:
        return proc

    if fallback_proxy:
        scheme, p_host, p_port = fallback_proxy
        ssh_host = (cfg.get("ssh_host") or "").strip()
        ssh_port = int(cfg.get("ssh_port") or 22)
        try:
            with _open_ssh_proxy_tunnel(ssh_host, ssh_port, scheme, p_host, p_port) as local_port:
                proxy_cmd = _build_remote_wrapper(
                    "ssh",
                    cfg,
                    remote_cmd,
                    ssh_endpoint_override=("127.0.0.1", local_port),
                    ssh_connect_timeout=15,
                    ssh_connection_attempts=1,
                )
                return _run_subprocess(proxy_cmd, timeout=timeout)
        except OSError:
            pass

    time.sleep(1.5)
    return _run_subprocess(cmd, timeout=timeout)


def _run_remote_agy(
    transport: str,
    cfg: dict[str, Any],
    agy_bin: str,
    agy_args: str,
    timeout: int,
    *,
    retry_transient_any_rc: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Execute a remote `agy` CLI command with WSL/SSH proxy recovery and safe transient retry."""
    if transport == "ssh":
        remote_cmd = f"{_linux_agy_prefix(agy_bin)} {agy_args}"
        return _run_ssh_command(cfg, remote_cmd, timeout=timeout, retry_transient_any_rc=retry_transient_any_rc)

    proxy_prefix = _wsl_proxy_env_prefix(cfg) if transport == "wsl" else ""
    remote_cmd = f"{proxy_prefix}{_linux_agy_prefix(agy_bin)} {agy_args}"
    cmd = _build_remote_wrapper(transport, cfg, remote_cmd)
    proc = _run_subprocess(cmd, timeout=timeout)
    if proc.returncode == 0:
        return proc

    err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
    distro = (cfg.get("wsl_distro") or "").strip()
    if (
        transport == "wsl"
        and proxy_prefix
        and (_is_proxy_bridge_error(err) or not is_wsl_proxy_bridge_alive(distro))
    ):
        invalidate_wsl_proxy_bridge(distro)
        proxy_prefix = _wsl_proxy_env_prefix(cfg)
        remote_cmd = f"{proxy_prefix}{_linux_agy_prefix(agy_bin)} {agy_args}"
        cmd = _build_remote_wrapper(transport, cfg, remote_cmd)
        return _run_subprocess(cmd, timeout=timeout)

    if retry_transient_any_rc and _is_transient_network_error(err):
        time.sleep(1.5)
        return _run_subprocess(cmd, timeout=timeout)
    return proc


def fetch_account_usage(account: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    """Fetch live quota snapshot for an account via its configured official transport."""
    transport = account.get("transport", "local_only")
    cfg = account.get("transport_config") or {}
    agy_bin = (cfg.get("agy_bin") or "agy").strip()

    if transport == "local_only":
        raise RuntimeError("此账号为纯本机切换模式（未配置独立后台节点），请在本机切换至该账号后同步，或配置 WSL/SSH/Docker 后台节点。")

    if transport == "http_push":
        raise RuntimeError("http_push nodes report passively via /api/agent/push; run node_agent.py on that host.")

    if transport == "http_pull":
        base_url = (cfg.get("agent_url") or "").rstrip("/")
        if not base_url:
            raise ValueError("http_pull transport requires agent_url")
        token = (cfg.get("agent_token") or "").strip()
        payload = _http_json_request(f"{base_url}/usage", method="GET", token=token, timeout=timeout)
        if "snapshot" in payload:
            return parse_agy_usage_payload(payload["snapshot"])
        return parse_agy_usage_payload(payload)

    if transport == "local":
        return fetch_local_usage(agy_bin=agy_bin, timeout=timeout)

    proc = _run_remote_agy(
        transport, cfg, agy_bin, "usage --json", timeout=timeout, retry_transient_any_rc=True
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(_format_agy_error(f"agy usage failed ({transport})", err))

    payload = _extract_json_object(proc.stdout)
    return parse_agy_usage_payload(payload)


def fetch_account_transcripts(
    account: dict[str, Any],
    pricing_rules: dict[str, Any] | None = None,
    since_ts: str = "",
    timeout: int = 75,
) -> list[dict[str, Any]]:
    """Collect token usage events from an account's Antigravity transcript.jsonl files."""
    transport = account.get("transport", "local_only")
    cfg = account.get("transport_config") or {}
    brain_dir = (cfg.get("brain_dir") or "~/.gemini/antigravity/brain").strip()

    if transport in ("http_push", "local_only"):
        return []

    if transport == "http_pull":
        base_url = (cfg.get("agent_url") or "").rstrip("/")
        if not base_url:
            return []
        token = (cfg.get("agent_token") or "").strip()
        qs = f"?since={urllib.parse.quote(since_ts)}" if since_ts else ""
        try:
            payload = _http_json_request(
                f"{base_url}/transcripts{qs}", method="GET", token=token, timeout=timeout
            )
        except (TimeoutError, OSError, urllib.error.URLError, ValueError):
            return []
        tuples = payload.get("events") or []
        return _hydrate_remote_tuples(tuples, pricing_rules)

    if transport == "local":
        return scan_local_transcripts(brain_dir, pricing_rules=pricing_rules, since_ts=since_ts)

    remote_cmd = (
        f"python3 -c {shlex.quote(REMOTE_TRANSCRIPT_SCANNER_PY)} "
        f"{shlex.quote(brain_dir)} {shlex.quote(since_ts)}"
    )
    try:
        if transport == "ssh":
            proc = _run_ssh_command(cfg, remote_cmd, timeout=timeout, retry_transient_any_rc=True)
        else:
            cmd = _build_remote_wrapper(transport, cfg, remote_cmd)
            proc = _run_subprocess(cmd, timeout=timeout)
    except (TimeoutError, subprocess.TimeoutExpired, OSError):
        return []
    if proc.returncode != 0:
        return []
    text = (proc.stdout or "").strip()
    if not text:
        return []
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end < start:
        return []
    try:
        tuples = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    return _hydrate_remote_tuples(tuples, pricing_rules)


def _summarize_checkin_usage(
    payload: dict[str, Any],
    model: str,
    duration: float,
    pricing_rules: dict[str, Any] | None,
) -> tuple[int, float, float]:
    usage = payload.get("usage") or {}
    in_t = int(usage.get("input_tokens") or 0)
    ca_t = int(usage.get("cache_read_tokens") or 0)
    out_t = int(usage.get("output_tokens") or 0) + int(usage.get("thinking_tokens") or 0)
    # In agy -p JSON, input_tokens includes cache_read_tokens; avoid double counting
    fresh_in = max(0, in_t - ca_t) if in_t >= ca_t else in_t
    _, _, cost = compute_turn_cost_usd(model, utc_now_iso(), fresh_in, ca_t, out_t, pricing_rules)
    total_tokens = int(usage.get("total_tokens") or (fresh_in + ca_t + out_t))
    return total_tokens, cost, float(payload.get("duration_seconds") or duration)


def trigger_account_checkin(
    account: dict[str, Any],
    model: str = "gemini-4-hydrogen-low",
    prompt: str = "Reply with OK only.",
    timeout: int = 90,
    pricing_rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Trigger a minimal official `agy -p` prompt to start the 5-hour quota reset timer."""
    transport = account.get("transport", "local_only")
    cfg = account.get("transport_config") or {}
    agy_bin = (cfg.get("agy_bin") or "agy").strip()
    t0 = time.monotonic()

    if transport == "local_only":
        raise RuntimeError("此账号未配置独立后台节点且当前未在本机登录，无法远程签到。")

    if transport == "http_push":
        raise RuntimeError("http_push nodes execute check-ins locally via node_agent.py; switch to http_pull or SSH/WSL for hub-initiated check-ins.")

    if transport == "http_pull":
        base_url = (cfg.get("agent_url") or "").rstrip("/")
        if not base_url:
            raise ValueError("http_pull transport requires agent_url")
        token = (cfg.get("agent_token") or "").strip()
        payload = _http_json_request(
            f"{base_url}/checkin",
            method="POST",
            token=token,
            body={"model": model, "prompt": prompt, "timeout": timeout},
            timeout=timeout + 15,
        )
        duration = round(time.monotonic() - t0, 2)
        total_tokens, cost, duration_sec = _summarize_checkin_usage(payload, model, duration, pricing_rules)
        return {
            "status": "success" if payload.get("status", "SUCCESS") == "SUCCESS" else "error",
            "tokens_used": total_tokens,
            "cost_usd": cost,
            "duration_sec": duration_sec,
            "message": str(payload.get("response") or payload.get("error") or "OK").strip()[:300],
            "raw": payload,
        }

    if transport == "local":
        exe = _resolve_local_agy(agy_bin)
        cmd = [
            exe,
            "-p",
            prompt,
            "--model",
            model,
            "--disable-slash-commands",
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout}s",
        ]
        proc = _run_subprocess(cmd, timeout=timeout + 20)
    else:
        agy_args = (
            f"-p {shlex.quote(prompt)} --model {shlex.quote(model)} "
            f"--disable-slash-commands --output-format json --print-timeout {int(timeout)}s"
        )
        proc = _run_remote_agy(
            transport, cfg, agy_bin, agy_args, timeout=timeout + 20, retry_transient_any_rc=False
        )

    duration = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(_format_agy_error("agy check-in failed", err))

    payload = _extract_json_object(proc.stdout)
    status = payload.get("status")
    if status and status != "SUCCESS":
        raise RuntimeError(payload.get("error") or f"agy check-in status={status}")

    total_tokens, cost, duration_sec = _summarize_checkin_usage(payload, model, duration, pricing_rules)
    return {
        "status": "success",
        "tokens_used": total_tokens,
        "cost_usd": cost,
        "duration_sec": duration_sec,
        "message": str(payload.get("response") or "OK").strip()[:300],
        "raw": payload,
    }
