"""Folder-scoped name index. The desktop cache is optional, read-only input."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import time

import connection
from tracefs import search
from tracefs.agent import directory, page

IGNORE = 0x400 | 0x1000 | 0x40000 | 0x400000  # reparse, offline, recall
PAGE_SECONDS = 300
SCHEMA = (
    "CREATE TABLE scope(root TEXT, query TEXT, saved REAL, total INTEGER, skipped INTEGER)",
    "CREATE TABLE dirs(id INTEGER PRIMARY KEY, path TEXT UNIQUE, stamp INTEGER, skipped INTEGER)",
    "CREATE TABLE entries(id INTEGER PRIMARY KEY, parent INTEGER, name TEXT, name_key TEXT, extension TEXT)",
    "CREATE INDEX by_parent ON entries(parent)",
    "CREATE TABLE hits(pos INTEGER PRIMARY KEY, entry INTEGER)",
)


def part_ok(name):
    return (bool(name) and not name.endswith((" ", ".")) and name.casefold() != ".tracefs"
            and not any(c in name for c in ("/", "\\", ":", "\0")))


def compile_query(query):
    for token in search.TOKEN.findall(query):
        field, sep, _ = token.removeprefix("!").replace('"', "").partition(":")
        if sep and field.casefold() not in ("file", "path", "ext"):
            raise ValueError("文件查询支持 file:、path: 和 ext:，快照或运行请使用 archive")
    clauses, params = search.filters(query)
    where = " AND ".join(clauses)
    # Only pay for the directory join and full path when a path filter needs it.
    if "v.path" in where:
        sql = """SELECT v.id FROM (
            SELECT e.id, e.name_key, e.extension,
                   CASE WHEN d.path='' THEN e.name ELSE d.path || '/' || e.name END AS path
            FROM entries e JOIN dirs d ON d.id=e.parent
        ) v CROSS JOIN (SELECT '' AS root) s"""
    else:
        sql = "SELECT v.id FROM entries v"
    if where:
        sql += " WHERE " + where
    return sql + " ORDER BY v.id", params


def listing(path):
    """Keep DirEntry's cached Windows attributes. Never stat/open each file by full path."""
    rows = []
    skipped = 0
    with os.scandir(path) as children:
        for entry in children:
            if entry.name.casefold() == ".tracefs":
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                skipped += 1
                continue
            if info.st_file_attributes & IGNORE or not part_ok(entry.name):
                skipped += 1
            elif stat.S_ISDIR(info.st_mode):
                rows.append((entry.name, True))
            elif stat.S_ISREG(info.st_mode):
                rows.append((entry.name, False))
    return rows, skipped


def file_row(parent, name):
    key = name.casefold()
    stem, dot, ext = key.rpartition(".")
    return parent, name, key, ext if stem and dot else ""


def sync(db, root, seed):
    """Check directory timestamps top down. Only enumerate changed directories."""
    old = {}
    children = {}
    for ident, rel, stamp, skipped in db.execute("SELECT id,path,stamp,skipped FROM dirs"):
        old[rel] = (ident, stamp, skipped)
        if rel:
            parent, _, name = rel.rpartition("/")
            if not part_ok(name):
                raise ValueError("文件索引路径无效，请使用 --refresh")
            children.setdefault(parent, []).append(rel)

    # A grant for a whole drive may include the private Agent state and the
    # index journal itself. Never feed writes to that directory back into sync.
    private = connection.STATE.parent
    excluded = private.relative_to(root).as_posix().casefold() if private.is_relative_to(root) else None
    pending = [] if Path(root).is_relative_to(private) else [""]
    skipped = 0
    changed = False
    while pending:
        rel = pending.pop()
        if excluded is not None and rel.casefold() == excluded:
            continue
        path = os.path.join(root, rel)
        try:
            info = os.lstat(path)
            if info.st_file_attributes & IGNORE or not stat.S_ISDIR(info.st_mode):
                skipped += 1
                continue
            stamp = info.st_mtime_ns
            previous = old.get(rel)
            if previous and previous[1] == stamp and not previous[2]:
                del old[rel]
                pending.extend(children.get(rel, ()))
                continue
            data = seed.read(rel, stamp) if seed else None
            rows, missed = listing(path) if data is None else data
        except OSError:
            skipped += 1
            continue
        changed = True
        skipped += missed
        if previous:
            ident = old.pop(rel)[0]
            db.execute("DELETE FROM entries WHERE parent=?", (ident,))
            db.execute("UPDATE dirs SET stamp=?,skipped=? WHERE id=?", (stamp, missed, ident))
        else:
            ident = db.execute("INSERT INTO dirs(path,stamp,skipped) VALUES(?,?,?)",
                               (rel, stamp, missed)).lastrowid
        prefix = rel + "/" if rel else ""
        rows.sort()
        for name, is_dir in rows:
            if is_dir:
                pending.append(prefix + name)
        db.executemany("INSERT INTO entries(parent,name,name_key,extension) VALUES(?,?,?,?)",
                       (file_row(ident, name) for name, is_dir in rows if not is_dir))
    # Includes all descendants of removed, renamed, inaccessible or linked folders.
    if old:
        ids = [(row[0],) for row in old.values()]
        db.executemany("DELETE FROM entries WHERE parent=?", ids)
        db.executemany("DELETE FROM dirs WHERE id=?", ids)
    return changed or bool(old), skipped


def read_page(db, root, offset, limit, total, skipped):
    """Recheck the selected paths, including every ancestor, before returning live metadata."""
    items = []
    checked = set()
    rows = db.execute("""SELECT d.path,v.name FROM hits h
                         JOIN entries v ON v.id=h.entry JOIN dirs d ON d.id=v.parent
                         WHERE h.pos>? ORDER BY h.pos LIMIT ?""", (offset, limit))
    for rel, name in rows:
        parts = rel.split("/") if rel else []
        if not all(map(part_ok, [*parts, name])):
            return None
        current = root
        try:
            for part in parts:
                current = os.path.join(current, part)
                if current not in checked:
                    info = os.lstat(current)
                    if info.st_file_attributes & IGNORE or not stat.S_ISDIR(info.st_mode):
                        return None
                    checked.add(current)
            info = os.lstat(os.path.join(current, name))
            if info.st_file_attributes & IGNORE or not stat.S_ISREG(info.st_mode):
                return None
        except OSError:
            return None
        items.append(dict(path="/".join([*parts, name]), size=info.st_size,
                          mtime=int(info.st_mtime), folder=False))
    if len(items) != max(0, min(limit, total-offset)):
        return None
    return dict(page(items, total, offset), complete=not skipped, skipped=skipped)


def lookup(db, scope, root, sql, params, query_key, limit, offset, refresh):
    db.execute("PRAGMA trusted_schema=OFF")
    db.create_function("fold_path", 1, str.casefold)
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("PRAGMA user_version").fetchone()[0]:
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("PRAGMA user_version=1")
    info = os.lstat(root)
    if info.st_file_attributes & IGNORE:
        raise ValueError("当前目录不可用于文件检索")
    root_key = hashlib.sha256(f"{root}\0{info.st_dev}\0{info.st_ino}".encode()).hexdigest()
    state = db.execute("SELECT root,query,saved,total,skipped FROM scope").fetchone()
    if refresh or not state or state[0] != root_key:
        for table in ("entries", "dirs", "hits", "scope"):
            db.execute("DELETE FROM " + table)
        state = None
    if state and offset and state[1] == query_key and 0 <= time.time()-state[2] < PAGE_SECONDS:
        cached = read_page(db, root, offset, limit, state[3], state[4])
        if cached is not None:
            return cached
        # A selected file disappeared between pages. Reconcile changed folders
        # before resorting to a full rebuild for a damaged cache.
    if not state and not refresh:
        from desktop_index import DesktopSeed
        with DesktopSeed(scope.home, root) as seed:
            changed, skipped = sync(db, root, seed)
    else:
        changed, skipped = sync(db, root, None)
    if changed or not state or state[1] != query_key:
        db.execute("DELETE FROM hits")
        total = db.execute("INSERT INTO hits(entry) " + sql, params).rowcount
    else:
        total = state[3]
    db.execute("DELETE FROM scope")
    db.execute("INSERT INTO scope VALUES(?,?,?,?,?)",
               (root_key, query_key, time.time(), total, skipped))
    return read_page(db, root, offset, limit, total, skipped)


def search_files(scope, query, limit, offset, refresh=False):
    root = directory(scope.folder)
    sql, params = compile_query(query)
    key = hashlib.sha256(query.encode()).hexdigest()
    path = connection.index_paths()[0]
    for attempt in range(2):
        try:
            with closing(sqlite3.connect(path, timeout=30)) as db, db:
                result = lookup(db, scope, str(root), sql, params, key, limit, offset, refresh)
                if connection.settings().get("folder") != str(root):
                    raise ValueError("授权目录已变化，请重新查询")
                if result is not None:
                    return result
        except sqlite3.DatabaseError as exc:
            if attempt or getattr(exc, "sqlite_errorcode", 0) & 255 not in (
                    sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            connection.clear_file_index()
        refresh = True
    raise ValueError("文件正在变化，请重新查询")
