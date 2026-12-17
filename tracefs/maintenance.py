"""Exclusive, cross-process lock for operations that create or reclaim objects.

Snapshots, restores, snapshot deletion and garbage collection must not run at
the same time on one archive library: deleting an object while another process
is archiving the same content would leave a snapshot referencing missing bytes.
The lock is an OS byte-range lock on <repo>/maintenance.lock, plus an in-process
guard so two threads in the desktop process cannot bypass the file lock.
"""
from contextlib import contextmanager
import os
import threading
from pathlib import Path

BUSY = "归档库正在进行其它整理操作，请稍后重试"

_BUSY = set()
_GUARD = threading.Lock()

if os.name == "nt":
    import msvcrt

    def _acquire(handle):
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _release(handle):
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _acquire(handle):
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release(handle):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def maintenance(repo):
    repo = Path(repo)
    key = os.path.normcase(str(repo.resolve()))
    with _GUARD:
        if key in _BUSY:
            raise ValueError(BUSY)
        _BUSY.add(key)
    handle = None
    locked = False
    try:
        lockfile = repo / "maintenance.lock"
        lockfile.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lockfile, "a+b")
        try:
            if handle.seek(0, 2) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                _acquire(handle)
                locked = True
            except OSError as exc:
                raise ValueError(BUSY) from exc
            yield
        finally:
            if locked:
                try:
                    handle.seek(0)
                    _release(handle)
                finally:
                    handle.close()
            elif handle is not None:
                handle.close()
    finally:
        with _GUARD:
            _BUSY.discard(key)
