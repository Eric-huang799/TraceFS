"""Read-only integrity checks of the catalog and its referenced objects."""
from contextlib import closing, contextmanager
import sqlite3
import time

from . import collect, maintenance, store
from .ops import OperationCancelled


@contextmanager
def _read_lock(repo):
    """Use the writer's OS lock without creating or appending to its marker."""
    marker = repo / "maintenance.lock"
    store.reject_links(marker)
    if not marker.exists():
        # A legacy library can lack the marker. All writers of objects create
        # it first, so discard the audit if one started during our scan.
        yield
        if marker.exists():
            raise ValueError(maintenance.BUSY)
        return
    if not marker.is_file():
        raise ValueError("归档库维护锁不是普通文件")
    with marker.open("rb") as handle:
        try:
            maintenance._acquire(handle)
        except OSError as exc:
            raise ValueError(maintenance.BUSY) from exc
        try:
            yield
        finally:
            maintenance._release(handle)


@contextmanager
def _reader(repo, cancel):
    file = repo / "catalog.sqlite3"
    wal, shm, journal = (repo / (file.name + s) for s in ("-wal", "-shm", "-journal"))
    for path in (file, wal, shm, journal):
        store.reject_links(path)
        if path.exists() and not path.is_file():
            raise ValueError("归档库的数据库或日志不是普通文件")
    if not file.is_file():
        raise ValueError("找不到归档库，请先创建快照")
    original = store.signature(file.stat())
    # SQLite can create -wal and -shm even for mode=ro. Only use immutable
    # for a quiescent, checkpointed library and invalidate it on any change.
    # Active WALs must be read through SQLite, including uncheckpointed rows.
    quiet = not (wal.exists() or journal.exists() or shm.exists())
    uri = file.as_uri() + "?mode=ro" + ("&immutable=1" if quiet else "")
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        if cancel is not None:
            db.set_progress_handler(cancel.is_set, 10000)
        db.execute("BEGIN")
        yield db
        current = store.signature(file.stat())
        if current[:2] != original[:2] or (quiet and (
                current != original or wal.exists() or journal.exists())):
            raise ValueError("体检期间归档库已变化，请重新检查")


@contextmanager
def read_catalog(repo, cancel=None):
    """Yield a read transaction with a stable, maintenance-protected object set."""
    repo = collect.absolute(repo)
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()
    with _read_lock(repo), _reader(repo, cancel) as db:
        yield db


def check_object(repo, digest, size, archived, *, cancel=None):
    """Check one catalog row and its bytes within an authorized library."""
    if (not isinstance(digest, str) or not store.SHA.fullmatch(digest)
            or archived not in (0, 1) or not isinstance(size, int) or size < 0):
        return "corrupt"
    if not archived:
        return "index_only"
    state = store.check(repo, digest, True, cancel=cancel)
    if state == "verified":
        try:
            if store.object_path(repo, digest).stat().st_size != size:
                return "corrupt"
        except OSError:
            return "unavailable"
    return state


def _check_objects(db, repo, result, progress, cancel, limit):
    result["snapshots"] = db.execute("SELECT count(*) FROM snapshots").fetchone()[0]
    result["versions"] = db.execute("SELECT count(*) FROM versions").fetchone()[0]
    # Stream one row per referenced digest. Retained objects from deleted
    # snapshots and other GC candidates are outside the recovery contract.
    refs = "(SELECT DISTINCT sha256 FROM versions)"
    total = db.execute("SELECT count(*) FROM " + refs).fetchone()[0]
    rows = db.execute("SELECT r.sha256,c.size,c.archived FROM " + refs +
                      " AS r LEFT JOIN contents AS c ON c.sha256=r.sha256")
    last = 0.0
    for n, (digest, size, archived) in enumerate(rows, 1):
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        state = check_object(repo, digest, size, archived, cancel=cancel)
        if archived == 1 and isinstance(size, int) and size >= 0:
            result["archived_bytes"] += size
        result["objects"] = n
        result[state] += 1
        if state not in ("verified", "index_only"):
            result["issue_count"] += 1
            if len(result["issues"]) < limit:
                if not isinstance(digest, str) or not store.SHA.fullmatch(digest):
                    digest = ""
                result["issues"].append(dict(sha256=digest, state=state))
            else:
                result["truncated"] = True
        if progress is not None and (n == total or time.monotonic() - last >= 0.25):
            progress("verify", f"已核对 {n:,} / {total:,} 项内容", n, total)
            last = time.monotonic()


def check_health(repo, *, progress=None, cancel=None, limit=100):
    """Check each referenced digest once. Limit only the sample of problems.

    An index-only entry does not promise recoverable bytes and is not damage.
    Malformed catalogs cannot certify a complete scan. No repair is attempted.
    """
    if type(limit) is not int or not 0 <= limit <= 1000:
        raise ValueError("问题样本上限应为 0 到 1000 之间的整数")
    result = dict(healthy=False, sqlite_ok=False, sqlite_error="", complete=False,
                  snapshots=0, versions=0, objects=0, archived_bytes=0,
                  verified=0, index_only=0, missing=0, corrupt=0, unavailable=0,
                  issue_count=0, issues=[], truncated=False)
    try:
        with read_catalog(repo, cancel) as db:
            repo = collect.absolute(repo)
            if progress is not None:
                progress("sqlite", "正在检查 SQLite 数据库及引用关系…", 0, 0)
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                result["sqlite_error"] = "SQLite 数据库未通过完整性检查"
            elif db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                result["sqlite_error"] = "数据库中存在失效的外键引用"
            else:
                _check_objects(db, repo, result, progress, cancel, limit)
                result["sqlite_ok"] = result["complete"] = True
                result["healthy"] = not result["issue_count"]
    except sqlite3.DatabaseError as exc:
        if cancel is not None and cancel.is_set():
            raise OperationCancelled() from None
        code = getattr(exc, "sqlite_errorname", "SQLite")
        result["sqlite_error"] = f"无法完成归档数据库校验（{code}）"
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()
    return result
