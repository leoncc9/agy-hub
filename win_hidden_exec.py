"""Win32 kernel-level hidden desktop subprocess runner for zero console/grandchild window flashes.

On Windows, even when a GUI parent launches a child CLI with CREATE_NO_WINDOW + SW_HIDE,
child CLIs that create ConPTY PseudoConsoleWindow handles or spawn nested shells
(e.g. `agy.EXE` launching `cmd /c npx ...` for MCP servers) can still briefly flash a
window on the user's interactive `WinSta0\\Default` desktop.

Running those background subprocesses on a dedicated invisible desktop created via
`CreateDesktopW` (`WinSta0\\AgyHubSilent`) ensures the child AND every descendant process
inherit `lpDesktop` at the Windows kernel level and can never paint a pixel or steal
focus on the user's visible desktop.
"""

from __future__ import annotations

import atexit
import ctypes
import subprocess
import sys
import threading
from pathlib import Path

HIDDEN_DESKTOP_NAME = "AgyHubSilent"
HIDDEN_DESKTOP_QUALIFIED = f"WinSta0\\{HIDDEN_DESKTOP_NAME}"

_desktop_lock = threading.Lock()
_desktop_handle: int = 0
_desktop_failed: bool = False


if sys.platform == "win32":
    import ctypes.wintypes as wt

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    _GENERIC_ALL = 0x10000000
    _GENERIC_READ = 0x80000000
    _FILE_SHARE_READ = 0x1
    _FILE_SHARE_WRITE = 0x2
    _OPEN_EXISTING = 3
    _HANDLE_FLAG_INHERIT = 0x00000001
    _STARTF_USESHOWWINDOW = 0x00000001
    _STARTF_USESTDHANDLES = 0x00000100
    _SW_HIDE = 0
    _CREATE_NO_WINDOW = 0x08000000
    _CREATE_SUSPENDED = 0x00000004
    _WAIT_TIMEOUT = 0x00000102
    _JOB_OBJECT_EXTENDED_LIMIT_INFO = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wt.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wt.BOOL),
        ]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("lpReserved", wt.LPWSTR),
            ("lpDesktop", wt.LPWSTR),
            ("lpTitle", wt.LPWSTR),
            ("dwX", wt.DWORD),
            ("dwY", wt.DWORD),
            ("dwXSize", wt.DWORD),
            ("dwYSize", wt.DWORD),
            ("dwXCountChars", wt.DWORD),
            ("dwYCountChars", wt.DWORD),
            ("dwFillAttribute", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("wShowWindow", wt.WORD),
            ("cbReserved2", wt.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wt.HANDLE),
            ("hStdOutput", wt.HANDLE),
            ("hStdError", wt.HANDLE),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wt.HANDLE),
            ("hThread", wt.HANDLE),
            ("dwProcessId", wt.DWORD),
            ("dwThreadId", wt.DWORD),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wt.DWORD),
            ("SchedulingClass", wt.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _user32.CreateDesktopW.argtypes = [
        wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p
    ]
    _user32.CreateDesktopW.restype = wt.HANDLE
    _user32.CloseDesktop.argtypes = [wt.HANDLE]
    _user32.CloseDesktop.restype = wt.BOOL

    _kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wt.HANDLE),
        ctypes.POINTER(wt.HANDLE),
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wt.DWORD,
    ]
    _kernel32.CreatePipe.restype = wt.BOOL
    _kernel32.SetHandleInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD]
    _kernel32.SetHandleInformation.restype = wt.BOOL
    _kernel32.CreateFileW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(_SECURITY_ATTRIBUTES), wt.DWORD, wt.DWORD, wt.HANDLE
    ]
    _kernel32.CreateFileW.restype = wt.HANDLE
    _kernel32.CreateProcessW.argtypes = [
        wt.LPCWSTR,
        wt.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wt.BOOL,
        wt.DWORD,
        ctypes.c_void_p,
        wt.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    _kernel32.CreateProcessW.restype = wt.BOOL
    _kernel32.ReadFile.argtypes = [
        wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p
    ]
    _kernel32.ReadFile.restype = wt.BOOL
    _kernel32.WriteFile.argtypes = [
        wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p
    ]
    _kernel32.WriteFile.restype = wt.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    _kernel32.WaitForSingleObject.restype = wt.DWORD
    _kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wt.BOOL
    _kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    _kernel32.TerminateProcess.restype = wt.BOOL
    _kernel32.ResumeThread.argtypes = [wt.HANDLE]
    _kernel32.ResumeThread.restype = wt.DWORD
    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wt.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    _kernel32.SetInformationJobObject.restype = wt.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wt.BOOL
    _kernel32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
    _kernel32.TerminateJobObject.restype = wt.BOOL


def _cleanup_hidden_desktop() -> None:
    global _desktop_handle
    if sys.platform != "win32":
        return
    with _desktop_lock:
        if _desktop_handle:
            try:
                _user32.CloseDesktop(_desktop_handle)
            except Exception:
                pass
            _desktop_handle = 0


atexit.register(_cleanup_hidden_desktop)


def _ensure_hidden_desktop() -> bool:
    """Create or reuse the isolated invisible Win32 desktop for this process."""
    global _desktop_handle, _desktop_failed
    if sys.platform != "win32" or _desktop_failed:
        return False
    if _desktop_handle:
        return True
    with _desktop_lock:
        if _desktop_handle:
            return True
        if _desktop_failed:
            return False
        h = _user32.CreateDesktopW(HIDDEN_DESKTOP_NAME, None, None, 0, _GENERIC_ALL, None)
        if not h:
            _desktop_failed = True
            return False
        _desktop_handle = int(h)
        return True


def run_on_hidden_desktop(
    cmd: list[str],
    timeout: int = 60,
) -> subprocess.CompletedProcess[str] | None:
    """Execute `cmd` on `WinSta0\\AgyHubSilent` with Job-Object tree cleanup.

    Returns a CompletedProcess on Windows if the hidden desktop is available,
    or None if the caller should fall back to standard `subprocess.run`.
    Raises TimeoutError on timeout (after killing the entire descendant tree).
    """
    if sys.platform != "win32" or not _ensure_hidden_desktop():
        return None

    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    out_r, out_w = wt.HANDLE(), wt.HANDLE()
    err_r, err_w = wt.HANDLE(), wt.HANDLE()
    if not _kernel32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), ctypes.byref(sa), 0):
        return None
    if not _kernel32.CreatePipe(ctypes.byref(err_r), ctypes.byref(err_w), ctypes.byref(sa), 0):
        _kernel32.CloseHandle(out_r)
        _kernel32.CloseHandle(out_w)
        return None

    _kernel32.SetHandleInformation(out_r, _HANDLE_FLAG_INHERIT, 0)
    _kernel32.SetHandleInformation(err_r, _HANDLE_FLAG_INHERIT, 0)
    h_nul = _kernel32.CreateFileW(
        "NUL", _GENERIC_READ, _FILE_SHARE_READ | _FILE_SHARE_WRITE, ctypes.byref(sa), _OPEN_EXISTING, 0, None
    )

    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(_STARTUPINFOW)
    si.lpDesktop = HIDDEN_DESKTOP_QUALIFIED
    si.dwFlags = _STARTF_USESHOWWINDOW | _STARTF_USESTDHANDLES
    si.wShowWindow = _SW_HIDE
    si.hStdInput = h_nul
    si.hStdOutput = out_w
    si.hStdError = err_w
    pi = _PROCESS_INFORMATION()

    cmdline_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
    ok = _kernel32.CreateProcessW(
        None,
        cmdline_buf,
        None,
        None,
        True,
        _CREATE_NO_WINDOW | _CREATE_SUSPENDED,
        None,
        None,
        ctypes.byref(si),
        ctypes.byref(pi),
    )

    _kernel32.CloseHandle(out_w)
    _kernel32.CloseHandle(err_w)
    if h_nul:
        _kernel32.CloseHandle(h_nul)

    if not ok:
        _kernel32.CloseHandle(out_r)
        _kernel32.CloseHandle(err_r)
        return None

    # Attach to a per-invocation Job Object so timeout kills the entire descendant tree cleanly
    h_job = _kernel32.CreateJobObjectW(None, None)
    if h_job:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _kernel32.SetInformationJobObject(
            h_job, _JOB_OBJECT_EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not _kernel32.AssignProcessToJobObject(h_job, pi.hProcess):
            _kernel32.CloseHandle(h_job)
            h_job = None

    _kernel32.ResumeThread(pi.hThread)

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(handle: wt.HANDLE, dest: list[bytes]) -> None:
        buf = ctypes.create_string_buffer(8192)
        n = wt.DWORD(0)
        try:
            while _kernel32.ReadFile(handle, buf, 8192, ctypes.byref(n), None) and n.value > 0:
                dest.append(buf.raw[: n.value])
        finally:
            _kernel32.CloseHandle(handle)

    t_out = threading.Thread(target=_drain, args=(out_r, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(err_r, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    try:
        wait_ms = max(1000, int(timeout * 1000))
        wres = _kernel32.WaitForSingleObject(pi.hProcess, wait_ms)
        if wres == _WAIT_TIMEOUT:
            if h_job:
                _kernel32.TerminateJobObject(h_job, 1)
            else:
                _kernel32.TerminateProcess(pi.hProcess, 1)
            exe_label = Path(cmd[0]).name if cmd else "command"
            raise TimeoutError(f"执行超时（{exe_label} >{timeout}s），请检查远端或 WSL 节点响应")

        rc = wt.DWORD(0)
        _kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(rc))
        # Give reader threads a moment to drain all buffered output from the exited main process
        t_out.join(timeout=0.5)
        t_err.join(timeout=0.5)
        # If any lingering grandchild (e.g. MCP helper) still holds pipes open, clean up the job tree
        if h_job and (t_out.is_alive() or t_err.is_alive()):
            _kernel32.TerminateJobObject(h_job, int(rc.value))
    finally:
        if h_job:
            _kernel32.CloseHandle(h_job)
        _kernel32.CloseHandle(pi.hThread)
        _kernel32.CloseHandle(pi.hProcess)
        t_out.join(timeout=2.5)
        t_err.join(timeout=2.5)

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(cmd, int(rc.value), stdout_text, stderr_text)


class HiddenProcess:
    """Long-lived child process on `WinSta0\\AgyHubSilent` with raw binary stdin/stdout/stderr pipes.

    Attached to a Job Object with KILL_ON_JOB_CLOSE so the child tree terminates automatically
    when closed or if the parent exits unexpectedly.
    """

    def __init__(
        self,
        h_process: int,
        h_thread: int,
        h_job: int,
        in_w: int,
        out_r: int,
        err_r: int,
    ) -> None:
        self._h_process = int(h_process)
        self._h_thread = int(h_thread)
        self._h_job = int(h_job)
        self._in_w = int(in_w)
        self._out_r = int(out_r)
        self._err_r = int(err_r)
        self._in_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._terminated = False

    def is_alive(self) -> bool:
        with self._state_lock:
            hp = self._h_process
            if not hp or self._terminated:
                return False
            return _kernel32.WaitForSingleObject(wt.HANDLE(hp), 0) == _WAIT_TIMEOUT

    def write_stdin(self, data: bytes) -> bool:
        if not data:
            return True
        with self._in_lock:
            hw = self._in_w
            if not hw:
                return False
            view = memoryview(data)
            written = wt.DWORD(0)
            while len(view) > 0:
                chunk = bytes(view[:65536])
                ok = _kernel32.WriteFile(wt.HANDLE(hw), chunk, len(chunk), ctypes.byref(written), None)
                if not ok or written.value == 0:
                    return False
                view = view[written.value :]
            return True

    def close_stdin(self) -> None:
        with self._in_lock:
            hw = self._in_w
            if hw:
                self._in_w = 0
                try:
                    _kernel32.CloseHandle(wt.HANDLE(hw))
                except Exception:
                    pass

    def read_stdout(self, size: int = 65536) -> bytes:
        hr = self._out_r
        if not hr:
            return b""
        buf = ctypes.create_string_buffer(max(1, size))
        n = wt.DWORD(0)
        ok = _kernel32.ReadFile(wt.HANDLE(hr), buf, len(buf), ctypes.byref(n), None)
        if not ok or n.value == 0:
            return b""
        return buf.raw[: n.value]

    def close_stdout(self) -> None:
        hr = self._out_r
        if hr:
            self._out_r = 0
            try:
                _kernel32.CloseHandle(wt.HANDLE(hr))
            except Exception:
                pass

    def read_stderr(self, size: int = 4096) -> bytes:
        hr = self._err_r
        if not hr:
            return b""
        buf = ctypes.create_string_buffer(max(1, size))
        n = wt.DWORD(0)
        ok = _kernel32.ReadFile(wt.HANDLE(hr), buf, len(buf), ctypes.byref(n), None)
        if not ok or n.value == 0:
            return b""
        return buf.raw[: n.value]

    def close_stderr(self) -> None:
        hr = self._err_r
        if hr:
            self._err_r = 0
            try:
                _kernel32.CloseHandle(wt.HANDLE(hr))
            except Exception:
                pass

    def terminate(self, grace_ms: int = 400) -> None:
        """Request graceful exit via stdin EOF, then force-terminate the Job tree."""
        self.close_stdin()
        with self._state_lock:
            if self._terminated:
                return
            self._terminated = True
            hp = self._h_process
            ht = self._h_thread
            hj = self._h_job
            self._h_process = 0
            self._h_thread = 0
            self._h_job = 0
        if hp and grace_ms > 0:
            _kernel32.WaitForSingleObject(wt.HANDLE(hp), int(grace_ms))
        if hj:
            try:
                _kernel32.TerminateJobObject(wt.HANDLE(hj), 0)
            except Exception:
                pass
            try:
                _kernel32.CloseHandle(wt.HANDLE(hj))
            except Exception:
                pass
        elif hp:
            try:
                _kernel32.TerminateProcess(wt.HANDLE(hp), 0)
            except Exception:
                pass
        if ht:
            try:
                _kernel32.CloseHandle(wt.HANDLE(ht))
            except Exception:
                pass
        if hp:
            try:
                _kernel32.CloseHandle(wt.HANDLE(hp))
            except Exception:
                pass


def spawn_on_hidden_desktop(cmd: list[str]) -> HiddenProcess | None:
    """Spawn a streaming child process on `WinSta0\\AgyHubSilent`, or None if unavailable."""
    if sys.platform != "win32" or not _ensure_hidden_desktop():
        return None

    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    in_r, in_w = wt.HANDLE(), wt.HANDLE()
    out_r, out_w = wt.HANDLE(), wt.HANDLE()
    err_r, err_w = wt.HANDLE(), wt.HANDLE()

    if not _kernel32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), ctypes.byref(sa), 0):
        return None
    if not _kernel32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), ctypes.byref(sa), 0):
        _kernel32.CloseHandle(in_r)
        _kernel32.CloseHandle(in_w)
        return None
    if not _kernel32.CreatePipe(ctypes.byref(err_r), ctypes.byref(err_w), ctypes.byref(sa), 0):
        _kernel32.CloseHandle(in_r)
        _kernel32.CloseHandle(in_w)
        _kernel32.CloseHandle(out_r)
        _kernel32.CloseHandle(out_w)
        return None

    # Parent ends must NOT be inherited by child processes
    _kernel32.SetHandleInformation(in_w, _HANDLE_FLAG_INHERIT, 0)
    _kernel32.SetHandleInformation(out_r, _HANDLE_FLAG_INHERIT, 0)
    _kernel32.SetHandleInformation(err_r, _HANDLE_FLAG_INHERIT, 0)

    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(_STARTUPINFOW)
    si.lpDesktop = HIDDEN_DESKTOP_QUALIFIED
    si.dwFlags = _STARTF_USESHOWWINDOW | _STARTF_USESTDHANDLES
    si.wShowWindow = _SW_HIDE
    si.hStdInput = in_r
    si.hStdOutput = out_w
    si.hStdError = err_w
    pi = _PROCESS_INFORMATION()

    cmdline_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
    ok = _kernel32.CreateProcessW(
        None,
        cmdline_buf,
        None,
        None,
        True,
        _CREATE_NO_WINDOW | _CREATE_SUSPENDED,
        None,
        None,
        ctypes.byref(si),
        ctypes.byref(pi),
    )

    _kernel32.CloseHandle(in_r)
    _kernel32.CloseHandle(out_w)
    _kernel32.CloseHandle(err_w)

    if not ok:
        _kernel32.CloseHandle(in_w)
        _kernel32.CloseHandle(out_r)
        _kernel32.CloseHandle(err_r)
        return None

    h_job = _kernel32.CreateJobObjectW(None, None)
    if h_job:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _kernel32.SetInformationJobObject(
            h_job, _JOB_OBJECT_EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not _kernel32.AssignProcessToJobObject(h_job, pi.hProcess):
            _kernel32.CloseHandle(h_job)
            h_job = 0

    _kernel32.ResumeThread(pi.hThread)
    return HiddenProcess(
        h_process=int(pi.hProcess or 0),
        h_thread=int(pi.hThread or 0),
        h_job=int(h_job or 0),
        in_w=int(in_w.value or 0),
        out_r=int(out_r.value or 0),
        err_r=int(err_r.value or 0),
    )
