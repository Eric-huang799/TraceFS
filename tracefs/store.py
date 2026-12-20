"""Content-addressed objects. SQLite only references verified bytes."""
from contextlib import nullcontext
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import threading

from .ops import OperationCancelled


SHA = re.compile("[0-9a-fA-F]{64}")
BLOCK = 1024 * 1024
NATIVE_MIN = 16 * BLOCK
TEMP_PREFIX = ".tracefs-object-"
OLD_TEMP = re.compile(r"tmp[a-z0-9_]{8}")

if os.name == "nt":
    from ctypes import wintypes
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _move_file = _kernel32.MoveFileExW
    _move_file.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _move_file.restype = wintypes.BOOL
    _create_file = _kernel32.CreateFileW
    _create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                             ctypes.c_void_p]
    _create_file.restype = wintypes.HANDLE
    _flush_file = _kernel32.FlushFileBuffers
    _flush_file.argtypes = [wintypes.HANDLE]
    _flush_file.restype = wintypes.BOOL
    _close_handle = _kernel32.CloseHandle
    _close_handle.argtypes = [wintypes.HANDLE]
    _close_handle.restype = wintypes.BOOL


def _sync_file(path):
    """Flush a private temporary file before it can become a live object."""
    with Path(path).open("r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())


def sync_directory(path):
    """Flush a directory entry (best-effort caller may catch OSError)."""
    path = Path(path)
    if os.name == "nt":
        handle = _create_file(str(path), 0x40000000, 7, None, 3, 0x02000000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not _flush_file(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _close_handle(handle)
    else:
        directory = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def sync_directory_best_effort(path):
    try:
        sync_directory(path)
        return True
    except OSError:
        return False


def sync_before_commit(path):
    """Allow unsupported directory operations, never a real I/O failure."""
    try:
        sync_directory(path)
    except OSError as exc:
        code = getattr(exc, "winerror", None)
        if code is not None:
            # Invalid function, directory access/handle, unsupported, parameter.
            if code not in (1, 5, 6, 50, 87):
                raise
        elif exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise


def _rename(source, target):
    """Publish bytes with a durable rename, not just a page-cache rename."""
    target = Path(target)
    if os.name == "nt":
        if not _move_file(str(source), str(target), 0x1 | 0x8):
            raise OSError(ctypes.get_last_error(), "归档对象持久化替换失败", str(target))
    else:
        os.replace(source, target)


def _replace_durable(source, target):
    _rename(source, target)
    # Make the new object's bucket and, for a newly created bucket, its
    # objects/ parent entry durable as well.  A filesystem that cannot flush
    # directory handles still keeps the file-data guarantee.
    sync_directory_best_effort(target.parent)
    if target.parent.parent != target.parent:
        sync_directory_best_effort(target.parent.parent)


class ArchiveError(ValueError):
    """Destination faults must never be treated as skipped source files."""


class CaptureBatch:
    """A single maintenance-locked local snapshot, never shared across jobs."""

    def __init__(self):
        self.created = set()
        self._guard = threading.Lock()
        self._ready = False
        self._buckets = [threading.Lock() for _ in range(256)]
        self.large = threading.Lock()

    def install(self, repo, temp, digest, data, cancel):
        # Creating different children of a missing objects/ concurrently can
        # race on Windows. Keep this lazy for hash-only snapshots.
        with self._guard:
            if not self._ready:
                objects = repo / "objects"
                reject_links(objects)
                objects.mkdir(exist_ok=True)
                self._ready = True
        # Serialize the existence check, verification and rename for each bucket.
        with self._buckets[int(digest[:2], 16)]:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            added = install(repo, temp, digest, data, cancel=cancel, defer_sync=True)
            if added:
                with self._guard:
                    self.created.add(digest)

    def flush(self, repo, new_buckets, cancel):
        """All captures have completed. Persist children before their parents."""
        dirty = new_buckets | {digest[:2] for digest in self.created}
        if not dirty:
            return
        objects = repo / "objects"
        buckets = [objects / key for key in sorted(dirty)]
        for directory in [*buckets, objects, repo]:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            reject_links(directory)
            sync_before_commit(directory)


def remove_objects(repo, digests):
    """Best-effort removal for objects installed by an aborted transaction."""
    removed = 0
    for digest in digests:
        try:
            path = object_path(Path(repo), digest)
            reject_links(path)
            if path.is_file() and not path.is_symlink():
                path.unlink()
                removed += 1
        except (OSError, ValueError):
            pass
    return removed


def clean_temporary(repo):
    """Remove object staging files left by an interrupted process.

    Callers hold the archive maintenance lock, so no snapshot can be using a
    temporary file in this directory.  The ``tmp????????`` pattern also covers
    staging files written by releases before the explicit prefix was added.
    """
    try:
        with os.scandir(Path(repo)) as entries:
            for entry in entries:
                if not (entry.name.startswith(TEMP_PREFIX) or OLD_TEMP.fullmatch(entry.name)):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        Path(entry.path).unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def reject_links(path: Path):
    """Reject parent links and junctions. Reuse the leaf stat when available."""
    leaf = None
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)):
            raise ValueError(f"路径经过链接或联接点，已拒绝 {part}")
        if part is path:
            leaf = info
    return leaf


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


def try_native(source, src, target, size, cancel, hasher=None):
    """On fallback the stream is rewound. Discard any partial hash as well."""
    if os.name != "nt" or size < NATIVE_MIN:
        return False
    from . import native_copy
    if native_copy.try_copy(source, target, cancel, src=src, hasher=hasher):
        return True
    src.seek(0)
    return False


def stream(src, dest, cancel, hasher=None):
    """Buffered transfer shared by capture, index-only and restore."""
    while block := src.read(BLOCK):
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        if hasher is not None:
            hasher.update(block)
        if dest is not None:
            dest.write(block)


def install(repo, temp, digest, data=None, *, cancel=None, defer_sync=False):
    """Verify bytes before publishing a content object, including incoming WSL files."""
    obj = object_path(repo, digest)
    replace = _rename if defer_sync else _replace_durable
    if temp is not None and sha256(temp, cancel=cancel) != digest:
        raise ValueError(f"临时对象校验失败 {digest}")
    existing = reject_links(obj)
    if existing is not None:
        if not stat.S_ISREG(existing.st_mode) or sha256(obj, cancel=cancel) != digest:
            raise ValueError(f"已有对象损坏 {digest}")
        return False
    obj.parent.mkdir(parents=True, exist_ok=True)
    if temp is not None:
        _sync_file(temp)
        replace(temp, obj)
        return True
    # For small files deduplicate before writing any temporary bytes.
    with tempfile.NamedTemporaryFile(dir=repo, delete=False, prefix=TEMP_PREFIX) as f:
        path = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if sha256(path, cancel=cancel) != digest:
                raise ValueError(f"临时对象校验失败 {digest}")
            replace(path, obj)
        finally:
            f.close()
            path.unlink(missing_ok=True)
    return True


def capture(repo, path, limit, *, timed=False, cancel=None, created=None, batch=None):
    """Read a file once. Files over the limit still enter the hash index."""
    reject_links(path.parent)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"只接受普通文件 {path}")
    # Bound outstanding large temporary files even on many-core machines.
    with batch.large if batch is not None and before.st_size > BLOCK else nullcontext():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        return _capture(repo, path, limit, before, timed, cancel, created, batch)


def _capture(repo, path, limit, before, timed, cancel, created, batch):
    archive = before.st_size <= limit
    temp = data = None
    try:
        with path.open("rb") as src:
            if signature(before) != signature(os.fstat(src.fileno())):
                raise ValueError(f"采集时文件已变化，请重试 {path}")
            if not archive:
                hasher = hashlib.sha256()
                stream(src, None, cancel, hasher)
                digest = hasher.hexdigest()
            elif before.st_size <= BLOCK:
                data = src.read(BLOCK + 1)
                if len(data) != before.st_size:
                    raise ValueError(f"采集时文件已变化，请重试 {path}")
                digest = hashlib.sha256(data).hexdigest()
            else:
                hasher = hashlib.sha256()
                candidate = repo / (TEMP_PREFIX + os.urandom(16).hex())
                try:
                    if try_native(path, src, candidate, before.st_size, cancel, hasher):
                        temp = candidate
                    else:
                        hasher = hashlib.sha256()
                        with tempfile.NamedTemporaryFile(dir=repo, delete=False, prefix=TEMP_PREFIX) as dest:
                            temp = Path(dest.name)
                            stream(src, dest, cancel, hasher)
                except OSError as exc:
                    raise ArchiveError(f"归档传输失败 {exc}") from exc
                digest = hasher.hexdigest()
            if not (signature(before) == signature(os.fstat(src.fileno()))
                    == signature(path.lstat())):
                raise ValueError(f"采集时文件已变化，请重试 {path}")

        if archive:
            if batch is not None:
                try:
                    batch.install(repo, temp, digest, data, cancel)
                except (OSError, ValueError) as exc:
                    raise ArchiveError(f"归档写入或校验失败 {exc}") from exc
            elif install(repo, temp, digest, data, cancel=cancel) and created is not None:
                created.add(digest)
        result = digest, before.st_size, archive
        return (*result, before.st_mtime_ns) if timed else result
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
