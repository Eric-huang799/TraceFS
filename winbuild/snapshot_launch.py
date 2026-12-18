"""Windowed quick-entry launcher: create one snapshot without opening the main app."""
from datetime import datetime
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from tracefs import bundled
from tracefs.maintenance import BUSY
from tracefs.ops import OperationCancelled
from tracefs.snapshot_service import create_snapshot

AUTO_CLOSE_MS = 1500
LOG_NAME = "context-snapshot.log"


def _log(message, source=""):
    try:
        home = bundled.profile()
        home.mkdir(parents=True, exist_ok=True)
        path = home / LOG_NAME
        line = f"{datetime.now().isoformat(timespec='seconds')}  {source}  {message}".rstrip()
        with path.open("a", encoding="utf8") as stream:
            stream.write(line + "\n")
        try:
            lines = path.read_text(encoding="utf8").splitlines()
            if len(lines) > 100:
                path.write_text("\n".join(lines[-100:]) + "\n", encoding="utf8")
        except OSError:
            pass
    except OSError:
        pass


def _main_exe():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).with_name("TraceFS.exe")
    return Path(__file__).resolve().parents[1] / "TraceFS.exe"


def _reason_text(reason):
    if "链接" in reason:
        return "链接或联接点"
    if "脱机" in reason or "占位" in reason:
        return "脱机或占位文件"
    if "无法读取" in reason:
        return "无法读取"
    return reason[:60]


def _size(value):
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _result_text(result):
    lines = [f"快照已建立：{result['label']}",
             f"{result['files']} 个文件，其中 {result['index_only']} 个仅有摘要（超过 64 MiB）"]
    skipped = result.get("skipped", 0)
    if skipped:
        sample = result.get("skipped_sample") or []
        details = "、".join(_reason_text(str(item.get("reason", ""))) for item in sample[:3])
        lines.append(f"跳过 {skipped} 项" + (f"（{details}）" if details else ""))
    lines.append(f"本次新增 {result.get('new_objects', 0)} 个对象，"
                 f"{_size(result.get('added_bytes', 0))}；库内共 {result.get('objects', 0)} 个对象")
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


def register(snapshot_exe=None, main_exe=None):
    import winreg
    snapshot = Path(snapshot_exe or sys.executable).resolve()
    main = Path(main_exe) if main_exe else snapshot.with_name("TraceFS.exe")
    if not snapshot.is_file():
        raise ValueError("找不到 TraceFS-Snapshot.exe")
    if not main.is_file():
        raise ValueError("找不到同目录的 TraceFS.exe")
    key_path = r"Software\Classes\Directory\shell\TraceFS.Snapshot"
    command_path = key_path + r"\Command"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "用 TraceFS 建立快照")
        winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, f"{main},0")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, command_path, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ,
                          f'"{snapshot}" "%1"')


def unregister():
    import winreg
    removed = False
    for path in (r"Software\Classes\Directory\shell\TraceFS.Snapshot\Command",
                 r"Software\Classes\Directory\shell\TraceFS.Snapshot"):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            removed = True
        except FileNotFoundError:
            pass
    return removed


def _notify(message):
    if sys.stderr is not None:
        print(message, file=sys.stderr)
        return
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("TraceFS", message)
        root.destroy()
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    quiet = "--quiet" in argv
    if argv and argv[0] in ("--register", "--unregister"):
        try:
            if argv[0] == "--register":
                register()
                if not quiet:
                    _notify("已注册资源管理器右键菜单：用 TraceFS 建立快照")
            else:
                unregister()
                if not quiet:
                    _notify("已移除 TraceFS 右键菜单")
            return 0
        except (OSError, ValueError) as exc:
            _log(f"registry error={exc}")
            if not quiet:
                _notify(f"右键菜单操作失败：{exc}")
            return 1
    if not argv:
        _notify("请通过资源管理器右键文件夹，或先运行 --register 注册菜单。")
        return 1
    source = argv[0]
    try:
        root = ProgressWindow(source)
    except Exception as exc:
        _log(f"window error={exc}", source)
        _notify(f"无法显示快照进度窗：{exc}")
        return 1
    return root.run()


try:
    from winbuild.snapshot_window import ProgressWindow
except ImportError:
    from snapshot_window import ProgressWindow


if __name__ == "__main__":
    sys.exit(main())
