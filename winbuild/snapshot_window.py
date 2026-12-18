"""Minimal, light-weight frosted window for the quick snapshot entry."""
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from tracefs import bundled
from tracefs.maintenance import BUSY
from tracefs.ops import OperationCancelled
from tracefs.snapshot_service import create_snapshot

AUTO_CLOSE_MS = 1500
BG_KEY = "#000000"
WIDTH, HEIGHT = 470, 310


def _light_theme():
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except OSError:
        return False


def _apply_glass(root, light):
    """Use a light DWM Acrylic tint; return False when the OS cannot provide it."""
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())

        class ACCENTPOLICY(ctypes.Structure):
            _fields_ = [("AccentState", ctypes.c_int),
                        ("AccentFlags", ctypes.c_int),
                        ("GradientColor", ctypes.c_uint),
                        ("AnimationId", ctypes.c_int)]

        class WINCOMPATTRDATA(ctypes.Structure):
            _fields_ = [("Attribute", ctypes.c_int),
                        ("Data", ctypes.POINTER(ACCENTPOLICY)),
                        ("SizeOfData", ctypes.c_size_t)]

        accent = ACCENTPOLICY(4, 2, 0xB3F5F5F7 if light else 0xB31C1C1E, 0)
        data = WINCOMPATTRDATA(19, ctypes.pointer(accent), ctypes.sizeof(accent))
        setter = getattr(ctypes.windll.user32, "SetWindowCompositionAttribute", None)
        if setter is None or not setter(hwnd, ctypes.byref(data)):
            return False
        corner = ctypes.c_int(2)
        try:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), 4)
        except Exception:
            pass
        return True
    except Exception:
        return False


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


def _main_exe():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).with_name("TraceFS.exe")
    return Path(__file__).resolve().parents[1] / "TraceFS.exe"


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


class ProgressWindow:
    def __init__(self, source):
        import tkinter as tk
        self.tk = tk
        self.root = tk.Tk()
        self.root.title("TraceFS 快照")
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.configure(bg=BG_KEY)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", BG_KEY)
        self.source = Path(source)
        self.queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker = None
        self.result = None
        self.exit_code = 1
        self.done = False
        self.closing = False
        self._drag = None
        self._button_seq = 0
        self._progress_job = None
        self.light = _light_theme()
        self._colors()
        self.root.geometry(f"{WIDTH}x{HEIGHT}")
        self.canvas = tk.Canvas(self.root, width=WIDTH, height=HEIGHT, bg=BG_KEY,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.root.update_idletasks()
        if not _apply_glass(self.root, self.light):
            try:
                self.root.attributes("-transparentcolor", "")
            except Exception:
                pass
            self.root.configure(bg=self.surface)
            self.canvas.configure(bg=self.surface)
        self._draw()
        self._center()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", lambda _event: self.close())
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.root.focus_force()
        self.start()

    def _colors(self):
        if self.light:
            self.surface = "#F5F5F7"
            self.text_primary = "#1D1D1F"
            self.text_secondary = "#6E6E73"
            self.accent = "#007AFF"
            self.accent_hover = "#0071E3"
            self.accent_text = "#FFFFFF"
            self.secondary_fill = "#E5E5EA"
            self.secondary_hover = "#D1D1D6"
            self.track = "#D1D1D6"
            self.success = "#248A3D"
            self.danger = "#D70015"
        else:
            self.surface = "#1C1C1E"
            self.text_primary = "#F5F5F7"
            self.text_secondary = "#A1A1A6"
            self.accent = "#0A84FF"
            self.accent_hover = "#409CFF"
            self.accent_text = "#FFFFFF"
            self.secondary_fill = "#2C2C2E"
            self.secondary_hover = "#3A3A3C"
            self.track = "#3A3A3C"
            self.success = "#30D158"
            self.danger = "#FF453A"

    def _center(self):
        self.root.update_idletasks()
        x = max(0, (self.root.winfo_screenwidth() - WIDTH) // 2)
        y = max(0, (self.root.winfo_screenheight() - HEIGHT) // 2)
        self.root.geometry(f"{WIDTH}x{HEIGHT}+{x}+{y}")

    def _draw(self):
        c = self.canvas
        c.create_text(24, 23, text="TraceFS", anchor="w", fill=self.text_primary,
                      font=("Segoe UI Variable Display", 12, "bold"))
        c.create_text(96, 24, text="快照", anchor="w", fill=self.text_secondary,
                      font=("Microsoft YaHei UI", 10))
        self.close_item = c.create_text(WIDTH - 24, 23, text="×", anchor="e",
                                        fill=self.text_secondary,
                                        font=("Segoe UI Variable Display", 17))
        c.tag_bind(self.close_item, "<Button-1>", self._close_event)
        c.tag_bind(self.close_item, "<Enter>", lambda _e: c.itemconfigure(
            self.close_item, fill=self.text_primary))
        c.tag_bind(self.close_item, "<Leave>", lambda _e: c.itemconfigure(
            self.close_item, fill=self.text_secondary))
        self.eyebrow_item = c.create_text(24, 66, text="", anchor="w",
                                         font=("Microsoft YaHei UI", 9, "bold"))
        self.title_item = c.create_text(24, 86, text="", anchor="nw", width=WIDTH - 48,
                                        fill=self.text_primary,
                                        font=("Microsoft YaHei UI", 17, "bold"))
        self.detail_item = c.create_text(24, 127, text="", anchor="nw", width=WIDTH - 48,
                                         fill=self.text_secondary,
                                         font=("Microsoft YaHei UI", 10))
        self.track_item = c.create_line(24, 220, WIDTH - 24, 220, width=4,
                                        capstyle=self.tk.ROUND, fill=self.track, state="hidden")
        self.indicator_item = c.create_line(24, 220, 100, 220, width=4,
                                            capstyle=self.tk.ROUND, fill=self.accent,
                                            state="hidden")

    def _set_copy(self, eyebrow, title, detail, color):
        self.canvas.itemconfigure(self.eyebrow_item, text=eyebrow, fill=color)
        self.canvas.itemconfigure(self.title_item, text=title)
        self.canvas.itemconfigure(self.detail_item, text=detail)

    def _start_progress(self):
        self.canvas.itemconfigure(self.track_item, state="normal")
        self.canvas.itemconfigure(self.indicator_item, state="normal")
        self._progress_job = None
        self._tick_progress()

    def _stop_progress(self):
        if self._progress_job is not None:
            try:
                self.root.after_cancel(self._progress_job)
            except Exception:
                pass
            self._progress_job = None
        self.canvas.itemconfigure(self.track_item, state="hidden")
        self.canvas.itemconfigure(self.indicator_item, state="hidden")

    def _tick_progress(self):
        if self.done or not self.root.winfo_exists():
            return
        phase = (time.monotonic() * 0.75) % 1.0
        position = phase * 2 if phase < 0.5 else (1.0 - phase) * 2
        start = 24 + (WIDTH - 48 - 66) * position
        self.canvas.coords(self.indicator_item, start, 220, start + 66, 220)
        self._progress_job = self.root.after(18, self._tick_progress)

    def _pill(self, x1, y1, x2, y2, radius, fill, tag):
        c = self.canvas
        tags = ("buttons", tag)
        items = [
            c.create_oval(x1, y1, x1 + 2 * radius, y1 + 2 * radius, fill=fill,
                          outline="", tags=tags),
            c.create_oval(x2 - 2 * radius, y1, x2, y1 + 2 * radius, fill=fill,
                          outline="", tags=tags),
            c.create_oval(x1, y2 - 2 * radius, x1 + 2 * radius, y2, fill=fill,
                          outline="", tags=tags),
            c.create_oval(x2 - 2 * radius, y2 - 2 * radius, x2, y2, fill=fill,
                          outline="", tags=tags),
            c.create_rectangle(x1 + radius, y1, x2 - radius, y2, fill=fill,
                               outline="", tags=tags),
            c.create_rectangle(x1, y1 + radius, x2, y2 - radius, fill=fill,
                               outline="", tags=tags),
        ]
        return items

    def _set_buttons(self, specs):
        self.canvas.delete("buttons")
        widths = {"在 TraceFS 中打开": 154, "重试": 86, "关闭": 70, "取消": 70}
        right = WIDTH - 24
        y1, height, radius = HEIGHT - 58, 32, 16
        for text, primary, action in reversed(specs):
            width = widths.get(text, 86)
            x1, x2 = right - width, right
            self._button_seq += 1
            tag = f"btn{self._button_seq}"
            fill = self.accent if primary else self.secondary_fill
            hover = self.accent_hover if primary else self.secondary_hover
            shapes = self._pill(x1, y1, x2, y1 + height, radius, fill, tag)
            self.canvas.create_text((x1 + x2) / 2, y1 + height / 2, text=text,
                                    fill=self.accent_text if primary else self.text_primary,
                                    font=("Microsoft YaHei UI", 10, "bold"), tags=("buttons", tag))
            self.canvas.tag_bind(tag, "<Button-1>",
                                 lambda _e, action=action: self._run_action(action))
            self.canvas.tag_bind(tag, "<Enter>",
                                 lambda _e, shapes=shapes, hover=hover: [
                                     self.canvas.itemconfigure(item, fill=hover) for item in shapes])
            self.canvas.tag_bind(tag, "<Leave>",
                                 lambda _e, shapes=shapes, fill=fill: [
                                     self.canvas.itemconfigure(item, fill=fill) for item in shapes])
            right = x1 - 10

    def _run_action(self, action):
        action()
        return "break"

    def _close_event(self, _event):
        self.close()
        return "break"

    def _drag_start(self, event):
        if event.y <= 56:
            self._drag = (event.x_root - self.root.winfo_x(),
                          event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        if self._drag:
            self.root.geometry(f"+{event.x_root - self._drag[0]}+{event.y_root - self._drag[1]}")

    def start(self):
        if self.worker is not None and self.worker.is_alive():
            return
        self.cancel_event = threading.Event()
        self.done = False
        self.closing = False
        self.result = None
        self.exit_code = 1
        self._set_copy("正在建立快照", self.source.name, "正在准备…", self.accent)
        self._start_progress()
        self._set_buttons([("取消", False, self.cancel)])
        self.worker = threading.Thread(target=self._work, daemon=True,
                                       name="tracefs-context-snapshot")
        self.worker.start()
        self.root.after(80, self.poll)

    def _work(self):
        def progress(_stage, message, done=0, total=0):
            self.queue.put(("progress", message))

        try:
            result = create_snapshot(self.source, best_effort=True, progress=progress,
                                     cancel=self.cancel_event)
        except OperationCancelled as exc:
            self.queue.put(("error", exc))
        except Exception as exc:
            self.queue.put(("error", exc))
        else:
            self.queue.put(("success", result))

    def poll(self):
        while not self.queue.empty():
            kind, value = self.queue.get_nowait()
            if kind == "progress":
                self.canvas.itemconfigure(self.detail_item, text=value)
            elif kind == "success":
                self.result = value
                self.done = True
                self.exit_code = 0
                self._stop_progress()
                self._set_copy("快照已建立", value["label"], _result_detail(value),
                               self.success)
                self._set_buttons([("关闭", False, self.close),
                                   ("在 TraceFS 中打开", True, self.open_main)])
                if self.closing:
                    self.root.after(30, self.close)
                else:
                    self.root.after(AUTO_CLOSE_MS, self.close)
                _log(f"snapshot={value.get('label')} files={value.get('files')} "
                     f"skipped={value.get('skipped')} objects={value.get('objects')}")
            elif kind == "error":
                self.done = True
                self.exit_code = _exit_code(value)
                self._stop_progress()
                if isinstance(value, OperationCancelled):
                    self._set_copy("已取消", self.source.name,
                                   "本次写入的对象已清理。", self.text_secondary)
                else:
                    self._set_copy("无法建立快照", self.source.name,
                                   _error_text(value), self.danger)
                self._set_buttons([("关闭", False, self.close),
                                   ("重试", True, self.retry)])
                _log(f"error={_error_text(value)}")
                if self.closing:
                    self.root.after(30, self.close)
        if not self.done:
            self.root.after(80, self.poll)

    def cancel(self):
        if self.done:
            return
        self.cancel_event.set()
        self._set_copy("正在取消", self.source.name, "正在清理本次写入…", self.text_secondary)
        self._set_buttons([])

    def retry(self):
        if self.done:
            self.start()

    def open_main(self):
        if not self.result:
            return
        main = _main_exe()
        if not main.is_file():
            self.canvas.itemconfigure(self.detail_item,
                                      text="找不到 TraceFS.exe，请确认它和本程序在同一目录。")
            return
        try:
            subprocess.Popen([str(main), "--repo", str(self.result.get("repo", ""))])
        except OSError as exc:
            self.canvas.itemconfigure(self.detail_item, text=f"无法打开 TraceFS：{exc}")
            return
        self.close()

    def close(self):
        if self.worker is not None and self.worker.is_alive() and not self.done:
            self.closing = True
            self.cancel_event.set()
            self._set_copy("正在取消", self.source.name, "正在清理本次写入…", self.text_secondary)
            self._set_buttons([])
            if self.root.winfo_exists():
                self.root.after(80, self.poll)
            return
        self.closing = False
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()
        return self.exit_code
