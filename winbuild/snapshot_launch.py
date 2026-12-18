"""Windowed quick-entry launcher: create one snapshot without opening the main app."""
from datetime import datetime
from pathlib import Path
import sys

from tracefs import bundled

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
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "TraceFS", 0x40 | 0x40000)
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    quiet = "--quiet" in argv
    if "--worker" in argv:
        argv = [arg for arg in argv if arg != "--worker"]
        if not argv:
            return 2
        from tracefs.snapshot_worker import run
        return run(argv[0])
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
    from winbuild.snapshot_progress import ProgressWindow
except ImportError:
    from snapshot_progress import ProgressWindow


if __name__ == "__main__":
    sys.exit(main())
