"""Native Windows shell progress dialog for the quick snapshot entry."""
import ctypes
from ctypes import c_void_p, c_ulong, c_ulonglong, c_wchar_p, c_long, wintypes, WINFUNCTYPE
from datetime import datetime
import queue
import threading
import time

from tracefs import bundled
from tracefs.maintenance import BUSY
from tracefs.ops import OperationCancelled
from tracefs.snapshot_service import create_snapshot

# IProgressDialog from shell32.dll (the native Windows copy-style progress UI).
_CLSID_PROGRESS = "{F8383852-FCD3-11D1-A6B9-006097DF5BD4}"
_IID_PROGRESS = "{EBBC7C04-315E-11D2-B62F-006097DF5BD4}"
_CLSID_TASKBAR = "{56FDF344-FD6D-11D0-958A-006097C9A090}"
_IID_TASKBAR = "{56FDF342-FD6D-11D0-958A-006097C9A090}"
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_GWL_EXSTYLE = -20
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_HWND_TOPMOST = -1


def _set_topmost(hwnd):
    try:
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetWindowPos.restype = wintypes.BOOL
        return bool(user32.SetWindowPos(
            hwnd, ctypes.c_void_p(_HWND_TOPMOST), 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW))
    except Exception:
        return False
_MB_OK = 0x00000000
_MB_ICONERROR = 0x00000010
_MB_ICONWARNING = 0x00000030
_MB_ICONINFORMATION = 0x00000040
_MB_TOPMOST = 0x00040000
_PM_REMOVE = 0x0001


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    parts = text.strip("{}").split("-")
    data = bytes.fromhex(parts[3] + parts[4])
    return _GUID(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16),
                 (ctypes.c_ubyte * 8)(*data))


def _log(message):
    try:
        home = bundled.profile()
        home.mkdir(parents=True, exist_ok=True)
        path = home / "context-snapshot.log"
        with path.open("a", encoding="utf8") as stream:
            stream.write(f"{datetime.now().isoformat(timespec='seconds')}  {message}\n")
        lines = path.read_text(encoding="utf8").splitlines()
        if len(lines) > 100:
            path.write_text("\n".join(lines[-100:]) + "\n", encoding="utf8")
    except OSError:
        pass


def _size(value):
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _reason(reason):
    if "链接" in reason:
        return "链接或联接点"
    if "脱机" in reason or "占位" in reason:
        return "脱机或占位文件"
    if "无法读取" in reason:
        return "无法读取"
    return reason[:56]


def _result_detail(result):
    lines = [f"{result.get('files', 0)} 个文件 · 仅摘要 {result.get('index_only', 0)} 个"]
    if result.get("skipped"):
        sample = result.get("skipped_sample") or []
        reasons = "、".join(_reason(str(item.get("reason", ""))) for item in sample[:2])
        lines.append(f"跳过 {result['skipped']} 项" + (f"（{reasons}）" if reasons else ""))
    lines.append(f"新增 {result.get('new_objects', 0)} 个对象 · {_size(result.get('added_bytes', 0))}")
    return "\n".join(lines)


def _error_text(exc):
    message = str(exc).strip() or "建立快照失败"
    if isinstance(exc, OperationCancelled):
        return "已取消，本次写入的对象已清理。"
    if BUSY in message:
        return "归档库正在进行其它整理操作，请稍后重试。"
    if "相互包含" in message or "工作目录不能位于归档库内" in message:
        return "源目录与归档库不能相互包含，请换一个目录或换一个库。"
    if "快照名已存在" in message:
        return "同名快照已存在，请在主程序里重命名后再试。"
    if "请指定存在的源目录" in message or "请选择真实文件夹" in message:
        return "请选择一个真实文件夹，链接与文件不能直接建快照。"
    return message.splitlines()[0][:240]


def _exit_code(exc):
    if isinstance(exc, OperationCancelled):
        return 3
    return 2 if BUSY in str(exc) else 1


class _HiddenOwner:
    """A hidden tool window used as owner so dialogs never create taskbar buttons."""

    def __init__(self):
        self.hwnd = None
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE,
                ctypes.c_void_p]
            module = kernel32.GetModuleHandleW(None)
            self.hwnd = user32.CreateWindowExW(
                _WS_EX_TOOLWINDOW, "STATIC", "", 0x80000000,
                0, 0, 0, 0, None, None, module, None)
        except Exception:
            self.hwnd = None


class _TaskbarHider:
    """Remove the taskbar button for every visible window of this process."""

    def __init__(self):
        self._thread = threading.Thread(target=self._run, daemon=True,
                                       name="tracefs-taskbar-hider")
        self._taskbar = None

    def start(self):
        self._thread.start()

    def _make_taskbar(self):
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx(None, 2)
            clsid = _guid(_CLSID_TASKBAR)
            iid = _guid(_IID_TASKBAR)
            ptr = c_void_p()
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                      ctypes.byref(iid), ctypes.byref(ptr)) != 0:
                return None
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
            init = WINFUNCTYPE(c_long, c_void_p)(vtable[3])
            delete_tab = WINFUNCTYPE(c_long, c_void_p, wintypes.HWND)(vtable[5])
            if init(ptr) != 0:
                return None
            self._taskbar = (ptr, delete_tab)
            return self._taskbar
        except Exception:
            return None

    def _run(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        process_id = kernel32.GetCurrentProcessId()
        self._make_taskbar()

        @WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _lparam):
            try:
                owner = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value != process_id or not user32.IsWindowVisible(hwnd):
                    return True
                style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
                if not style & _WS_EX_TOOLWINDOW:
                    user32.SetWindowLongW(hwnd, _GWL_EXSTYLE,
                                          (style & ~_WS_EX_APPWINDOW) | _WS_EX_TOOLWINDOW)
                    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                                        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER
                                        | _SWP_NOACTIVATE | _SWP_FRAMECHANGED)
                if self._taskbar:
                    self._taskbar[1](self._taskbar[0], hwnd)
            except Exception:
                pass
            return True

        while True:
            try:
                user32.EnumWindows(visit, 0)
            except Exception:
                pass
            time.sleep(0.25)


def _messagebox(text, flags=_MB_OK | _MB_ICONINFORMATION, owner=None):
    try:
        ctypes.windll.user32.MessageBoxW(owner or 0, text, "TraceFS 快照",
                                         flags | _MB_TOPMOST)
    except Exception:
        pass


class ProgressWindow:
    """Show the native progress dialog and a native final MessageBox."""

    def __init__(self, source):
        self.source = source
        self.queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker = None
        self.result = None
        self.error = None
        self.exit_code = 1
        self.started = False
        self.ptr = None
        self.methods = {}
        self.owner = _HiddenOwner()
        self._taskbar_hider = _TaskbarHider()
        self._taskbar_hider.start()
        self._init_com()

    def _init_com(self):
        try:
            ole32 = ctypes.windll.ole32
            coinit = getattr(ole32, "CoInitializeEx", ole32.CoInitialize)
            coinit(None, 2)
            clsid = _guid(_CLSID_PROGRESS)
            iid = _guid(_IID_PROGRESS)
            ptr = c_void_p()
            hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                        ctypes.byref(iid), ctypes.byref(ptr))
            if hr != 0:
                return
            self.ptr = ptr
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents

            def method(index, result, *args):
                return WINFUNCTYPE(result, c_void_p, *args)(vtable[index])

            self.methods = {
                "start": method(3, c_long, c_void_p, c_void_p, c_ulong, c_void_p),
                "stop": method(4, c_long),
                "title": method(5, c_long, c_wchar_p),
                "cancelled": method(7, wintypes.BOOL),
                "progress": method(9, c_long, c_ulonglong, c_ulonglong),
                "line": method(10, c_long, c_ulong, c_wchar_p, wintypes.BOOL, c_wchar_p),
                "cancel_msg": method(11, c_long, c_wchar_p, c_void_p),
            }
            if self.methods["start"](ptr, self.owner.hwnd, None, 0, None) != 0:
                self.ptr = None
                return
            self.started = True
            self.methods["title"](ptr, "TraceFS 快照")
            self.methods["line"](ptr, 1, "正在建立快照", True, None)
            self.methods["line"](ptr, 2, "正在准备…", True, None)
            self.methods["cancel_msg"](ptr, "正在取消，请稍候…", None)
            self.methods["progress"](ptr, 0, 0)
            hwnd = ctypes.windll.user32.FindWindowW(None, "TraceFS 快照")
            if hwnd:
                _set_topmost(hwnd)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            self.ptr = None
            self.started = False

    def _update(self, message, done=0, total=0):
        if not self.started:
            return
        try:
            self.methods["line"](self.ptr, 2, message, True, None)
            self.methods["progress"](self.ptr, max(0, int(done)), max(0, int(total)))
        except Exception:
            pass

    def _raise_progress(self):
        hwnd = ctypes.windll.user32.FindWindowW(None, "TraceFS 快照")
        if not hwnd:
            return False
        _set_topmost(hwnd)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        return True

    def _pump(self):
        user32 = ctypes.windll.user32
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _work(self):
        def progress(_stage, message, done=0, total=0):
            self.queue.put(("progress", message, done, total))

        try:
            result = create_snapshot(self.source, best_effort=True, progress=progress,
                                     cancel=self.cancel_event)
        except OperationCancelled as exc:
            self.queue.put(("error", exc, 0, 0))
        except Exception as exc:
            self.queue.put(("error", exc, 0, 0))
        else:
            self.queue.put(("success", result, 0, 0))

    def _stop(self):
        if self.started and self.ptr is not None:
            try:
                self.methods["stop"](self.ptr)
            except Exception:
                pass
            self.started = False

    def run(self):
        self.worker = threading.Thread(target=self._work, daemon=True,
                                       name="tracefs-context-snapshot")
        self.worker.start()
        last_update = 0.0
        while True:
            self._pump()
            self._raise_progress()
            while not self.queue.empty():
                kind, value, done, total = self.queue.get_nowait()
                if kind == "progress":
                    now = time.monotonic()
                    if now - last_update >= 0.12:
                        self._update(value, done, total)
                        last_update = now
                elif kind == "success":
                    self.result = value
                    self.exit_code = 0
                elif kind == "error":
                    self.error = value
                    self.exit_code = _exit_code(value)
            if self.started and self.methods["cancelled"](self.ptr):
                if not self.cancel_event.is_set():
                    self.cancel_event.set()
                    self._update("正在取消，请稍候…", 0, 0)
            if self.result is not None or self.error is not None:
                break
            time.sleep(0.05)
        self._stop()
        if self.error is not None:
            text = _error_text(self.error)
            _log(f"error={text}")
            _messagebox(text, _MB_OK | (_MB_ICONWARNING if isinstance(
                self.error, OperationCancelled) else _MB_ICONERROR),
                owner=self.owner.hwnd)
            return self.exit_code
        detail = _result_detail(self.result)
        _log(f"snapshot={self.result.get('label')} files={self.result.get('files')} "
             f"skipped={self.result.get('skipped')} objects={self.result.get('objects')}")
        _messagebox(f"快照已建立：{self.result['label']}\n\n{detail}",
                    owner=self.owner.hwnd)
        return 0
