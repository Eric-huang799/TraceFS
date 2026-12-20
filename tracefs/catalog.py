"""A snapshot becomes visible only when its entire manifest commits."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
from itertools import chain, islice
import os
from pathlib import Path, PurePosixPath
import sqlite3
import time

from . import collect, store
from .maintenance import maintenance
from .ops import OperationCancelled


SCHEMA = """
CREATE TABLE IF NOT EXISTS library_info(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), identity TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mounted_sources(
    snapshot INTEGER PRIMARY KEY REFERENCES snapshots(id), host_path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS output_evidence(
    run_id INTEGER REFERENCES runs(id), path TEXT, change_kind TEXT NOT NULL,
    PRIMARY KEY(run_id,path)
);
CREATE TABLE IF NOT EXISTS snapshots(
    id INTEGER PRIMARY KEY,
    label TEXT UNIQUE NOT NULL,
    environment TEXT NOT NULL,
    root TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_root ON snapshots(environment,root,id);
CREATE TABLE IF NOT EXISTS contents(
    sha256 TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    archived INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS versions(
    snapshot INTEGER NOT NULL REFERENCES snapshots(id),
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL REFERENCES contents(sha256),
    name_key TEXT NOT NULL,
    extension TEXT NOT NULL,
    PRIMARY KEY(snapshot,path)
);
CREATE INDEX IF NOT EXISTS by_content ON versions(sha256);
CREATE INDEX IF NOT EXISTS by_extension ON versions(extension,snapshot);
CREATE INDEX IF NOT EXISTS by_name ON versions(name_key,snapshot);
CREATE TABLE IF NOT EXISTS version_times(
    snapshot INTEGER NOT NULL, path TEXT NOT NULL, mtime_ns INTEGER NOT NULL,
    PRIMARY KEY(snapshot,path),
    FOREIGN KEY(snapshot,path) REFERENCES versions(snapshot,path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY,
    snapshot INTEGER NOT NULL REFERENCES snapshots(id),
    environment TEXT NOT NULL,
    run TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('success','failed')),
    UNIQUE(environment, run),
    UNIQUE(id, snapshot)
);
CREATE INDEX IF NOT EXISTS by_run ON runs(run,status);
CREATE TABLE IF NOT EXISTS run_files(
    run_id INTEGER NOT NULL,
    snapshot INTEGER NOT NULL,
    path TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('script','input','config','output')),
    PRIMARY KEY(run_id, path, role),
    FOREIGN KEY(run_id, snapshot) REFERENCES runs(id, snapshot),
    FOREIGN KEY(snapshot, path) REFERENCES versions(snapshot, path)
);
CREATE INDEX IF NOT EXISTS by_version ON run_files(snapshot,path,role);
CREATE TABLE IF NOT EXISTS observations(
    id INTEGER PRIMARY KEY,
    run_id INTEGER UNIQUE REFERENCES runs(id),
    environment TEXT NOT NULL, root TEXT NOT NULL, label TEXT NOT NULL, run TEXT NOT NULL,
    started TEXT NOT NULL, finished TEXT NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS skipped(
    snapshot INTEGER NOT NULL REFERENCES snapshots(id),
    path TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(snapshot, path)
);
"""


def library_id(con,repo):
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='library_info' AND type='table'").fetchone():
        row=con.execute("SELECT identity FROM library_info WHERE singleton=1").fetchone()
        if row:
            return row[0]
    # Old libraries have no UUID. Preserve this key on their first schema upgrade.
    st=(repo/"catalog.sqlite3").stat()
    return f"legacy-{st.st_dev}-{st.st_ino}"


@contextmanager
def catalog(repo, create=False):
    db = repo / "catalog.sqlite3"
    store.reject_links(db)
    if create:
        repo.mkdir(parents=True, exist_ok=True)
    elif not db.is_file():
        raise ValueError(f"找不到归档库，请先创建快照 {repo}")
    con = sqlite3.connect(db)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        # A committed snapshot must survive power loss, not just a process exit.
        con.execute("PRAGMA synchronous=FULL")
        if create:
            # WAL lets other processes keep reading while a long snapshot writer
            # holds its transaction (the maintenance lock still excludes writers).
            try:
                con.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            con.executescript(SCHEMA)
            if not con.execute("SELECT 1 FROM library_info WHERE singleton=1").fetchone():
                if con.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone():
                    con.execute("INSERT OR IGNORE INTO library_info VALUES(1,?)",(library_id(con,repo),))
                else:
                    con.execute("INSERT OR IGNORE INTO library_info VALUES(1,lower(hex(randomblob(16))))")
                con.commit()
        with con:
            yield con
    finally:
        con.close()


def local_root(repo, directory, label, env):
    root = collect.absolute(directory)
    if root.is_relative_to(Path(repo).resolve()):
        raise ValueError("工作目录不能位于归档库内")
    if not root.is_dir() or not label.strip() or not env.strip():
        raise ValueError("请指定存在的源目录、非空标签和环境名")
    root = root.resolve(strict=True)
    if root.is_relative_to(Path(repo).resolve()):
        raise ValueError("工作目录不能位于归档库内")
    if env.casefold().startswith("wsl:"):
        raise ValueError("wsl: 环境由 --wsl 参数指定")
    return root


def _snapshot_workers():
    from . import edition
    tier = edition.current()["tier"]
    ceiling = {"Locrian": 1, "Dorian": 2, "Ionian": 3, "Lydian": 4,
               "Development": 4}.get(tier, 1)
    return min(ceiling, os.cpu_count() or 1)


def _pending_captures(paths, capture, executor, workers):
    """Keep a bounded window and consume results in scan order (Python 3.12)."""
    if executor is None:
        for path in paths:
            yield path, None
        return
    pending = deque()
    for path in paths:
        pending.append((path, executor.submit(capture, path)))
        if len(pending) >= workers * 2:
            yield pending.popleft()
    yield from pending


def snapshot(repo, directory, label, env="local", limit=64 * store.BLOCK, observation=None,
             best_effort=False, progress=None, cancel=None, *, _before_commit=None):
    root = local_root(repo, directory, label, env)
    repo_path = Path(repo).resolve()
    excluded = (repo_path,) if repo_path.is_relative_to(root) else ()
    skipped = []
    batch = store.CaptureBatch()
    new_buckets = set()
    done = {"files": 0, "bytes": 0, "last": 0.0}

    def report(force=False):
        if progress is None:
            return
        now = time.monotonic()
        if force or now - done["last"] >= 0.4:
            done["last"] = now
            progress("scan", f"已处理 {done['files']} 个文件，{done['bytes']:,} 字节，"
                             f"跳过 {len(skipped)} 项", done["files"], 0)

    def capture(path):
        return store.capture(repo, path, limit, timed=True, cancel=cancel, batch=batch)

    def process(paths, executor, workers):
        for path, future in _pending_captures(paths, capture, executor, workers):
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            try:
                result = future.result() if future is not None else capture(path)
                item = (path.relative_to(root).as_posix(), *result)
            except (OSError, ValueError) as exc:
                if not best_effort or isinstance(exc, store.ArchiveError):
                    raise
                name = path.relative_to(root).as_posix()
                skipped.append((name, ("无法归档：" + str(exc))[:240]))
                report()
                continue
            done["files"] += 1
            done["bytes"] += item[2]
            yield item
            report()

    def rows():
        if progress is not None:
            progress("scan", "正在扫描目录…", 0, 0)
        paths = iter(collect.scan(root, best_effort=best_effort, exclude=excluded,
                                  skipped=skipped, cancel=cancel))
        first = list(islice(paths, 2))
        workers = _snapshot_workers() if len(first) == 2 else 1
        pool = ThreadPoolExecutor(workers, thread_name_prefix="tracefs") if workers > 1 else None
        try:
            yield from process(chain(first, paths), pool, workers)
        finally:
            # Stop workers before the directory barrier or any rollback, even
            # if an SQL error interrupts a partially consumed generator.
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
        batch.flush(repo, new_buckets, cancel)
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    def finish(db, sid, result):
        if _before_commit is not None:
            _before_commit(db, sid, result)
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    with maintenance(repo):
        store.clean_temporary(repo)
        try:
            with closing(rows()) as entries:
                return publish(repo, str(root), label, env, entries, observation, skipped=skipped,
                               _before_commit=finish, _new_buckets=new_buckets)
        except BaseException:
            # The catalog transaction rolled back.  Remove the objects this
            # cancelled/failed snapshot installed so it does not grow the
            # library silently.  The maintenance lock excludes other writers.
            store.remove_objects(repo, batch.created)
            raise


def publish(repo, root, label, env, rows, observation=None, host_path=None, skipped=None,
            *, _before_commit=None, _new_buckets=None):
    """Consume the complete local or remote stream within one catalog transaction."""
    from .record import bind
    with catalog(repo, create=True) as db:
        if db.execute("SELECT 1 FROM snapshots WHERE label=?", (label,)).fetchone():
            raise ValueError(f"快照名已存在 {label}")
        sid = db.execute(
            "INSERT INTO snapshots(label,environment,root,created) VALUES(?,?,?,?)",
            (label, env, str(root), datetime.now(timezone.utc).isoformat(timespec="seconds"))
        ).lastrowid
        if host_path:
            db.execute("INSERT INTO mounted_sources VALUES(?,?)", (sid, host_path))
        totals = "SELECT count(*),coalesce(sum(size),0) FROM contents WHERE archived=1"
        prior_count, prior_size = db.execute(totals).fetchone()
        count = 0
        for entry in rows:
            name, digest, size, saved = entry[:4]
            mtime_ns = entry[4] if len(entry)==5 else None
            path = PurePosixPath(name)
            changed = db.execute("""
                INSERT INTO contents VALUES(?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET archived=excluded.archived
                WHERE contents.archived < excluded.archived
            """, (digest, size, saved))
            # Include first references to orphan objects from an interrupted
            # snapshot, even when no file had to be written during this retry.
            if _new_buckets is not None and saved and changed.rowcount:
                _new_buckets.add(digest[:2])
            db.execute("INSERT INTO versions VALUES(?,?,?,?,?)",
                       (sid, name, digest,
                        path.name.casefold(), path.suffix[1:].casefold()))
            if type(mtime_ns) is int and -(1<<63)<=mtime_ns<(1<<63):
                db.execute("INSERT INTO version_times VALUES(?,?,?)",(sid,name,mtime_ns))
            count += 1
        index_only = db.execute("""SELECT count(*) FROM versions JOIN contents USING(sha256)
                                   WHERE snapshot=? AND archived=0""", (sid,)).fetchone()[0]
        versions = db.execute("SELECT count(*) FROM versions").fetchone()[0]
        objects, stored = db.execute(totals).fetchone()
        for name, reason in skipped or ():
            db.execute("INSERT OR REPLACE INTO skipped VALUES(?,?,?)", (sid, name, reason))
        sample = [dict(path=row["path"], reason=row["reason"]) for row in db.execute(
            "SELECT path,reason FROM skipped WHERE snapshot=? ORDER BY path LIMIT 20", (sid,))]
        result = dict(label=label, files=count, index_only=index_only, versions=versions,
                      new_objects=objects-prior_count, added_bytes=stored-prior_size,
                      objects=objects, environment=env, root=str(root),
                      skipped=len(skipped) if skipped else 0,
                      skipped_sample=sample)
        if observation is not None:
            result.update(bind(db, sid, label, observation))
        if _before_commit is not None:
            _before_commit(db, sid, result)
        return result


def snapshots(db):
    rows = db.execute("""
        SELECT s.label,s.environment,s.root,s.created,count(v.path) files
        FROM snapshots s LEFT JOIN versions v ON s.id=v.snapshot
        GROUP BY s.id ORDER BY s.id
    """)
    return {"snapshots": [dict(row) for row in rows]}


def by_label(db, label):
    row = db.execute("SELECT * FROM snapshots WHERE label=?", (label,)).fetchone()
    if not row:
        raise ValueError(f"快照不存在 {label}")
    return row


def manifest(db, sid, file=None):
    query = """
        SELECT path,sha256,size,archived FROM versions JOIN contents USING(sha256)
        WHERE snapshot=?"""
    if file is not None:
        return db.execute(query + " AND path=?", (sid, file)).fetchall()
    return db.execute(query + " ORDER BY path", (sid,)).fetchall()


def _has_table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                           (name,)).fetchone())


def _exclusive_contents(db, sid):
    return db.execute("""SELECT c.sha256,c.size,c.archived FROM contents c
        WHERE c.sha256 IN (SELECT sha256 FROM versions WHERE snapshot=?)
          AND NOT EXISTS (SELECT 1 FROM versions v WHERE v.sha256=c.sha256 AND v.snapshot<>?)""",
                      (sid, sid)).fetchall()


def snapshot_info(db, label):
    snap = by_label(db, label)
    sid = snap["id"]
    files = db.execute("SELECT count(*) FROM versions WHERE snapshot=?", (sid,)).fetchone()[0]
    unique = db.execute("SELECT count(DISTINCT sha256) FROM versions WHERE snapshot=?",
                        (sid,)).fetchone()[0]
    archived = db.execute("""SELECT count(*) FROM versions v JOIN contents c ON c.sha256=v.sha256
                             WHERE v.snapshot=? AND c.archived=1""", (sid,)).fetchone()[0]
    total = db.execute("""SELECT coalesce(sum(c.size),0) FROM contents c WHERE c.archived=1
                          AND c.sha256 IN (SELECT sha256 FROM versions WHERE snapshot=?)""",
                       (sid,)).fetchone()[0]
    reclaimable = db.execute("""SELECT coalesce(sum(c.size),0) FROM contents c WHERE c.archived=1
        AND c.sha256 IN (SELECT sha256 FROM versions WHERE snapshot=?)
        AND NOT EXISTS (SELECT 1 FROM versions v WHERE v.sha256=c.sha256 AND v.snapshot<>?)""",
                             (sid, sid)).fetchone()[0]
    runs = db.execute("SELECT count(*) FROM runs WHERE snapshot=?", (sid,)).fetchone()[0]
    skipped, sample = 0, []
    if _has_table(db, "skipped"):
        skipped = db.execute("SELECT count(*) FROM skipped WHERE snapshot=?", (sid,)).fetchone()[0]
        sample = [dict(row) for row in db.execute(
            "SELECT path,reason FROM skipped WHERE snapshot=? ORDER BY path LIMIT 20", (sid,))]
    return dict(label=snap["label"], environment=snap["environment"], root=snap["root"],
                created=snap["created"], files=files, unique=unique, archived=archived,
                index_only=files-archived, bytes=total, reclaimable=reclaimable,
                shared=total-reclaimable, runs=runs, skipped=skipped, skipped_sample=sample)


def rename_snapshot(db, label, new_label, *, repo=None):
    if repo is None:
        row = db.execute("PRAGMA database_list").fetchone()
        path = row[2] if row else ""
        if path:
            repo = Path(path).resolve().parent
    with (maintenance(repo) if repo is not None else nullcontext()):
        return _rename_snapshot(db, label, new_label)


def _rename_snapshot(db, label, new_label):
    new_label = new_label.strip()
    if not new_label:
        raise ValueError("请填写非空的快照名称")
    snap = by_label(db, label)
    if new_label == snap["label"]:
        return dict(previous=label, label=label, renamed=False)
    if db.execute("SELECT 1 FROM snapshots WHERE label=?", (new_label,)).fetchone():
        raise ValueError(f"快照名已存在 {new_label}")
    db.execute("UPDATE snapshots SET label=? WHERE id=?", (new_label, snap["id"]))
    # Renaming an automatic snapshot pins it, even if its old name is reused.
    if _has_table(db, "protection_versions"):
        db.execute("DELETE FROM protection_versions WHERE snapshot=?", (snap["id"],))
    if _has_table(db, "observations"):
        db.execute("UPDATE observations SET label=? WHERE run_id IN (SELECT id FROM runs WHERE snapshot=?)",
                   (new_label, snap["id"]))
        db.execute("UPDATE observations SET label=? WHERE run_id IS NULL AND label=? AND environment=?",
                   (new_label, snap["label"], snap["environment"]))
    return dict(previous=label, label=new_label, renamed=True)


def _vacuum(path):
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("VACUUM")
    finally:
        connection.close()


def deletion_confirmation(db, repo, info, *, cancel=None):
    """Bind a desktop confirmation to this database, snapshot, and manifest.

    SQLite can reuse rowids after deletion, and creation times have second
    resolution. Compare the indexed content as well, without reading objects.
    """
    sid = by_label(db, info["label"])["id"]
    identity = store.signature((repo / "catalog.sqlite3").stat())[:2]
    check = hashlib.sha256(repr((library_id(db, repo), identity, sid, info)).encode())
    for row in db.execute("SELECT path,sha256 FROM versions WHERE snapshot=? ORDER BY path", (sid,)):
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        check.update(row["path"].encode() + b"\0" + row["sha256"].encode())
    return check.hexdigest()


def delete_snapshot(repo, label, *, dry_run=False, keep_objects=False, vacuum=False,
                    progress=None, cancel=None, confirmation=None, _retention=None):
    repo = Path(repo)

    def stopped():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    stopped()
    with maintenance(repo):
        exclusive = []
        with catalog(repo) as db:
            db.execute("BEGIN IMMEDIATE")
            snap = by_label(db, label)
            sid = snap["id"]
            if _retention is not None:
                from .protection import require_expired
                require_expired(db, repo, snap, **_retention)
            info = snapshot_info(db, label)
            if confirmation is not None and confirmation != deletion_confirmation(db, repo, info, cancel=cancel):
                raise ValueError("归档库或快照已变化，未删除。请重新确认要删除的快照。")
            exclusive = _exclusive_contents(db, sid)
            planned = sum(row["size"] for row in exclusive if row["archived"])
            if dry_run:
                return dict(label=label, deleted=False, snapshot_removed=False, needs_gc=False,
                            dry_run=True, files=info["files"],
                            unique=info["unique"], reclaimable=info["reclaimable"], planned=planned,
                            objects=len([row for row in exclusive if row["archived"]]),
                            keep_objects=keep_objects, info=info)
            stopped()
            store.clean_temporary(repo)
            if progress is not None:
                progress("database", "正在删除快照记录…", 0, 0)
            if _has_table(db, "output_evidence"):
                db.execute("DELETE FROM output_evidence WHERE run_id IN "
                           "(SELECT id FROM runs WHERE snapshot=?)", (sid,))
            if _has_table(db, "observations"):
                db.execute("DELETE FROM observations WHERE run_id IN "
                           "(SELECT id FROM runs WHERE snapshot=?)", (sid,))
                db.execute("DELETE FROM observations WHERE run_id IS NULL AND label=? AND environment=?",
                           (snap["label"], snap["environment"]))
            for table, column in (("run_files", "snapshot"), ("runs", "snapshot"),
                                  ("version_times", "snapshot"), ("versions", "snapshot"),
                                  ("mounted_sources", "snapshot"), ("skipped", "snapshot")):
                if _has_table(db, table):
                    db.execute(f"DELETE FROM {table} WHERE {column}=?", (sid,))
            if not keep_objects and exclusive:
                db.executemany("DELETE FROM contents WHERE sha256=?",
                               [(row["sha256"],) for row in exclusive])
            stopped()
            db.execute("DELETE FROM snapshots WHERE id=?", (sid,))
        removed, failed = [], []
        objects = [row for row in exclusive if row["archived"]] if not keep_objects else []
        cancelled = False
        for index, row in enumerate(objects, 1):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if progress is not None:
                progress("objects", f"正在删除归档对象 {index}/{len(objects)}", index, len(objects))
            path = store.object_path(repo, row["sha256"])
            try:
                store.reject_links(path)
                if path.is_file():
                    path.unlink()
                    removed.append(row["sha256"])
            except (OSError, ValueError) as exc:
                failed.append(dict(sha256=row["sha256"], error=str(exc)))
        removed_set = set(removed)
        freed = sum(row["size"] for row in exclusive if row["sha256"] in removed_set)
        result = dict(label=label, deleted=not cancelled, snapshot_removed=True,
                      needs_gc=cancelled, dry_run=False, files=info["files"],
                      unique=info["unique"], reclaimable=info["reclaimable"], freed=freed,
                      objects=len(removed), failed=failed, keep_objects=keep_objects, info=info,
                      cancelled=cancelled)
        if cancelled:
            raise OperationCancelled(result)
        if vacuum:
            if progress is not None:
                progress("vacuum", "正在压缩数据库…", 0, 0)
            try:
                _vacuum(repo / "catalog.sqlite3")
            except sqlite3.Error as exc:
                result["vacuum_error"] = str(exc)[:200]
        return result


def _object_files(repo, cancel=None):
    root = Path(repo) / "objects"
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return
    with os.scandir(root) as buckets:
        for bucket in buckets:
            if bucket.is_symlink() or (getattr(bucket, "is_junction", None) and bucket.is_junction()):
                continue
            if not bucket.is_dir(follow_symlinks=False):
                continue
            with os.scandir(bucket.path) as files:
                for entry in files:
                    if cancel is not None and cancel.is_set():
                        raise OperationCancelled()
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        continue
                    digest = bucket.name + entry.name
                    if store.SHA.fullmatch(digest):
                        yield digest, Path(entry.path), entry.stat(follow_symlinks=False).st_size


def gc(repo, *, dry_run=False, progress=None, cancel=None):
    repo = Path(repo)

    def stopped():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    stopped()
    with maintenance(repo):
        if not dry_run:
            store.clean_temporary(repo)
        if progress is not None:
            progress("scan", "正在检查归档库…", 0, 0)
        with catalog(repo) as db:
            contents = {row["sha256"]: dict(size=row["size"], archived=row["archived"])
                        for row in db.execute("SELECT sha256,size,archived FROM contents")}
            orphans = [dict(row) for row in db.execute("""SELECT c.sha256,c.size,c.archived FROM contents c
                WHERE NOT EXISTS (SELECT 1 FROM versions v WHERE v.sha256=c.sha256)""")]
        orphan_shas = {row["sha256"] for row in orphans}
        delete_files = {}
        scanned = 0
        last = 0.0
        for digest, path, size in _object_files(repo, cancel=cancel):
            scanned += 1
            if progress is not None and time.monotonic() - last >= 0.4:
                last = time.monotonic()
                progress("scan", f"正在检查对象文件，已扫描 {scanned} 个…", scanned, 0)
            meta = contents.get(digest)
            if meta is None or meta["archived"] != 1 or digest in orphan_shas:
                delete_files[digest] = (path, size)
        for row in orphans:
            stopped()
            if row["archived"]:
                path = store.object_path(repo, row["sha256"])
                if path.is_file():
                    delete_files.setdefault(row["sha256"], (path, row["size"]))
        missing = []
        for index, (sha, meta) in enumerate(contents.items(), 1):
            if index % 500 == 0:
                stopped()
            if meta["archived"] and sha not in orphan_shas \
                    and not store.object_path(repo, sha).is_file():
                missing.append(sha)
        planned = sum(size for _, size in delete_files.values())
        if dry_run:
            return dict(dry_run=True, contents=len(orphans), objects=len(delete_files),
                        bytes=planned, missing=len(missing), missing_sample=missing[:10],
                        removed=0, removed_bytes=0, failed=[], cancelled=False)
        stopped()
        if orphans:
            with catalog(repo) as db:
                db.executemany("DELETE FROM contents WHERE sha256=?",
                               [(row["sha256"],) for row in orphans])
        removed, failed = [], []
        cancelled = False
        total = len(delete_files)
        for index, (digest, (path, size)) in enumerate(delete_files.items(), 1):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if progress is not None:
                progress("objects", f"正在删除归档对象 {index}/{total}", index, total)
            try:
                store.reject_links(path)
                if path.is_file():
                    path.unlink()
                    removed.append(size)
            except (OSError, ValueError) as exc:
                failed.append(dict(sha256=digest, error=str(exc)))
        result = dict(dry_run=False, contents=len(orphans), objects=len(delete_files),
                      bytes=planned, missing=len(missing), missing_sample=missing[:10],
                      removed=len(removed), removed_bytes=sum(removed), failed=failed,
                      cancelled=cancelled)
        if cancelled:
            raise OperationCancelled(result)
        return result
