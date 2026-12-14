"""Antigravity Pro Hub — Native Windows Desktop Application (WebView2 + System Tray).

Features:
- Single-instance lock: double-clicking the app wakes and focuses the running window even from tray
- Native Edge WebView2 dark window with Windows 10/11 dark titlebar
- Close button minimizes silently to System Tray so 5h auto check-in runs 24/7
- Rich tray menu: Open, Sync All, Check-in Dormant, Auto-Checkin toggle, Windows Startup toggle, Quit
- Desktop toast notifications when automatic 5h check-in completes
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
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

import pystray
import webview
from PIL import Image

from autostart import is_autostart_enabled, set_autostart_enabled
from server import HubContext, get_app_data_db_path, get_bundle_dir, make_handler

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
WINDOW_TITLE = "Antigravity Pro Hub"


def _load_app_icon_image() -> Image.Image:
    bundle = get_bundle_dir()
    for rel in ("assets/app_icon.png", "assets/app_icon.ico"):
        p = bundle / rel
        if p.exists():
            return Image.open(p).convert("RGBA")
    from assets.make_icon import build_icon_image

    return build_icon_image(128)


def _get_ico_path() -> Path | None:
    p = get_bundle_dir() / "assets" / "app_icon.ico"
    return p if p.exists() else None


def _try_wake_existing_instance(host: str, port: int) -> bool:
    """If another instance is already running on host:port, wake its window and return True."""
    try:
        req = urllib.request.Request(
            f"http://{host}:{port}/api/window/show",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return bool(data.get("ok"))
    except Exception:
        return False


def _apply_windows_dark_titlebar_and_icon_hwnd(hwnd: int, ico_path: Path | None) -> None:
    """Apply Windows 10/11 immersive dark titlebar & custom icon directly to a known HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi

        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (fallback 19 on older Win10)
        val = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))

        # DWMWA_CAPTION_COLOR = 35 (COLORREF is 0x00BBGGRR -> #0c121c = 0x001c120c)
        caption_color = ctypes.c_int(0x001C120C)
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


def _apply_windows_dark_titlebar_and_icon(title: str, ico_path: Path | None) -> None:
    """Apply Windows 10/11 immersive dark titlebar & custom icon to the native HWND."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = 0
        for _ in range(40):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.1)
        _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, ico_path)
    except Exception:
        pass


def _bring_window_to_front(title: str) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            SW_RESTORE = 9
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


class DesktopHubApp:
    def __init__(self, host: str, port: int, db_path: Path, start_minimized: bool = False) -> None:
        self.host = host
        self.port = port
        self.db_path = db_path
        self.start_minimized = start_minimized

        self.window: webview.Window | None = None
        self.tray: pystray.Icon | None = None
        self.server: ThreadingHTTPServer | None = None
        self.ctx: HubContext | None = None

        self._quitting = False
        self._minimized_notice_shown = False
        self._initial_reveal_done = False
        self._stop_tooltip_event = threading.Event()

    def _notify(self, title: str, message: str) -> None:
        if self.tray:
            try:
                self.tray.notify(message, title)
            except Exception:
                pass

    def _on_checkin_event(self, payload: dict[str, Any]) -> None:
        # Notify desktop tray on automatic 5h check-ins
        if payload.get("trigger_type") == "manual":
            return
        name = payload.get("account_name") or payload.get("account_id") or "Pro"
        if payload.get("ok"):
            self._notify(
                "Antigravity 5h 自动签到完成",
                f"{name} 已激活新一轮 5h 重置周期（耗时 {payload.get('duration_sec', 0):.1f}s）",
            )
        else:
            self._notify(
                "Antigravity 自动签到异常",
                f"{name}: {str(payload.get('error') or '未知错误')[:120]}",
            )

    def _on_alert_event(self, payload: dict[str, Any]) -> None:
        self._notify(
            str(payload.get("title") or WINDOW_TITLE),
            str(payload.get("message") or ""),
        )

    def _set_taskbar_visible(self, visible: bool) -> None:
        if not self.window:
            return
        try:
            native = getattr(self.window, "native", None)
            if native is None:
                return
            from System import Action  # type: ignore[import-not-found]

            def _apply() -> None:
                native.ShowInTaskbar = bool(visible)

            if getattr(native, "InvokeRequired", False):
                native.Invoke(Action(_apply))
            else:
                _apply()
        except Exception:
            pass

    def show_window(self) -> None:
        if not self.window:
            return
        self._initial_reveal_done = True
        self._set_taskbar_visible(True)
        try:
            self.window.show()
            self.window.restore()
        except Exception:
            pass
        _bring_window_to_front(WINDOW_TITLE)

    def hide_to_tray(self) -> None:
        if self.window:
            try:
                self.window.hide()
            except Exception:
                pass
        if not self._minimized_notice_shown:
            self._minimized_notice_shown = True
            self._notify(
                WINDOW_TITLE,
                "已最小化到系统托盘，5h 自动签到仍在后台持续运行。",
            )

    def _on_window_closing(self) -> bool:
        if self._quitting:
            return True
        self.hide_to_tray()
        return False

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
            lstate = self.ctx.db.get_local_host_state()
            active_local_id = "" if lstate.get("switch_suspected") else (lstate.get("active_account_id") or "")
            enabled = [
                a
                for a in self.ctx.db.list_accounts()
                if a["enabled"]
                and a["checkin_enabled"]
                and (a["transport"] in ("wsl", "ssh", "docker", "instabox", "http_pull") or a["id"] == active_local_id)
            ]
            done = 0
            skipped = 0
            for acc in enabled:
                res = self.ctx.scheduler.checkin_account(
                    acc["id"], trigger_type="manual", pool_group="gemini", force=False
                )
                if res.get("skipped"):
                    skipped += 1
                elif res.get("ok"):
                    done += 1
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
            f"全局 5h 自动签到已{'开启' if not cur else '暂停'}",
        )
        if self.tray:
            self.tray.update_menu()

    def _tray_toggle_autostart(self, *_args: Any) -> None:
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
        self._quitting = True
        self._stop_tooltip_event.set()
        if self.ctx:
            self.ctx.scheduler.stop()
        if self.server:
            try:
                self.server.shutdown()
            except Exception:
                pass
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.window:
            try:
                self.window.destroy()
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

    def _start_tray(self) -> None:
        icon_img = _load_app_icon_image()
        menu = pystray.Menu(
            pystray.MenuItem("打开主界面", lambda *_: self.show_window(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("立即同步全部额度", self._tray_sync_all),
            pystray.MenuItem("一键补签未激活号", self._tray_checkin_dormant),
            pystray.MenuItem(
                "全局 5h 自动签到",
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
        threading.Thread(target=self.tray.run, name="agy-tray", daemon=True).start()
        threading.Thread(target=self._tooltip_loop, name="agy-tray-tip", daemon=True).start()

    def _start_embedded_server(self) -> int:
        self.ctx = HubContext(
            db_path=self.db_path,
            start_scheduler=True,
            desktop_mode=True,
            on_show_window=self.show_window,
            on_checkin_event=self._on_checkin_event,
            on_alert_event=self._on_alert_event,
        )
        try:
            self.server = ThreadingHTTPServer((self.host, self.port), make_handler(self.ctx))
        except OSError:
            # Fallback to ephemeral port if 8787 is held by an unrelated service
            self.server = ThreadingHTTPServer((self.host, 0), make_handler(self.ctx))
            self.port = int(self.server.server_address[1])

        threading.Thread(target=self.server.serve_forever, name="agy-http", daemon=True).start()
        return self.port

    def run(self) -> None:
        # 1. Single-instance check: wake running desktop app instead of duplicating
        if _try_wake_existing_instance(self.host, self.port):
            return

        # 2. Start embedded HTTP API + 5h smart check-in scheduler
        actual_port = self._start_embedded_server()
        url = f"http://{self.host}:{actual_port}"

        # 3. Start Windows System Tray icon
        self._start_tray()

        # 4. Create native Edge WebView2 desktop window
        storage_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AntigravityProHub" / "webview2"
        storage_dir.mkdir(parents=True, exist_ok=True)

        # Always create initially hidden so dark titlebar + icon + WebView2 dark canvas
        # are fully applied BEFORE the first visible frame (eliminates white/unthemed startup flash).
        self.window = webview.create_window(
            title=WINDOW_TITLE,
            url=url,
            width=1320,
            height=880,
            min_size=(940, 640),
            background_color="#0c121c",
            hidden=True,
            text_select=True,
        )
        self.window.events.closing += self._on_window_closing

        def _on_before_show() -> None:
            # Fires synchronously on the WinForms UI thread BEFORE browser.Show()!
            try:
                native = getattr(self.window, "native", None)
                if native is not None:
                    native.ShowInTaskbar = False
                    hwnd = int(native.Handle.ToInt64())
                    _apply_windows_dark_titlebar_and_icon_hwnd(hwnd, _get_ico_path())
            except Exception:
                pass

        def _reveal_once() -> None:
            if self.start_minimized or self._initial_reveal_done or self._quitting:
                return
            self._initial_reveal_done = True
            self.show_window()

        self.window.events.before_show += _on_before_show
        self.window.events.loaded += _reveal_once

        def _on_started() -> None:
            _apply_windows_dark_titlebar_and_icon(WINDOW_TITLE, _get_ico_path())
            self._refresh_tray_tooltip()
            if self.start_minimized:
                self._notify(WINDOW_TITLE, "已在后台托盘静默运行，5h 自动签到守护已就绪。")
            else:
                # Safety fallback if loaded event fired earlier or took >1.2s
                time.sleep(0.9)
                _reveal_once()

        try:
            webview.start(
                func=_on_started,
                gui="edgechromium",
                private_mode=False,
                storage_path=str(storage_dir),
            )
        finally:
            self._quitting = True
            self._stop_tooltip_event.set()
            if self.ctx:
                self.ctx.scheduler.stop()
            if self.server:
                try:
                    self.server.shutdown()
                    self.server.server_close()
                except Exception:
                    pass
            if self.tray:
                try:
                    self.tray.stop()
                except Exception:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Pro Hub Desktop Application")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default="")
    parser.add_argument("--minimized", action="store_true", help="Start silently minimized to System Tray")
    args = parser.parse_args()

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
