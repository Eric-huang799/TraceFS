"""Only digest matches qualify for content-based attribution."""
from pathlib import Path

from . import store
from .record import sources
from .restore import validate_paths


def candidates(db, name):
    if not name or "/" in name or "\\" in name:
        raise ValueError("请提供单个文件名")
    rows = db.execute("""
        SELECT s.label,s.environment,s.root,v.path,v.sha256
        FROM versions v JOIN snapshots s ON s.id=v.snapshot
        WHERE v.name_key=?
        ORDER BY s.id,v.path
    """, (name.casefold(),))
    return {"candidates": [dict(r) for r in rows]}


def live_state(row):
    if not row["latest"]:
        return "history"
    if row["environment"].startswith("wsl:"):
        return "last_seen"
    root = Path(row["root"])
    path = root / row["path"]
    try:
        validate_paths([row["path"]])
        if not root.is_dir():
            return "unavailable"
        store.reject_links(path)
        if not path.is_file():
            return "absent"
        return "current" if store.sha256(path) == row["sha256"] else "changed"
    except (ValueError, OSError):
        return "unavailable"


def trace(db, repo, query, live=False):
    if store.SHA.fullmatch(query):
        digest = query.lower()
    else:
        file = Path(query)
        if not file.exists() and file.name == query:
            return candidates(db, query)
        if not file.is_file():
            raise ValueError(f"找不到普通文件 {file}")
        digest = store.sha256(file)
    rows = db.execute("""
        SELECT s.label,s.environment,s.root,s.created,v.path,v.sha256,c.size,c.archived,
               s.id=(SELECT max(t.id) FROM snapshots t
                     WHERE t.environment=s.environment AND t.root=s.root) latest
        FROM versions v JOIN snapshots s ON s.id=v.snapshot JOIN contents c USING(sha256)
        WHERE v.sha256=? ORDER BY s.id,v.path
    """, (digest,)).fetchall()
    archive = store.check(repo, digest, rows[0]["archived"]) if rows else "unknown"
    matches = []
    for row in rows:
        item = dict(row)
        item["state"] = live_state(row)
        del item["latest"], item["archived"]
        matches.append(item)
    if live and any(item["state"] == "last_seen" for item in matches):
        from .wsl import verify_live
        verify_live(matches)
    return dict(sha256=digest, archive=archive, matches=matches, runs=sources(db, digest))
