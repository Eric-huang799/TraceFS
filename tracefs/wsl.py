"""Windows controller. Keep SQLite and permanent objects on Windows."""
from collections import defaultdict
from contextlib import contextmanager
import json
import hashlib
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import threading
import time

from . import catalog, store
from .experiment import attempt
from .maintenance import maintenance
from .ops import OperationCancelled

PROJECT = Path(__file__).resolve().parents[1]
NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def read(stream):
    raw = stream.readline(1024**2)
    try:
        obj = json.loads(raw)
    except (UnicodeError, ValueError):
        raise ValueError("WSL 未返回完整数据，请检查发行版、目录及 Python 3.12") from None
    if not isinstance(obj, dict):
        raise ValueError("WSL 响应格式错误")
    if "error" in obj:
        raise ValueError(obj["error"])
    return obj


def receive_object(repo, stream, size, saved, cancel=None, created=None):
    temp = data = None
    try:
        if saved and size <= store.BLOCK:
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("WSL 对象传输中断")
        elif saved:
            with tempfile.NamedTemporaryFile(dir=repo, delete=False, prefix=store.TEMP_PREFIX) as f:
                temp = Path(f.name)
                remaining = size
                while remaining:
                    if cancel is not None and cancel.is_set():
                        raise OperationCancelled()
                    block = stream.read(min(remaining, store.BLOCK))
                    if not block:
                        raise ValueError("WSL 对象传输中断")
                    f.write(block)
                    remaining -= len(block)
        digest = read(stream).get("sha256", "")
        if not store.SHA.fullmatch(digest):
            raise ValueError("WSL 摘要无效")
        if saved:
            if data is not None and hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("WSL 内容摘要不一致")
            if store.install(repo, temp, digest, data) and created is not None:
                created.add(digest)
        return digest
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def receive(repo, stream, label, env, limit, job, finish, expected_root=None,
            progress=None, cancel=None):
    header = read(stream)
    root = header.get("root", "")
    if not root.startswith("/") or (expected_root and root != expected_root):
        raise ValueError("WSL 根目录与请求不符")
    if job is not None:
        observed = header.get("observation") or {}
        if (observed.get("roles") != job["roles"] or observed.get("run") != job["run"]
                or set(observed.get("after", {})) != set(job["roles"]["outputs"])
                or set(observed.get("before", {})) != {job["roles"]["script"],
                    *job["roles"]["inputs"], *job["roles"]["configs"]}):
            raise ValueError("WSL 运行记录与请求不符")
        job.update(observed)

    def entries(created):
        count = total = 0
        last = 0.0
        while True:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            meta = read(stream)
            if meta.get("done") is True:
                finish()
                return
            name, size, saved = meta.get("path", ""), meta.get("size"), meta.get("saved")
            if (not name or any(p in ("", ".", "..") for p in name.split("/"))
                    or type(size) is not int or size < 0 or saved is not (size <= limit)):
                raise ValueError("WSL 文件条目不合法")
            digest = receive_object(repo, stream, size, saved, cancel=cancel, created=created)
            count += 1
            total += size
            if progress is not None and time.monotonic() - last >= 0.4:
                last = time.monotonic()
                progress("scan", f"已接收 {count} 个文件，{total:,} 字节，当前：{name}", count, 0)
            yield name, digest, size, saved, meta.get("mtime_ns")

    host = header.get("host_path")
    if host:
        if not Path(host).is_absolute() or not Path(host).drive.endswith(":"):
            raise ValueError("WSL 挂载目录映射无效")
        from .collect import separate
        separate(repo.resolve(),Path(host).resolve())
    created = set()
    try:
        return catalog.publish(repo, root, label, env, entries(created), job, host)
    except BaseException:
        for digest in created:
            try:
                path = store.object_path(repo, digest)
                if path.is_file() and not path.is_symlink():
                    path.unlink()
            except OSError:
                pass
        raise


def running():
    try:
        p = subprocess.run(["wsl.exe", "--list", "--running", "--quiet"],
                           capture_output=True, timeout=8, creationflags=NO_CONSOLE)
        if p.returncode == 0:
            text = p.stdout.decode("utf-16le" if b"\x00" in p.stdout else "utf-8", "replace")
            return {line.strip().lstrip("\ufeff") for line in text.splitlines() if line.strip()}
    except (OSError, subprocess.TimeoutExpired):
        pass
    return set()


@contextmanager
def worker(distro, request, cancel=None):
    if not distro.strip() or distro.startswith("-") or any(c in distro for c in "/\\\r\n"):
        raise ValueError("无效的发行版名称")
    cmd = ["wsl.exe", "--distribution", distro, "--cd", str(PROJECT), "--exec",
           "python3", "-B", "-S", "-X", "utf8", "-m", "tracefs.worker"]
    with tempfile.TemporaryFile() as err, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, creationflags=NO_CONSOLE
    ) as p:
        stop = threading.Event()

        def watch():
            while not stop.wait(0.2):
                if p.poll() is not None:
                    return
                if cancel is not None and cancel.is_set():
                    try:
                        p.kill()
                    except OSError:
                        pass
                    return

        watcher = None
        if cancel is not None:
            watcher = threading.Thread(target=watch, daemon=True, name="tracefs-wsl-cancel")
            watcher.start()
        try:
            p.stdin.write(json.dumps(request).encode("ascii") + b"\n")
            p.stdin.close()

            def finish():
                if p.stdout.read(1) or p.wait() != 0:
                    raise ValueError("WSL 采集未正常结束，未提交快照")

            yield p.stdout, finish
        finally:
            stop.set()
            if p.poll() is None:
                p.kill()


def source_path(repo, directory):
    path = PurePosixPath(directory)
    if not path.is_absolute() or ".." in path.parts or str(path) == "/":
        raise ValueError("请指定 WSL 项目的 Linux 绝对路径")
    # Refuse a recursive capture through the default Windows drive mapping.
    if repo.drive and repo.drive.endswith(":"):
        mapped = PurePosixPath("/mnt", repo.drive[0].lower(), *repo.parts[1:])
        key = PurePosixPath(str(path).casefold())
        mapped = PurePosixPath(str(mapped).casefold())
        if key.is_relative_to(mapped) or mapped.is_relative_to(key):
            raise ValueError("归档库和采集目录不能相互包含")
    return path


def capture(repo, directory, label, distro, limit, job, progress=None, cancel=None):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()
    path = source_path(repo, directory)
    env = "wsl:" + distro
    request = dict(action="collect", root=str(path), limit=limit, job=job)
    with maintenance(repo):
        try:
            with attempt(repo, path, label, env, job), \
                    worker(distro, request, cancel=cancel) as (stream, finish):
                return receive(repo, stream, label, env, limit, job, finish, str(path),
                               progress=progress, cancel=cancel)
        except Exception:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            raise


def verify_live(matches):
    groups = defaultdict(list)
    for item in matches:
        if item["state"] == "last_seen":
            groups[item["environment"][4:], item["root"]].append(item)
    online = running()
    for (distro, root), items in groups.items():
        for item in items:
            item["state"] = "unavailable"
        if distro not in online:
            continue
        request = dict(action="verify", root=root, files=[(i["path"], i["sha256"]) for i in items])
        try:
            with worker(distro, request) as (stream, finish):
                states = read(stream)["states"]
                finish()
                for item, state in zip(items, states, strict=True):
                    item["state"] = state
        except (OSError, ValueError, KeyError):
            continue
