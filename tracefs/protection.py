"""One explicit local protection pass. Scheduling and authorization stay with the caller."""
from datetime import datetime
import secrets
import sqlite3

from . import catalog, collect, store
from .ops import OperationCancelled
from .snapshot_naming import auto_label


def _directories(repo, source):
    if not str(repo or "").strip() or not str(source or "").strip():
        raise ValueError("请明确指定受保护目录和归档库")
    repo, source = collect.absolute(repo), collect.absolute(source)
    if repo.drive.startswith("\\\\") or source.drive.startswith("\\\\"):
        raise ValueError("自动保护需要本地目录")
    if not source.is_dir():
        raise ValueError("请选择存在的受保护目录")
    collect.separate(repo.resolve(), source.resolve(strict=True))
    for name in ("maintenance.lock", "objects", "catalog.sqlite3",
                 "catalog.sqlite3-wal", "catalog.sqlite3-shm", "catalog.sqlite3-journal"):
        store.reject_links(repo / name)
    # Do not let snapshot housekeeping treat an unrelated folder as a library.
    if repo.exists():
        if not repo.is_dir():
            raise ValueError("归档库必须是目录")
        if (repo / "catalog.sqlite3").is_file():
            with catalog.catalog(repo) as db:
                tables = db.execute("""SELECT count(*) FROM sqlite_master
                    WHERE type='table' AND name IN ('snapshots','versions','contents')""")
                if tables.fetchone()[0] != 3:
                    raise ValueError("请选择有效的 TraceFS 归档库")
        elif any(repo.iterdir()):
            raise ValueError("请选择空目录或已有的 TraceFS 归档库")
    return repo, source


def _same_manifest(db, sid, result):
    """Return a prior label only for an exact, complete, same-source manifest."""
    previous = db.execute("""SELECT id,label FROM snapshots
        WHERE environment=? AND root=? AND id<? ORDER BY id DESC LIMIT 1""",
        (result["environment"], result["root"], sid)).fetchone()
    if previous is None:
        return None
    old = previous["id"]
    if db.execute("SELECT 1 FROM skipped WHERE snapshot=? LIMIT 1", (old,)).fetchone():
        return None
    count = db.execute("SELECT count(*) FROM versions WHERE snapshot=?", (old,)).fetchone()[0]
    if count != result["files"]:
        return None
    # Equal row counts plus a matching path and digest for every entry imply
    # equality. This deliberately ignores timestamps, labels and scan order.
    change = db.execute("""SELECT 1 FROM versions v WHERE v.snapshot=? AND NOT EXISTS (
        SELECT 1 FROM versions p WHERE p.snapshot=? AND p.path=v.path AND p.sha256=v.sha256
    ) LIMIT 1""", (sid, old)).fetchone()
    return previous["label"] if change is None else None


def check_keep(keep):
    if type(keep) is not int or not 0 <= keep <= 10000:
        raise ValueError("保留数量应为 1 至 10000，0 表示不清理")


def _eligible(db, root, source_key):
    # Only snapshots explicitly enrolled at creation can ever expire.
    return db.execute("""SELECT s.id,s.label,p.token FROM protection_versions p
        JOIN snapshots s ON s.id=p.snapshot AND p.label=s.label
        WHERE s.environment='local' AND s.root=? AND p.source_key=?
        AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.snapshot=s.id)
        AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.label=s.label AND o.environment=s.environment)
        ORDER BY s.id DESC""", (root,source_key)).fetchall()


def require_expired(db, repo, snap, *, library, root, source_key, token, newest, keep):
    """Recheck under the same lock and write transaction that will remove the snapshot."""
    check_keep(keep)
    candidates = _eligible(db, root, source_key)
    if (keep and catalog.library_id(db, repo) == library and candidates
            and candidates[0]["token"] == newest and
            any(r["id"] == snap["id"] and r["token"] == token for r in candidates[keep:])):
        return
    raise ValueError("保护范围或快照已变化，已停止清理历史")


def _prune(repo, root, library, newest, source_key, keep, cancel):
    with catalog.catalog(repo) as db:
        old = _eligible(db, root, source_key)[keep:]
    count = 0
    for row in reversed(old):
        if cancel and cancel.is_set():
            raise OperationCancelled()
        guard = dict(library=library, root=root, newest=newest, source_key=source_key,
                     token=row["token"], keep=keep)
        removed = catalog.delete_snapshot(repo, row["label"], cancel=cancel, _retention=guard)
        if removed["failed"]:
            raise ValueError("历史快照记录已清理，部分对象未能回收，请检查归档库")
        count += 1
    return count


def protect_once(repo, source, *, max_mib=64, cancel=None, progress=None, keep=0):
    """Archive this tree if its paths or bytes differ from the latest local snapshot.

    Strict capture aborts on inaccessible or unstable files. A larger size limit
    can promote an index-only object in place without duplicating a snapshot.
    Retention applies only to explicitly enrolled, unpinned protection versions.
    """
    check_keep(keep)
    if type(max_mib) is not int or max_mib < 0:
        raise ValueError("单文件归档上限必须是非负整数（MiB）")

    def stopped():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    stopped()
    repo, source = _directories(repo, source)
    source_id = store.signature(source.stat())[:2]
    now = datetime.now()
    label = auto_label(("自动保护-" + source.name)[:41], now) + f"-{now.microsecond:06d}"
    enrolled = {}

    def finish(db, sid, result):
        # Called while holding both the maintenance lock and the original
        # snapshot transaction. Other readers can never see a duplicate.
        stopped()
        if progress is not None:
            progress("compare", "正在核对上一次保护的文件清单…", 0, 0)
        stopped()
        if cancel is not None:
            db.set_progress_handler(cancel.is_set, 10000)
        try:
            previous = _same_manifest(db, sid, result)
            result["changed"] = previous is None
            if previous is not None:
                if result["new_objects"]:
                    # Keep newly archived bytes and their upgraded contents rows.
                    db.execute("DELETE FROM version_times WHERE snapshot=?", (sid,))
                    db.execute("DELETE FROM versions WHERE snapshot=?", (sid,))
                    db.execute("DELETE FROM snapshots WHERE id=?", (sid,))
                else:
                    db.rollback()
                result["label"] = previous
                result["versions"] -= result["files"]
        except sqlite3.OperationalError:
            stopped()
            raise
        finally:
            db.set_progress_handler(None, 0)
        store.reject_links(source)
        if store.signature(source.stat())[:2] != source_id:
            raise ValueError("受保护的源目录已被替换，请重新选择")
        if (keep and previous is None and result["files"] and max_mib > 0 and not result["index_only"]
                and not db.execute("""SELECT 1 FROM versions v JOIN contents c USING(sha256)
                    WHERE v.snapshot=? AND c.size>? LIMIT 1""", (sid, max_mib * store.BLOCK)).fetchone()):
            db.execute("""CREATE TABLE IF NOT EXISTS protection_versions(
                snapshot INTEGER PRIMARY KEY REFERENCES snapshots(id) ON DELETE CASCADE,
                label TEXT NOT NULL, token TEXT NOT NULL UNIQUE, source_key TEXT NOT NULL)""")
            token = secrets.token_hex(16)
            key = repr(source_id)
            db.execute("INSERT INTO protection_versions VALUES(?,?,?,?)", (sid, label, token, key))
            enrolled.update(newest=token, library=catalog.library_id(db, repo), source_key=key)
        stopped()

    result = catalog.snapshot(repo, source, label, limit=max_mib * store.BLOCK,
                              cancel=cancel, progress=progress, _before_commit=finish)
    result["pruned"] = 0
    # A hash-only or empty pass must never be the reason we discard stored bytes.
    if enrolled and result["files"] and not result["index_only"]:
        stopped()
        result["pruned"] = _prune(repo, result["root"], keep=keep, cancel=cancel, **enrolled)
    return result
