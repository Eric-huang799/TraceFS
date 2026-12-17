"""Content-addressed objects. SQLite only references verified bytes."""
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from .ops import OperationCancelled


SHA = re.compile("[0-9a-fA-F]{64}")
BLOCK = 1024 * 1024


def reject_links(path: Path):
    """Also catch directory junctions on Windows, including parent links."""
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)):
            raise ValueError(f"路径经过链接或联接点，已拒绝 {part}")


def sha256(path, cancel=None):
    with path.open("rb") as src:
        if cancel is None:
            return hashlib.file_digest(src, "sha256").hexdigest()
        digest = hashlib.sha256()
        while block := src.read(BLOCK):
            if cancel.is_set():
                raise OperationCancelled()
            digest.update(block)
        return digest.hexdigest()


def object_path(repo, digest):
    if not SHA.fullmatch(digest):
        raise ValueError("无效的对象摘要")
    return repo / "objects" / digest[:2] / digest[2:]


def check(repo, digest, archived, cancel=None):
    if not archived:
        return "index_only"
    path = object_path(repo, digest)
    try:
        reject_links(path)
        if not stat.S_ISREG(path.stat().st_mode):
            return "corrupt"
        return "verified" if sha256(path, cancel=cancel) == digest else "corrupt"
    except FileNotFoundError:
        return "missing"
    except (ValueError, OSError):
        return "unavailable"


def signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def install(repo, temp, digest, data=None):
    """Verify bytes before publishing a content object, including incoming WSL files."""
    obj = object_path(repo, digest)
    reject_links(obj)
    if temp is not None and sha256(temp) != digest:
        raise ValueError(f"临时对象校验失败 {digest}")
    if obj.exists():
        if not obj.is_file() or sha256(obj) != digest:
            raise ValueError(f"已有对象损坏 {digest}")
        return False
    obj.parent.mkdir(parents=True, exist_ok=True)
    if temp is not None:
        os.replace(temp, obj)
        return True
    # For small files deduplicate before writing any temporary bytes.
    with tempfile.NamedTemporaryFile(dir=repo, delete=False) as f:
        path = Path(f.name)
        try:
            f.write(data)
            f.close()
            if sha256(path) != digest:
                raise ValueError(f"临时对象校验失败 {digest}")
            os.replace(path, obj)
        finally:
            f.close()
            path.unlink(missing_ok=True)
    return True


def capture(repo, path, limit, *, timed=False, cancel=None, created=None):
    """Read a file once. Files over the limit still enter the hash index."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or path.is_symlink():
        raise ValueError(f"只接受普通文件 {path}")
    archive = before.st_size <= limit
    temp = data = None
    try:
        with path.open("rb") as src:
            if not archive:
                hasher = hashlib.sha256()
                while block := src.read(BLOCK):
                    if cancel is not None and cancel.is_set():
                        raise OperationCancelled()
                    hasher.update(block)
                digest = hasher.hexdigest()
            elif before.st_size <= BLOCK:
                data = src.read(BLOCK + 1)
                digest = hashlib.sha256(data).hexdigest()
            else:
                hasher = hashlib.sha256()
                with tempfile.NamedTemporaryFile(dir=repo, delete=False) as dest:
                    temp = Path(dest.name)
                    while block := src.read(BLOCK):
                        if cancel is not None and cancel.is_set():
                            raise OperationCancelled()
                        hasher.update(block)
                        dest.write(block)
                digest = hasher.hexdigest()
            if not (signature(before) == signature(os.fstat(src.fileno()))
                    == signature(path.lstat())):
                raise ValueError(f"采集时文件已变化，请重试 {path}")

        if archive and install(repo, temp, digest, data) and created is not None:
            created.add(digest)
        result=digest, before.st_size, archive
        return (*result,before.st_mtime_ns) if timed else result
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
