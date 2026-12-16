"""WSL process. One JSON request, then framed metadata and optional raw bytes."""
import hashlib
import json
import os
from pathlib import PurePosixPath
import stat
import subprocess
import sys

from . import collect, store
from .experiment import execute_python, observe


def send(**items):
    sys.stdout.buffer.write(json.dumps(items, ensure_ascii=True).encode("ascii") + b"\n")


def emit_file(root, path, limit):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"非普通文件 {path}")
    size = before.st_size
    saved = size <= limit
    send(path=path.relative_to(root).as_posix(), size=size, saved=saved,mtime_ns=before.st_mtime_ns)
    with path.open("rb") as source:
        hasher = hashlib.sha256()
        remaining = size
        while remaining:
            block = source.read(min(store.BLOCK, remaining))
            if not block:
                raise ValueError(f"读取期间文件缩短 {path}")
            hasher.update(block)
            if saved:
                sys.stdout.buffer.write(block)
            remaining -= len(block)
        if not (store.signature(before) == store.signature(os.fstat(source.fileno()))
                == store.signature(path.lstat())):
            raise ValueError(f"采集期间文件变化 {path}")
    send(sha256=hasher.hexdigest())


def live(root, name, expected):
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        return "unavailable"
    path = root / name
    try:
        store.reject_links(path)
        if not path.is_file():
            return "absent"
        return "current" if store.sha256(path) == expected else "changed"
    except (OSError, ValueError):
        return "unavailable"


def mapped_root(root):
    if sys.platform != "linux":
        return None
    try:
        def convert(flag, path):
            return subprocess.check_output(["/usr/bin/wslpath",flag,str(path)],
                                           stderr=subprocess.DEVNULL,timeout=5).decode().rstrip("\n")
        host = convert("-w", root)
        if len(host)>2 and host[1:3]==":\\" and convert("-u",host)==str(root):
            return host
    except (OSError,subprocess.SubprocessError,UnicodeError):
        pass
    return None


def main():
    request = json.loads(sys.stdin.buffer.readline())
    root = collect.absolute(request["root"])
    if not root.is_dir():
        raise ValueError(f"无法访问目录 {root}")
    if request["action"] == "verify":
        send(states=[live(root, *pair) for pair in request["files"]])
        return
    job = request["job"]
    if job:
        with observe(root, job):
            execute_python(root, job)
    send(root=str(root), observation=job, host_path=mapped_root(root))
    for path in collect.scan(root):
        emit_file(root, path, request["limit"])
    send(done=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        send(error=str(exc))
        raise SystemExit(1)
