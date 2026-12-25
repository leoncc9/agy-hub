"""AGY Hub — Ultra-Lightweight Native Windows Desktop App (Split Tray Daemon + On-Demand WebView2 UI).

Architecture:
- Process 1 (Resident Tray Daemon): Pure Python HTTP API + 5h auto check-in scheduler + pystray icon.
  NEVER loads pythonnet / .NET CLR / Edge WebView2 (~18-22 MB RAM, 1 process, 0.0% idle CPU in tray).
- Process 2 (On-Demand UI Window, `--ui-window`): Spawned only when the user opens the dashboard.
  Closing the window exits this child process immediately so Windows reclaims 100% of WebView2 & .NET RAM.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

os.environ["AGY_HUB_DESKTOP"] = "1"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
WINDOW_TITLE = "AGY Hub"


def _get_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def _get_ico_path() -> Path | None:
    p = _get_bundle_dir() / "assets" / "app_icon.ico"
    return p if p.exists() else None


def _post_json_quiet(url: str, payload: dict[str, Any] | None = None, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _try_wake_existing_instance(host: str, port: int) -> bool:
    """If another daemon is already running on host:port, wake its UI window and return True."""
    if sys.platform == "win32":
        try:
            # Grant foreground permission from this newly clicked launcher process to the running daemon/UI.
            ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass
    res = _post_json_quiet(f"http://{host}:{port}/api/window/show", {}, timeout=1.5)
    return bool(res and res.get("ok"))


def _find_hwnd_by_pid(pid: int, title_hint: str = WINDOW_TITLE) -> int:
    """Find top-level native window handle belonging to a specific PID (never matches unrelated browser tabs)."""
    if sys.platform != "win32" or not pid:
        return 0
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd: int, _lparam: int) -> bool:
            proc_id = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if int(proc_id.value) == int(pid):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if title_hint in buf.value:
                    found.append(int(hwnd))
                    return False
            return True

        user32.EnumWindows(_cb, 0)
        return found[0] if found else 0
    except Exception:
        return 0


def _apply_windows_dark_titlebar_and_icon_hwnd(
    hwnd: int, ico_path: Path | None, dark: bool = True
) -> None:
    """Apply Windows 10/11 immersive titlebar theme & custom icon directly to a known HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi

        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (fallback 19 on older Win10)
        val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))

        # DWMWA_CAPTION_COLOR = 35 (COLORREF 0x00BBGGRR: iOS dark #000000 / iOS light #F2F2F7)
        caption_color = ctypes.c_int(0x00000000 if dark else 0x00F7F2F2)
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color))

        if ico_path and ico_path.exists():
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            hicon_big = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            hicon_small = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
    except Exception:
        pass


def _set_window_layered_alpha(hwnd: int, alpha: int, strip_layered: bool = False) -> bool:
    """Adjust top-level HWND opacity via pure Win32 WS_EX_LAYERED (never calls WinForms RecreateHandle).

    Using alpha=1 during initial WebView2 load keeps Chromium out of Windows occlusion throttling so
    requestAnimationFrame + GPU compositing finish completely before flipping to alpha=255 in one vblank.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        LWA_ALPHA = 0x00000002
        ex = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        if strip_layered:
            if ex & WS_EX_LAYERED:
                user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_LAYERED)
            return True
        if not (ex & WS_EX_LAYERED):
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
        return bool(user32.SetLayeredWindowAttributes(hwnd, 0, max(0, min(255, int(alpha))), LWA_ALPHA))
    except Exception:
        return False


def _bring_window_to_front(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        SW_SHOW = 5
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:
        pass


def _close_hwnd_gracefully(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        WM_CLOSE = 0x0010
        ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    except Exception:
        pass


def _trim_idle_memory() -> None:
    """Run Python GC and release cold working-set pages when idling in System Tray."""
    gc.collect()
    if sys.platform == "win32":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
            k32.SetProcessWorkingSetSize(k32.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        except Exception:
            pass


# =============================================================================
# Process 2: On-Demand Native WebView2 UI Window (`--ui-window`)
# =============================================================================


class _WindowJsApi:
    """Minimal JS bridge exposed to web/app.js inside the on-demand WebView2 child."""

    def __init__(self, app: UIWindowApp) -> None:
        self._app = app

    def on_ready(self) -> bool:
        self._app.reveal_window()
        return True

    def on_theme(self, theme: str = "dark") -> bool:
        self._app.apply_theme(theme)
        return True


class UIWindowApp:
    """Ephemeral native Edge WebView2 window process; exits completely on close to free 100% of RAM."""

    def __init__(self, url: str, parent_pid: int = 0, theme: str = "dark") -> None:
        self.url = url.rstrip("/")
        self.parent_pid = int(parent_pid or 0)
        self._is_dark_theme = str(theme).lower() != "light"
        self.window: Any = None
        self._hwnd: int = 0
        self._masked: bool = False
        self._revealed: bool = False
        self._closing: bool = False
        self._lock = threading.Lock()

    def _start_parent_watchdog(self) -> None:
        """Kernel-level WaitForSingleObject on parent daemon PID (0.0% CPU); prevents orphaned UI windows."""
        if sys.platform != "win32" or self.parent_pid <= 0:
            return

        def _watch() -> None:
            try:
                from ctypes import wintypes

                SYNCHRONIZE = 0x00100000
                INFINITE = 0xFFFFFFFF
                k32 = ctypes.windll.kernel32
                k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                k32.OpenProcess.restype = wintypes.HANDLE
                k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                k32.WaitForSingleObject.restype = wintypes.DWORD
                k32.CloseHandle.argtypes = [wintypes.HANDLE]

                h_parent = k32.OpenProcess(SYNCHRONIZE, False, self.parent_pid)
                if not h_parent:
                    return
                try:
                    k32.WaitForSingleObject(h_parent, INFINITE)
                finally:
                    k32.CloseHandle(h_parent)

                if self._closing:
                    return
                self._closing = True
                try:
                    if self.window is not None:
                        self.window.destroy()
                except Exception:
                    pass
                time.sleep(0.4)
                os._exit(0)
            except Exception:
                pass

        threading.Thread(target=_watch, name="agy-parent-watch", daemon=True).start()

    def apply_theme(self, theme: str) -> None:
        self._is_dark_theme = str(theme).lower() != "light"
        hwnd = self._hwnd or _find_hwnd_by_pid(os.getpid(), WINDOW_TITLE)
        if hwnd:
            self._hwnd = hwnd
            _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)

    def _mask_window(self, hwnd: int, alpha: int = 1) -> None:
        if not hwnd or sys.platform != "win32":
            return
        with self._lock:
            self._hwnd = hwnd
            if _set_window_layered_alpha(hwnd, alpha, strip_layered=False):
                self._masked = True

    def reveal_window(self) -> None:
        with self._lock:
            if self._revealed or self._closing:
                return
            self._revealed = True
            hwnd = self._hwnd or _find_hwnd_by_pid(os.getpid(), WINDOW_TITLE)
            self._hwnd = hwnd
            was_masked = self._masked
            self._masked = False

        if not hwnd:
            return
        _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)
        if was_masked:
            # Flip to alpha=255 first so DWM presents the already-composited WebView2 frame in one vblank,
            # then strip WS_EX_LAYERED 80ms later to restore a normal unlayered native window.
            _set_window_layered_alpha(hwnd, 255, strip_layered=False)
            t = threading.Timer(0.08, lambda h=hwnd: _set_window_layered_alpha(h, 255, strip_layered=True))
            t.daemon = True
            t.start()
        _bring_window_to_front(hwnd)

    def _on_closing(self) -> bool:
        self._closing = True
        # Notify resident daemon synchronously (<2ms on localhost) so one-time tray toast shows before exit.
        _post_json_quiet(f"{self.url}/api/window/hidden", {}, timeout=0.35)
        return True

    def run(self) -> None:
        # Lazy import so the resident tray daemon NEVER pulls in pythonnet / .NET CLR / WebView2!
        import webview

        self._start_parent_watchdog()

        storage_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AntigravityProHub" / "webview2"
        storage_dir.mkdir(parents=True, exist_ok=True)

        bg_color = "#000000" if self._is_dark_theme else "#F2F2F7"
        self.window = webview.create_window(
            title=WINDOW_TITLE,
            url=self.url,
            width=1320,
            height=880,
            min_size=(940, 640),
            background_color=bg_color,
            hidden=False,
            text_select=True,
            js_api=_WindowJsApi(self),
        )
        self.window.events.closing += self._on_closing

        def _on_before_show() -> None:
            try:
                native = getattr(self.window, "native", None)
                if native is not None:
                    hwnd = int(native.Handle.ToInt64())
                    _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)
                    self._mask_window(hwnd, alpha=1)
                    t = threading.Timer(1.8, self.reveal_window)
                    t.daemon = True
                    t.start()
            except Exception:
                pass

        def _on_loaded() -> None:
            t = threading.Timer(0.75, self.reveal_window)
            t.daemon = True
            t.start()

        self.window.events.before_show += _on_before_show
        self.window.events.loaded += _on_loaded

        def _on_started() -> None:
            hwnd = self._hwnd or _find_hwnd_by_pid(os.getpid(), WINDOW_TITLE)
            if hwnd:
                self._hwnd = hwnd
                _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)

        webview.start(
            func=_on_started,
            gui="edgechromium",
            private_mode=False,
            storage_path=str(storage_dir),
        )


# =============================================================================
# Process 1: Ultra-Lightweight Resident Tray Daemon (Zero WebView2 / Zero .NET)
# =============================================================================


def _load_app_icon_image():
    from PIL import Image

    bundle = _get_bundle_dir()
    for rel in ("assets/app_icon.png", "assets/app_icon.ico"):
        p = bundle / rel
        if p.exists():
            return Image.open(p).convert("RGBA")
    from assets.make_icon import build_icon_image

    return build_icon_image(128)


class DesktopHubApp:
    def __init__(self, host: str, port: int, db_path: Path, start_minimized: bool = False) -> None:
        self.host = host
        self.port = port
        self.db_path = db_path
        self.start_minimized = start_minimized

        self.tray: Any = None
        self.server: ThreadingHTTPServer | None = None
        self.ctx: Any = None

        self._quitting = False
        self._minimized_notice_shown = False
        self._stop_tooltip_event = threading.Event()
        self._is_dark_theme: bool = True

        self._ui_lock = threading.Lock()
        self._ui_proc: subprocess.Popen[bytes] | None = None
        self._ui_spawned_at: float = 0.0
        self._ui_closing: bool = False
        self._ui_exited_event = threading.Event()
        self._ui_exited_event.set()

    def _on_theme_change(self, theme: str) -> None:
        normalized = "light" if str(theme).lower() == "light" else "dark"
        self._is_dark_theme = normalized != "light"
        if self.ctx:
            try:
                self.ctx.db.set_settings({"ui_theme": normalized})
            except Exception:
                pass
        with self._ui_lock:
            proc = self._ui_proc
        if proc is not None and proc.poll() is None:
            hwnd = _find_hwnd_by_pid(proc.pid, WINDOW_TITLE)
            if hwnd:
                _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)

    def _on_window_hidden(self) -> None:
        if self._quitting:
            return
        with self._ui_lock:
            self._ui_closing = True
        if not self._minimized_notice_shown:
            self._minimized_notice_shown = True
            self._notify(
                WINDOW_TITLE,
                "已最小化到系统托盘，界面进程已释放，5h 自动签到仍在后台低功耗运行。",
            )

    def _notify(self, title: str, message: str) -> None:
        if self.tray:
            try:
                self.tray.notify(message, title)
            except Exception:
                pass

    def _on_checkin_event(self, payload: dict[str, Any]) -> None:
        if payload.get("trigger_type") == "manual":
            return
        name = payload.get("account_name") or payload.get("account_id") or "Pro"
        if payload.get("ok"):
            self._notify(
                "AGY Hub · 5h 自动签到完成",
                f"{name} 已激活新一轮 5h 重置周期（耗时 {payload.get('duration_sec', 0):.1f}s）",
            )
        else:
            self._notify(
                "AGY Hub · 自动签到异常",
                f"{name}: {str(payload.get('error') or '未知错误')[:120]}",
            )

    def _on_alert_event(self, payload: dict[str, Any]) -> None:
        self._notify(
            str(payload.get("title") or WINDOW_TITLE),
            str(payload.get("message") or ""),
        )

    def _build_ui_command(self) -> list[str]:
        theme = "dark" if self._is_dark_theme else "light"
        url = f"http://{self.host}:{self.port}"
        common = [
            "--ui-window",
            "--url",
            url,
            "--parent-pid",
            str(os.getpid()),
            "--theme",
            theme,
        ]
        if getattr(sys, "frozen", False):
            return [sys.executable, *common]
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pythonw if pythonw.exists() else Path(sys.executable))
        return [exe, str(Path(__file__).resolve()), *common]

    def _reap_ui_proc(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            proc.wait()
        except Exception:
            pass
        with self._ui_lock:
            if self._ui_proc is proc:
                self._ui_proc = None
                self._ui_closing = False
                self._ui_exited_event.set()
        _trim_idle_memory()

    def show_window(self) -> None:
        if self._quitting:
            return

        # If a previous UI child is actively shutting down, wait briefly so WebView2 releases storage locks cleanly.
        wait_needed = False
        with self._ui_lock:
            if self._ui_proc is not None and self._ui_proc.poll() is None and self._ui_closing:
                wait_needed = True
        if wait_needed:
            self._ui_exited_event.wait(timeout=2.0)

        with self._ui_lock:
            if self._quitting:
                return
            if self._ui_proc is not None and self._ui_proc.poll() is None:
                hwnd = _find_hwnd_by_pid(self._ui_proc.pid, WINDOW_TITLE)
                if hwnd:
                    _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path(), dark=self._is_dark_theme)
                    _bring_window_to_front(hwnd)
                    return
                if (time.monotonic() - self._ui_spawned_at) < 3.0:
                    return

            cmd = self._build_ui_command()
            creationflags = 0
            if sys.platform == "win32" and not getattr(sys, "frozen", False):
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

            self._ui_closing = False
            self._ui_exited_event.clear()
            proc = subprocess.Popen(cmd, creationflags=creationflags)
            self._ui_proc = proc
            self._ui_spawned_at = time.monotonic()
            threading.Thread(
                target=self._reap_ui_proc,
                args=(proc,),
                name="agy-ui-reaper",
                daemon=True,
            ).start()

    def _close_ui_window(self) -> None:
        with self._ui_lock:
            proc = self._ui_proc
            self._ui_closing = True
        if proc is None or proc.poll() is not None:
            return
        hwnd = _find_hwnd_by_pid(proc.pid, WINDOW_TITLE)
        if hwnd:
            _close_hwnd_gracefully(hwnd)
            try:
                proc.wait(timeout=1.5)
                return
            except Exception:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _tray_sync_all(self, *_args: Any) -> None:
        def _run() -> None:
            if not self.ctx:
                return
            results = self.ctx.scheduler.sync_all_enabled()
            ok = sum(1 for r in results if r.get("ok"))
            self._notify("额度同步完成", f"{ok}/{len(results)} 个已启用节点同步成功")
            self._refresh_tray_tooltip()

        threading.Thread(target=_run, daemon=True).start()

    def _tray_checkin_dormant(self, *_args: Any) -> None:
        def _run() -> None:
            if not self.ctx:
                return
            results = self.ctx.scheduler.checkin_all_eligible(force=False, pool_group="gemini")
            done = sum(1 for r in results if r.get("ok") and not r.get("skipped"))
            skipped = sum(1 for r in results if r.get("skipped"))
            self._notify("一键补签完成", f"触发 {done} 个未激活号，跳过 {skipped} 个运行中账号")
            self._refresh_tray_tooltip()

        threading.Thread(target=_run, daemon=True).start()

    def _tray_toggle_global_checkin(self, *_args: Any) -> None:
        if not self.ctx:
            return
        cur = bool(self.ctx.db.get_setting("global_checkin_enabled", True))
        self.ctx.db.set_settings({"global_checkin_enabled": not cur})
        self._notify(
            "5h 自动签到设置",
            f"5h 自动签到已{'开启' if not cur else '暂停'}",
        )
        if self.tray:
            self.tray.update_menu()

    def _tray_toggle_autostart(self, *_args: Any) -> None:
        from autostart import is_autostart_enabled, set_autostart_enabled

        cur = is_autostart_enabled()
        new_state = set_autostart_enabled(not cur)
        self._notify(
            "开机自启设置",
            f"开机托盘静默自启已{'开启' if new_state else '关闭'}",
        )
        if self.tray:
            self.tray.update_menu()

    def _tray_open_browser(self, *_args: Any) -> None:
        webbrowser.open(f"http://{self.host}:{self.port}")

    def _tray_quit(self, *_args: Any) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._stop_tooltip_event.set()
        self._close_ui_window()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass

    def _refresh_tray_tooltip(self) -> None:
        if not self.tray or not self.ctx:
            return
        try:
            snaps = self.ctx.db.get_latest_snapshots_map()
            lstate = self.ctx.db.get_local_host_state()
            active_id = lstate.get("active_account_id") or ""
            parts: list[str] = []
            for acc in self.ctx.db.list_accounts():
                if not acc["enabled"]:
                    continue
                s = snaps.get(acc["id"])
                if s and s.get("gemini_5h_rem") is not None:
                    h5 = int(round(float(s["gemini_5h_rem"]) * 100))
                    wk = int(round(float(s.get("gemini_weekly_rem") or 0) * 100))
                    mark = "★" if acc["id"] == active_id else ""
                    parts.append(f"{mark}{acc['name']}: 5h {h5}% / 周 {wk}%")
            tip = WINDOW_TITLE if not parts else f"{WINDOW_TITLE}\n" + "\n".join(parts[:4])
            self.tray.title = tip[:127]
        except Exception:
            pass

    def _tooltip_loop(self) -> None:
        while not self._stop_tooltip_event.wait(30.0):
            self._refresh_tray_tooltip()

    def _start_embedded_server(self) -> int:
        from server import HubContext, make_handler

        self.ctx = HubContext(
            db_path=self.db_path,
            start_scheduler=True,
            desktop_mode=True,
            on_show_window=self.show_window,
            on_window_hidden=self._on_window_hidden,
            on_theme_change=self._on_theme_change,
            on_checkin_event=self._on_checkin_event,
            on_alert_event=self._on_alert_event,
        )
        saved_theme = str(self.ctx.db.get_setting("ui_theme", "dark") or "dark").lower()
        self._is_dark_theme = saved_theme != "light"

        try:
            self.server = ThreadingHTTPServer((self.host, self.port), make_handler(self.ctx))
        except OSError:
            # Fallback to ephemeral port if 8787 is held by an unrelated service
            self.server = ThreadingHTTPServer((self.host, 0), make_handler(self.ctx))
            self.port = int(self.server.server_address[1])

        threading.Thread(target=self.server.serve_forever, name="agy-http", daemon=True).start()
        return self.port

    def _on_tray_setup(self, icon: Any) -> None:
        icon.visible = True
        self._refresh_tray_tooltip()
        threading.Thread(target=self._tooltip_loop, name="agy-tray-tip", daemon=True).start()
        if self.start_minimized:
            self._notify(WINDOW_TITLE, "已在后台托盘静默运行，5h 自动签到守护已就绪。")
            t = threading.Timer(15.0, _trim_idle_memory)
            t.daemon = True
            t.start()
        else:
            self.show_window()

    def run(self) -> None:
        import pystray
        from autostart import is_autostart_enabled
        from wsl_proxy_bridge import close_all_wsl_proxy_bridges

        # 1. Single-instance check: wake running daemon's UI instead of duplicating
        if _try_wake_existing_instance(self.host, self.port):
            return

        # 2. Start embedded HTTP API + 5h smart check-in scheduler
        self._start_embedded_server()

        # 3. Run Windows System Tray icon on main thread (native Win32 GetMessage loop: 0.0% idle CPU)
        icon_img = _load_app_icon_image()
        menu = pystray.Menu(
            pystray.MenuItem("打开主界面", lambda *_: self.show_window(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("立即同步全部额度", self._tray_sync_all),
            pystray.MenuItem("一键补签未激活号", self._tray_checkin_dormant),
            pystray.MenuItem(
                "5h 自动签到",
                self._tray_toggle_global_checkin,
                checked=lambda _: bool(
                    self.ctx and self.ctx.db.get_setting("global_checkin_enabled", True)
                ),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开机静默启动到托盘",
                self._tray_toggle_autostart,
                checked=lambda _: is_autostart_enabled(),
            ),
            pystray.MenuItem("在浏览器中打开", self._tray_open_browser),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("彻底退出", self._tray_quit),
        )
        self.tray = pystray.Icon("AntigravityProHub", icon_img, WINDOW_TITLE, menu)

        try:
            self.tray.run(setup=self._on_tray_setup)
        finally:
            self._quitting = True
            self._stop_tooltip_event.set()
            self._close_ui_window()
            if self.ctx:
                self.ctx.scheduler.stop()
            close_all_wsl_proxy_bridges()
            if self.server:
                try:
                    self.server.shutdown()
                    self.server.server_close()
                except Exception:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(description="AGY Hub Desktop Application")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default="")
    parser.add_argument("--minimized", action="store_true", help="Start silently minimized to System Tray")
    parser.add_argument("--ui-window", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--url", default="", help=argparse.SUPPRESS)
    parser.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--theme", default="dark", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.ui_window:
        url = args.url or f"http://{args.host}:{args.port}"
        UIWindowApp(url=url, parent_pid=args.parent_pid, theme=args.theme).run()
        return

    from server import get_app_data_db_path

    db_path = Path(args.db) if args.db else get_app_data_db_path()
    app = DesktopHubApp(
        host=args.host,
        port=args.port,
        db_path=db_path,
        start_minimized=args.minimized,
    )
    app.run()


if __name__ == "__main__":
    main()
