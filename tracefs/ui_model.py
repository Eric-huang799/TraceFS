"""Repository-scoped operations for the desktop window. No GUI imports."""
from pathlib import Path

from . import catalog, collect, store
from .restore import restore
from .search import search
from .trace import trace


def lookup(repo, text, page=0, limit=50, file=False, live=False):
    query = text.strip()
    path = Path(query[1:-1] if len(query)>1 and query[0]==query[-1]=='"' else query)
    is_file = file or (not store.SHA.fullmatch(query) and path.is_absolute() and path.is_file())
    if is_file and not path.is_file():
        raise ValueError("未找到所选文件")
    hit = None
    with catalog.catalog(repo) as db:
        if is_file or store.SHA.fullmatch(query):
            hit = trace(db, repo, str(path.absolute()) if is_file else query, live)
            total = len(hit["matches"])
            rows = hit["matches"][page*limit:(page+1)*limit]
        else:
            total = search(db, query, count=True)["count"]
            rows = search(db, query, limit=limit, offset=page*limit)["candidates"]
        return dict(rows=rows, total=total, hit=hit, page=page)


def details(repo, digest, live=False):
    with catalog.catalog(repo) as db:
        return trace(db, repo, digest, live)


def recover(repo, item, target, whole=False, preview=True, expected=None,
            progress=None, cancel=None):
    with catalog.catalog(repo) as db:
        db.execute("BEGIN")
        snap = catalog.by_label(db, item["label"])
        bound = catalog.manifest(db, snap["id"], item["path"])
        if (not bound or bound[0]["sha256"] != item["sha256"]
                or snap["root"] != item["root"] or snap["environment"] != item["environment"]):
            raise ValueError("归档已变化，请重新查询")
        return restore(db, repo, item["label"], target, preview,
                       None if whole else item["path"], expected,
                       progress=progress, cancel=cancel)


def recover_snapshot(repo, label, target, preview=True, expected=None, progress=None, cancel=None):
    with catalog.catalog(repo) as db:
        db.execute("BEGIN")
        catalog.by_label(db, label)
        return restore(db, repo, label, target, preview, None, expected,
                       progress=progress, cancel=cancel)


def snapshot(repo, source, label, distro="", only_index=False, best_effort=False,
             progress=None, cancel=None, max_mib=64):
    root = collect.absolute(repo)
    if type(max_mib) is not int or max_mib < 0:
        raise ValueError("单文件归档上限必须是非负整数")
    limit = -1 if only_index else max_mib * store.BLOCK
    if distro:
        from .wsl import capture
        return capture(root, source, label, distro, limit, None,
                       progress=progress, cancel=cancel)
    return catalog.snapshot(root, source, label, "local", limit, best_effort=best_effort,
                            progress=progress, cancel=cancel)
