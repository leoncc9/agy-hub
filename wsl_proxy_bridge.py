"""Zero-firewall Windows System Proxy -> WSL2 NAT auto-bridge.

In WSL2 NAT mode (the only mode compatible with TUN adapters without
HNS 0x8007054f collisions), WSL ignores Windows localhost proxies (e.g. 127.0.0.1:7897).
When the user runs only Windows System Proxy (without TUN or Allow-LAN), WSL commands like
`agy usage --json` cannot reach Google OAuth/API endpoints.

This module bridges Windows' live System Proxy directly into a WSL2 distro over a hidden
`wsl.exe` stdin/stdout multiplexed pipe:
- Zero Windows inbound listening ports -> zero Windows Firewall popups or Admin/UAC rules
- Zero "Allow LAN" requirement -> local proxy stays safely bound to 127.0.0.1
- Zero console flashes -> runs on `WinSta0\\AgyHubSilent` with Job-Object cleanup
- Zero effect when System Proxy is OFF -> WSL uses TUN / direct routing untouched
- Dynamic proxy target -> automatically tracks port changes & proxy toggles live
"""

from __future__ import annotations

import atexit
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from win_hidden_exec import HiddenProcess, spawn_on_hidden_desktop

if sys.platform == "win32":
    os.environ.setdefault("WSL_UTF8", "1")

FRAME_OPEN = 1
FRAME_DATA = 2
FRAME_CLOSE = 3
_HDR_STRUCT = struct.Struct("!BII")

DEFAULT_IDLE_TIMEOUT_SEC = 15.0

# Runs inside Linux WSL2 via `python3 -u -c <_WSL_MUX_SCRIPT>`.
# Listens on loopback 127.0.0.1:0 inside WSL and multiplexes TCP streams over binary stdin/stdout.
_WSL_MUX_SCRIPT = r"""
import os, select, selectors, socket, struct, sys

in_fd = sys.stdin.buffer.fileno()
out_fd = sys.stdout.buffer.fileno()
os.set_blocking(in_fd, False)

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(64)
srv.setblocking(False)
port = srv.getsockname()[1]

sys.stderr.write(f"BRIDGE_PORT={port}\n")
sys.stderr.flush()

sel = selectors.DefaultSelector()
sel.register(srv, selectors.EVENT_READ, ("accept", 0))
sel.register(in_fd, selectors.EVENT_READ, ("stdin", 0))

conns = {}
send_bufs = {}
masks = {}
pending_close = set()
next_id = 1
in_buf = bytearray()
HDR = struct.Struct("!BII")


def write_all_out(data: bytes) -> None:
    view = memoryview(data)
    while view:
        try:
            n = os.write(out_fd, view)
            if n <= 0:
                raise OSError("stdout closed")
            view = view[n:]
        except BlockingIOError:
            select.select([], [out_fd], [], 1.0)


def send_frame(ftype: int, cid: int, payload: bytes = b"") -> None:
    write_all_out(HDR.pack(ftype, cid, len(payload)) + payload)


def update_mask(cid: int) -> None:
    sock = conns.get(cid)
    if sock is None:
        return
    want = selectors.EVENT_READ | (selectors.EVENT_WRITE if send_bufs.get(cid) else 0)
    if masks.get(cid) != want:
        try:
            sel.modify(sock, want, ("sock", cid))
            masks[cid] = want
        except Exception:
            pass


def close_conn(cid: int, notify: bool = True) -> None:
    sock = conns.pop(cid, None)
    send_bufs.pop(cid, None)
    masks.pop(cid, None)
    pending_close.discard(cid)
    if sock is not None:
        try:
            sel.unregister(sock)
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        if notify:
            try:
                send_frame(3, cid)
            except Exception:
                pass


def flush_sock(cid: int) -> None:
    sock = conns.get(cid)
    buf = send_bufs.get(cid)
    if sock is None:
        return
    while buf:
        try:
            n = sock.send(buf)
        except BlockingIOError:
            break
        except OSError:
            close_conn(cid, notify=True)
            return
        if n <= 0:
            close_conn(cid, notify=True)
            return
        del buf[:n]
    if not buf and cid in pending_close:
        close_conn(cid, notify=False)
    else:
        update_mask(cid)


running = True
try:
    while running:
        events = sel.select(timeout=5.0)
        for key, mask in events:
            kind, cid = key.data
            if kind == "accept":
                while True:
                    try:
                        c, _ = srv.accept()
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    c.setblocking(False)
                    try:
                        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                    new_id = next_id
                    next_id += 1
                    conns[new_id] = c
                    send_bufs[new_id] = bytearray()
                    masks[new_id] = selectors.EVENT_READ
                    sel.register(c, selectors.EVENT_READ, ("sock", new_id))
                    send_frame(1, new_id)
            elif kind == "sock":
                if mask & selectors.EVENT_WRITE:
                    flush_sock(cid)
                if (mask & selectors.EVENT_READ) and cid in conns:
                    sock = conns.get(cid)
                    if sock is None:
                        continue
                    try:
                        data = sock.recv(65536)
                    except BlockingIOError:
                        continue
                    except OSError:
                        data = b""
                    if not data:
                        close_conn(cid, notify=True)
                    else:
                        send_frame(2, cid, data)
            elif kind == "stdin":
                try:
                    chunk = os.read(in_fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    running = False
                    break
                in_buf.extend(chunk)
                while len(in_buf) >= 9:
                    ftype, fcid, flen = HDR.unpack_from(in_buf, 0)
                    if len(in_buf) < 9 + flen:
                        break
                    payload = bytes(in_buf[9 : 9 + flen])
                    del in_buf[: 9 + flen]
                    if ftype == 2:
                        if fcid in conns and payload:
                            send_bufs[fcid].extend(payload)
                            flush_sock(fcid)
                    elif ftype == 3:
                        if fcid in conns:
                            if send_bufs.get(fcid):
                                pending_close.add(fcid)
                                update_mask(fcid)
                            else:
                                close_conn(fcid, notify=False)
finally:
    for cid in list(conns.keys()):
        close_conn(cid, notify=False)
    try:
        srv.close()
    except Exception:
        pass
""".strip()


def _parse_host_port(raw: str, default_scheme: str = "http") -> tuple[str, str, int] | None:
    s = (raw or "").strip()
    if not s:
        return None
    if "://" not in s:
        s = f"{default_scheme}://{s}"
    try:
        parsed = urlparse(s)
    except ValueError:
        return None
    scheme = (parsed.scheme or default_scheme).lower()
    if scheme in ("socks", "socks5", "socks5h"):
        norm_scheme = "socks5h"
    elif scheme in ("socks4", "socks4a"):
        norm_scheme = "socks4a"
    elif scheme in ("http", "https"):
        # Standard local proxy servers speak HTTP CONNECT
        norm_scheme = "http"
    else:
        return None
    host = (parsed.hostname or "").strip()
    try:
        port = parsed.port
    except ValueError:
        return None
    if not host or not port or port <= 0 or port > 65535:
        return None
    return (norm_scheme, host, int(port))


def parse_windows_proxy_server(raw_server: str) -> tuple[str, str, int] | None:
    """Parse Windows WinINet ProxyServer string or env proxy URL into (scheme, host, port).

    Handles:
    - "127.0.0.1:7897"
    - "http://127.0.0.1:7897"
    - "http=127.0.0.1:7897;https=127.0.0.1:7897;socks=127.0.0.1:7898"
    - "socks=127.0.0.1:10808"
    """
    text = (raw_server or "").strip()
    if not text:
        return None

    # Multi-protocol semicolon-separated WinINet format: "http=host:port;https=host:port"
    if "=" in text and "://" not in text.split(";", 1)[0]:
        entries: dict[str, str] = {}
        for part in text.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            entries[k.strip().lower()] = v.strip()
        for key, def_scheme in (("https", "http"), ("http", "http"), ("socks", "socks5h")):
            if key in entries:
                parsed = _parse_host_port(entries[key], default_scheme=def_scheme)
                if parsed:
                    return parsed
        return None

    return _parse_host_port(text, default_scheme="http")


def _read_wininet_proxy_raw() -> str:
    """Read active Windows System Proxy from HKCU WinINet registry (returns '' if disabled)."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            try:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            except OSError:
                enabled = 0
            if not enabled:
                return ""
            try:
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                return ""
            return str(server or "").strip()
    except OSError:
        return ""


def _is_tcp_reachable(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def detect_windows_system_proxy(check_reachable: bool = True) -> tuple[str, str, int] | None:
    """Detect currently active & reachable Windows proxy as (scheme, host, port), or None."""
    candidates: list[tuple[str, str, int]] = []

    raw_reg = _read_wininet_proxy_raw()
    if raw_reg:
        parsed = parse_windows_proxy_server(raw_reg)
        if parsed:
            candidates.append(parsed)

    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        raw_env = (os.environ.get(env_key) or "").strip()
        if raw_env:
            parsed = parse_windows_proxy_server(raw_env)
            if parsed and parsed not in candidates:
                candidates.append(parsed)

    for scheme, host, port in candidates:
        if not check_reachable or _is_tcp_reachable(host, port):
            return (scheme, host, port)
    return None


def _resolve_wsl_exe(exe: str = "wsl.exe") -> str:
    """Prefer modern Store/MSI WSL binary directly over the System32 forwarding stub.

    Invoking C:\\Windows\\System32\\wsl.exe spawns a child C:\\Program Files\\WSL\\wsl.exe,
    which can briefly flash a console window on WSL VM cold-start from GUI apps.
    """
    if sys.platform == "win32" and exe.lower() in ("wsl", "wsl.exe"):
        for base in (os.environ.get("ProgramFiles"), r"C:\Program Files"):
            if not base:
                continue
            cand = Path(base) / "WSL" / "wsl.exe"
            if cand.is_file():
                return str(cand)
    return exe


class _PopenStreamAdapter:
    """Uniform streaming adapter wrapping standard subprocess.Popen (fallback/testing)."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc
        self._in_lock = threading.Lock()

    def is_alive(self) -> bool:
        return self._proc.poll() is None

    def write_stdin(self, data: bytes) -> bool:
        if not data:
            return True
        with self._in_lock:
            if not self._proc.stdin:
                return False
            try:
                self._proc.stdin.write(data)
                self._proc.stdin.flush()
                return True
            except OSError:
                return False

    def close_stdin(self) -> None:
        with self._in_lock:
            if self._proc.stdin:
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass

    def read_stdout(self, size: int = 65536) -> bytes:
        if not self._proc.stdout:
            return b""
        try:
            return self._proc.stdout.read(size)
        except OSError:
            return b""

    def close_stdout(self) -> None:
        if self._proc.stdout:
            try:
                self._proc.stdout.close()
            except OSError:
                pass

    def read_stderr(self, size: int = 4096) -> bytes:
        if not self._proc.stderr:
            return b""
        try:
            return self._proc.stderr.read(size)
        except OSError:
            return b""

    def close_stderr(self) -> None:
        if self._proc.stderr:
            try:
                self._proc.stderr.close()
            except OSError:
                pass

    def terminate(self, grace_ms: int = 400) -> None:
        self.close_stdin()
        try:
            self._proc.wait(timeout=max(0.1, grace_ms / 1000.0))
        except Exception:
            try:
                self._proc.terminate()
            except Exception:
                pass
            try:
                self._proc.wait(timeout=1.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass


def _spawn_bridge_process(cmd: list[str]) -> HiddenProcess | _PopenStreamAdapter:
    if sys.platform == "win32":
        hp = spawn_on_hidden_desktop(cmd)
        if hp is not None:
            return hp
        kwargs: dict[str, Any] = {
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        }
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = si
    else:
        kwargs = {}
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        **kwargs,
    )
    return _PopenStreamAdapter(proc)


class _WslDistroBridge:
    """Single multiplexed stdio->TCP proxy tunnel into one WSL2 distro."""

    def __init__(
        self,
        cmd: list[str],
        target_host: str,
        target_port: int,
        startup_timeout: float = 10.0,
    ) -> None:
        self._target_lock = threading.Lock()
        self._target_host = target_host
        self._target_port = int(target_port)

        self._proc = _spawn_bridge_process(cmd)
        self._closed = False
        self._conns_lock = threading.Lock()
        self._conns: dict[int, socket.socket] = {}
        self._out_buf = bytearray()
        self.last_used = time.monotonic()

        self._port_event = threading.Event()
        self.wsl_port: int | None = None
        self._stderr_lines: list[str] = []

        self._t_err = threading.Thread(target=self._stderr_loop, daemon=True)
        self._t_err.start()

        self._t_dispatch: threading.Thread | None = None
        if not self._port_event.wait(timeout=startup_timeout) or not self.wsl_port:
            self.close()
            hint = " | ".join(self._stderr_lines[-3:]) if self._stderr_lines else "no stderr"
            raise RuntimeError(f"WSL proxy bridge failed to bind loopback port ({hint})")

        self._t_dispatch = threading.Thread(target=self._dispatch_loop, daemon=True)
        self._t_dispatch.start()

    def update_target(self, host: str, port: int) -> None:
        with self._target_lock:
            self._target_host = host
            self._target_port = int(port)
        self.last_used = time.monotonic()

    def _get_target(self) -> tuple[str, int]:
        with self._target_lock:
            return self._target_host, self._target_port

    def active_connection_count(self) -> int:
        with self._conns_lock:
            return len(self._conns)

    def is_alive(self) -> bool:
        return (not self._closed) and bool(self.wsl_port) and self._proc.is_alive()

    def _stderr_loop(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self._proc.read_stderr(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    if len(self._stderr_lines) < 12:
                        self._stderr_lines.append(line[:160])
                    m = re.search(r"BRIDGE_PORT=(\d+)", line)
                    if m and not self._port_event.is_set():
                        self.wsl_port = int(m.group(1))
                        self._port_event.set()
        finally:
            self._port_event.set()
            self._proc.close_stderr()

    def _read_exact(self, n: int) -> bytes | None:
        while len(self._out_buf) < n:
            chunk = self._proc.read_stdout(max(65536, n - len(self._out_buf)))
            if not chunk:
                return None
            self._out_buf.extend(chunk)
        res = bytes(self._out_buf[:n])
        del self._out_buf[:n]
        return res

    def _send_frame(self, ftype: int, cid: int, payload: bytes = b"") -> None:
        if self._closed:
            return
        frame = _HDR_STRUCT.pack(ftype, cid, len(payload)) + payload
        if not self._proc.write_stdin(frame):
            self._closed = True

    def _close_upstream(self, cid: int, notify_wsl: bool = True) -> None:
        with self._conns_lock:
            sock = self._conns.pop(cid, None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if notify_wsl and not self._closed:
            self._send_frame(FRAME_CLOSE, cid)

    def _pump_upstream(self, cid: int, sock: socket.socket) -> None:
        try:
            while not self._closed:
                data = sock.recv(65536)
                if not data:
                    break
                self.last_used = time.monotonic()
                self._send_frame(FRAME_DATA, cid, data)
        except OSError:
            pass
        finally:
            self._close_upstream(cid, notify_wsl=True)

    def _close_all_conns(self, shutdown: bool = False) -> None:
        with self._conns_lock:
            socks = list(self._conns.values())
            self._conns.clear()
        for s in socks:
            if shutdown:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            try:
                s.close()
            except OSError:
                pass

    def _dispatch_loop(self) -> None:
        try:
            while not self._closed:
                hdr = self._read_exact(_HDR_STRUCT.size)
                if hdr is None:
                    break
                ftype, cid, flen = _HDR_STRUCT.unpack(hdr)
                payload = self._read_exact(flen) if flen > 0 else b""
                if payload is None:
                    break
                self.last_used = time.monotonic()

                if ftype == FRAME_OPEN:
                    host, port = self._get_target()
                    try:
                        s = socket.create_connection((host, port), timeout=10.0)
                        try:
                            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except OSError:
                            pass
                        with self._conns_lock:
                            self._conns[cid] = s
                        threading.Thread(
                            target=self._pump_upstream, args=(cid, s), daemon=True
                        ).start()
                    except OSError:
                        self._send_frame(FRAME_CLOSE, cid)
                elif ftype == FRAME_DATA:
                    with self._conns_lock:
                        s = self._conns.get(cid)
                    if s is not None:
                        try:
                            s.sendall(payload)
                        except OSError:
                            self._close_upstream(cid, notify_wsl=True)
                elif ftype == FRAME_CLOSE:
                    self._close_upstream(cid, notify_wsl=False)
        finally:
            self._closed = True
            self._close_all_conns(shutdown=False)
            self._proc.close_stdout()

    def close(self) -> None:
        self._closed = True
        self._close_all_conns(shutdown=True)
        self._proc.terminate(grace_ms=400)
        if self._t_dispatch is None:
            self._proc.close_stdout()


class WslProxyBridgeManager:
    """Manages one lazy, idle-reaped proxy bridge per WSL distro."""

    def __init__(self, idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC) -> None:
        self._lock = threading.Lock()
        self._bridges: dict[str, _WslDistroBridge] = {}
        self._idle_timeout_sec = float(idle_timeout_sec)
        self._reaper_started = False

    def _ensure_reaper_locked(self) -> None:
        if self._reaper_started:
            return
        self._reaper_started = True
        t = threading.Thread(target=self._reaper_loop, daemon=True)
        t.start()

    def _reaper_loop(self) -> None:
        while True:
            time.sleep(5.0)
            to_close: list[_WslDistroBridge] = []
            now = time.monotonic()
            with self._lock:
                for key, bridge in list(self._bridges.items()):
                    if not bridge.is_alive():
                        to_close.append(self._bridges.pop(key))
                    elif (
                        bridge.active_connection_count() == 0
                        and (now - bridge.last_used) >= self._idle_timeout_sec
                    ):
                        to_close.append(self._bridges.pop(key))
            for b in to_close:
                try:
                    b.close()
                except Exception:
                    pass

    def get_proxy_url(self, distro: str = "") -> str:
        """Return `http://127.0.0.1:<wsl_port>` if Windows System Proxy is active & reachable, else ''."""
        if sys.platform != "win32":
            return ""
        detected = detect_windows_system_proxy(check_reachable=True)
        if not detected:
            return ""
        scheme, host, port = detected
        key = (distro or "").strip().lower()

        with self._lock:
            self._ensure_reaper_locked()
            existing = self._bridges.get(key)
            if existing is not None and existing.is_alive():
                existing.update_target(host, port)
                return f"{scheme}://127.0.0.1:{existing.wsl_port}"
            if existing is not None:
                self._bridges.pop(key, None)
                try:
                    existing.close()
                except Exception:
                    pass

            cmd = [_resolve_wsl_exe()]
            if distro and distro.strip():
                cmd += ["-d", distro.strip()]
            cmd += ["--", "python3", "-u", "-c", _WSL_MUX_SCRIPT]
            try:
                bridge = _WslDistroBridge(cmd, target_host=host, target_port=port)
            except Exception:
                return ""
            self._bridges[key] = bridge
            return f"{scheme}://127.0.0.1:{bridge.wsl_port}"

    def is_bridge_alive(self, distro: str = "") -> bool:
        key = (distro or "").strip().lower()
        with self._lock:
            b = self._bridges.get(key)
            return bool(b is not None and b.is_alive())

    def invalidate(self, distro: str = "") -> None:
        key = (distro or "").strip().lower()
        with self._lock:
            b = self._bridges.pop(key, None)
        if b is not None:
            try:
                b.close()
            except Exception:
                pass

    def close_idle(self) -> int:
        """Immediately close any bridge that has zero active proxied connections (lets WSL2 sleep)."""
        to_close: list[_WslDistroBridge] = []
        with self._lock:
            for key, bridge in list(self._bridges.items()):
                if not bridge.is_alive() or bridge.active_connection_count() == 0:
                    to_close.append(self._bridges.pop(key))
        for b in to_close:
            try:
                b.close()
            except Exception:
                pass
        return len(to_close)

    def close_all(self) -> None:
        with self._lock:
            bridges = list(self._bridges.values())
            self._bridges.clear()
        for b in bridges:
            try:
                b.close()
            except Exception:
                pass


_MANAGER = WslProxyBridgeManager()
atexit.register(_MANAGER.close_all)


def get_wsl_proxy_url(distro: str = "") -> str:
    return _MANAGER.get_proxy_url(distro=distro)


def is_wsl_proxy_bridge_alive(distro: str = "") -> bool:
    return _MANAGER.is_bridge_alive(distro=distro)


def invalidate_wsl_proxy_bridge(distro: str = "") -> None:
    _MANAGER.invalidate(distro=distro)


def close_idle_wsl_proxy_bridges() -> int:
    return _MANAGER.close_idle()


def close_all_wsl_proxy_bridges() -> None:
    _MANAGER.close_all()
