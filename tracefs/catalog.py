"""A snapshot becomes visible only when its entire manifest commits."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import PurePosixPath
import sqlite3

from . import collect, store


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
        if create:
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
    collect.separate(repo, root)
    if not root.is_dir() or not label.strip() or not env.strip():
        raise ValueError("请指定存在的源目录、非空标签和环境名")
    root = root.resolve(strict=True)
    collect.separate(repo.resolve(), root)
    if env.casefold().startswith("wsl:"):
        raise ValueError("wsl: 环境由 --wsl 参数指定")
    return root


def snapshot(repo, directory, label, env="local", limit=64 * store.BLOCK, observation=None):
    root = local_root(repo, directory, label, env)
    rows = ((p.relative_to(root).as_posix(), *store.capture(repo, p, limit, timed=True))
            for p in collect.scan(root))
    return publish(repo, str(root), label, env, rows, observation)


def publish(repo, root, label, env, rows, observation=None, host_path=None):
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
            db.execute("""
                INSERT INTO contents VALUES(?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET archived=max(archived,excluded.archived)
            """, (digest, size, saved))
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
        result = dict(label=label, files=count, index_only=index_only, versions=versions,
                      new_objects=objects-prior_count, added_bytes=stored-prior_size,
                      objects=objects, environment=env, root=str(root))
        if observation is not None:
            result.update(bind(db, sid, label, observation))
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
