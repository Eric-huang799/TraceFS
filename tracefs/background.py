"""One opt-in, user-session-only worker. No service, startup entry or executable config."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time

from . import store
from .maintenance import BUSY, maintenance
from .protection_timer import ProtectionTimer


def _base(home):
    base = Path(home) / "protection-v1"
    for path in (base, base / "request", base / "worker"):
        store.reject_links(path / "maintenance.lock")
    return base


def _save(path, data):
    store.reject_links(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as out:
        json.dump(data, out, ensure_ascii=False)
        out.flush()
    temp = Path(out.name)
    try:
        for attempt in range(6):
            try:
                temp.replace(path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(.03)
    finally:
        temp.unlink(missing_ok=True)


def _read(path):
    # Windows can briefly deny an open while the worker replaces state.json.
    # Revalidate the path on each attempt. A persistent error must reach the caller.
    for attempt in range(6):
        try:
            return _read_once(path)
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.03)


def _read_once(path):
    store.reject_links(path)
    if not path.is_file():
        return {}
    if path.stat().st_size > 131072:
        raise ValueError("保护状态文件过大")
    data = json.loads(path.read_text("utf8"))
    if not isinstance(data, dict):
        raise ValueError("无法读取保护状态")
    return data


def _running(base):
    try:
        with maintenance(base / "worker"):
            return False
    except ValueError as exc:
        if str(exc) != BUSY:
            raise
        return True


def status(home):
    base = _base(home)
    data = _read(base / "state.json")
    if data.get("active") and not _running(base):
        data.update(active=False, busy=False, message="后台进程已退出", error="保护意外中断，请检查后重新开启")
    return data or dict(active=False, busy=False, error="", message="后台保护未开启")


def stop(home, token):
    base = _base(home)
    with maintenance(base / "request"):
        state = status(home)
        if not state.get("active"):
            return state
        if not token or token != state.get("worker"):
            raise ValueError("后台任务已变化，请重新确认")
        _save(base / "stop.json", {"worker": token})
        return dict(state, message="正在停止后台保护…")


def start(home, repo, source, minutes, max_mib=64, keep=0):
    base = _base(home)
    timer = ProtectionTimer(repo, source, minutes, max_mib, keep)
    initial = timer.status()
    for p in (Path(initial["source"]), Path(initial["repo"])):
        if base.resolve().is_relative_to(p.resolve()) or p.resolve().is_relative_to(base.resolve()):
            raise ValueError("后台保护的工作目录必须独立于源目录和归档库")
    token = secrets.token_hex(16)
    with maintenance(base / "request"):
        if _running(base):
            raise ValueError("已有后台保护任务，请先停止")
        request = dict(repo=initial["repo"], source=initial["source"], minutes=minutes,
                       max_mib=max_mib, keep=keep, binding=timer.binding(), worker=token)
        frozen = getattr(sys, "frozen", False)
        cmd = [sys.executable]
        if not frozen:
            cmd += ["-B", "-m", "winbuild.studio"]
        cmd += ["--protection-worker", token]
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        if frozen and os.name == "nt":
            # The child must unpack independently of the closing one-file launcher.
            env.pop("_MEIPASS2", None)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=flags, env=env,
                                 cwd=None if frozen else Path(__file__).resolve().parents[1])
        try:
            child.stdin.write(json.dumps(dict(request, home=str(Path(home).resolve()))).encode("ascii"))
            child.stdin.close()
            until = time.monotonic() + 25
            while time.monotonic() < until:
                reply = _read(base / "state.json")
                if reply.get("worker") == token:
                    if reply.get("error"):
                        raise ValueError(reply["error"])
                    threading.Thread(target=child.wait, daemon=True).start()
                    return reply
                if child.poll() is not None:
                    break
                time.sleep(.08)
            raise ValueError("后台进程未就绪，请检查程序目录与归档库")
        except BaseException:
            _save(base / "stop.json", {"worker": token})
            raise


def worker(token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        return 2
    import sys
    # A windowed PyInstaller build has sys.stdin=None. Read the inherited pipe directly.
    if sys.stdin is None and os.name == "nt":
        import ctypes
        import msvcrt
        get_handle = ctypes.windll.kernel32.GetStdHandle
        get_handle.restype = ctypes.c_void_p
        pipe = os.fdopen(msvcrt.open_osfhandle(get_handle(-10), os.O_RDONLY | os.O_BINARY), "rb")
    else:
        pipe = sys.stdin.buffer
    request = json.loads(pipe.read(131072))
    if token != request.pop("worker"):
        return 2
    base = _base(request.pop("home"))
    identity = request.pop("binding")
    with maintenance(base / "worker"):
        state = base / "state.json"
        timer = None
        previous = {}
        try:
            timer = ProtectionTimer(**request)
            if identity != timer.binding():
                raise ValueError("源目录或归档库已变化，未启动")
            if _read(base / "stop.json").get("worker") == token:
                return 0
            timer.start()
            while True:
                if _read(base / "stop.json").get("worker") == token:
                    timer.stop()
                current = dict(timer.status(), background=True, worker=token)
                if current != previous:
                    _save(state, current)
                    previous = current
                if not current["active"]:
                    return int(bool(current["error"]))
                time.sleep(.25)
        except Exception as exc:
            _save(state, dict(active=False, busy=False, background=True, worker=token,
                              error=str(exc)[:500], message="后台保护已停止"))
            return 1
        finally:
            if timer:
                timer.close()
