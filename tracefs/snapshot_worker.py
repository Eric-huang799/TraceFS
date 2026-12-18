"""JSON-line snapshot worker for the native C# quick-entry front end."""
from datetime import datetime
import json
from pathlib import Path
import sys
import threading

from tracefs import bundled
from tracefs.maintenance import BUSY
from tracefs.ops import OperationCancelled
from tracefs.snapshot_service import create_snapshot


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
    lines.append(f"新增 {result.get('new_objects', 0)} 个对象 · {_size(result.get('added_bytes', 0))}"
                 f" · 库内共 {result.get('objects', 0)} 个对象")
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


def _emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


def _watch_stdin(cancel):
    try:
        for line in sys.stdin:
            if line.strip().lower() == "cancel":
                cancel.set()
                return
    except Exception:
        pass


def run(source):
    if sys.stdout is None:
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, ValueError):
        pass

    cancel = threading.Event()
    threading.Thread(target=_watch_stdin, args=(cancel,), daemon=True,
                     name="tracefs-worker-cancel").start()

    def progress(stage, message, done=0, total=0):
        _emit({"event": "progress", "stage": stage, "message": message,
               "done": done, "total": total})

    try:
        result = create_snapshot(Path(source), best_effort=True, progress=progress,
                                 cancel=cancel)
    except OperationCancelled as exc:
        text = _error_text(exc)
        _log(f"error={text} source={source}")
        _emit({"event": "error", "message": text, "exit_code": 3,
               "cancelled": True})
        return 3
    except Exception as exc:
        text = _error_text(exc)
        _log(f"error={text} source={source}")
        _emit({"event": "error", "message": text,
               "exit_code": _exit_code(exc), "cancelled": False})
        return _exit_code(exc)
    _log(f"snapshot={result.get('label')} files={result.get('files')} "
         f"skipped={result.get('skipped')} objects={result.get('objects')} "
         f"source={source} repo={result.get('repo','')}")
    _emit({"event": "success",
           "message": f"快照已建立：{result['label']}\n\n{_result_detail(result)}",
           "label": result.get("label", ""), "repo": result.get("repo", "")})
    return 0


def main(source):
    return run(source)
