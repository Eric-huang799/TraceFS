"""One-shot JSON tools over the installed TraceFS Python core. Python 3.12+, Windows."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import connection


def files(scope, query, limit, offset):
    """Use TraceFS's query compiler on bounded, in-memory batches of local metadata."""
    from tracefs import search
    from tracefs.agent import directory, page
    root = directory(scope.folder)
    for token in search.TOKEN.findall(query):
        field, sep, _ = token.removeprefix("!").replace('"', "").partition(":")
        if sep and field.casefold() not in ("file", "path", "ext"):
            raise ValueError("文件查询支持 file:、path: 和 ext:，快照或运行请使用 archive")
    clauses, params = search.filters(query)
    sql = "SELECT v.path,v.size,v.mtime FROM entries v CROSS JOIN (SELECT '' AS root) s"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY v.rowid"
    matches, total, skipped = [], 0, 0
    todo = [root]
    ignore = 0x400 | 0x1000 | 0x40000 | 0x400000  # reparse / offline / recall on access
    with closing(sqlite3.connect(":memory:")) as db:
        db.create_function("fold_path", 1, str.casefold)
        db.execute("CREATE TABLE entries(path,name_key,extension,size,mtime)")

        def consume(batch):
            nonlocal total
            db.executemany("INSERT INTO entries VALUES(?,?,?,?,?)", batch)
            for path, size, mtime in db.execute(sql, params):
                if offset <= total < offset + limit:
                    matches.append(dict(path=path, size=size, mtime=mtime, folder=False))
                total += 1
            db.execute("DELETE FROM entries")
            batch.clear()

        batch = []
        while todo:
            current = todo.pop()
            try:
                if current.lstat().st_file_attributes & ignore:
                    skipped += 1
                    continue
                with os.scandir(current) as entries:
                    children = sorted(entries, key=lambda e: e.name)
            except OSError:
                skipped += 1
                continue
            for entry in children:
                if entry.name.casefold() == ".tracefs":
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    skipped += 1
                    continue
                if info.st_file_attributes & ignore:
                    skipped += 1
                    continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    todo.append(path)
                elif stat.S_ISREG(info.st_mode):
                    batch.append((path.relative_to(root).as_posix(), entry.name.casefold(),
                                  path.suffix[1:].casefold(), info.st_size, int(info.st_mtime)))
                    if len(batch) == 512:
                        consume(batch)
        consume(batch)
    return dict(page(matches, total, offset), complete=not skipped, skipped=skipped)


def command():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("setup", help="Connect approved roots to this Skill installation")
    for name in ("core", "folder", "gallery", "repo", "models"):
        setup.add_argument("--" + name, type=Path)
    setup.add_argument("--replace", action="store_true")
    sub.add_parser("status")
    sub.add_parser("disconnect", help="Remove only this Skill's saved directory grants")
    for name in ("files", "images", "archive", "trace"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--offset", type=int, default=0)
        if name == "images":
            cmd.add_argument("query", nargs="?", default="")
            cmd.add_argument("--reference", default="")
        else:
            cmd.add_argument("query", metavar="SHA256" if name == "trace" else "QUERY")
            cmd.add_argument("--limit", type=int, default=12)
        if name == "archive":
            cmd.add_argument("--latest", action="store_true")
    return parser.parse_args()


def main(args):
    if os.name != "nt" or sys.version_info < (3, 12):
        raise ValueError("需要 Windows 本机 Python 3.12 或更高版本")
    if args.action == "disconnect":
        connection.CONFIG.unlink(missing_ok=True)
        return {"connected": False}
    cfg = connection.configure(args) if args.action == "setup" else connection.settings()
    if cfg.get("models"):
        os.environ["TRACEFS_MODELS"] = cfg["models"]
    if args.action != "setup":
        connection.load_core()
    from tracefs.agent import AgentScope
    from tracefs.version import VERSION
    available = {"files": "folder", "images": "gallery", "archive": "repo", "trace": "repo"}
    tools = [name for name, key in available.items() if cfg.get(key)]
    if args.action in ("setup", "status"):
        return {"version": VERSION, "tools": tools}
    if args.action not in tools:
        raise ValueError("此工具尚未授权，请确认需要的目录")
    if not 0 <= args.offset <= 2**63-1 or not 1 <= getattr(args, "limit", 12) <= 50:
        raise ValueError("offset 必须为非负整数，limit 需在 1 到 50 之间")
    if len(args.query) > 512 or (not args.query.strip() and not getattr(args, "reference", "")):
        raise ValueError("请提供不超过 512 字符的查询或图库内参考图")
    key = available[args.action]
    with closing(AgentScope(**{key: cfg[key]})) as scope:
        if args.action == "files":
            return files(scope, args.query, args.limit, args.offset)
        if args.action == "images":
            return scope.images(args.query, args.reference, args.offset)
        if args.action == "archive":
            return scope.archive(args.query, args.latest, args.offset, args.limit)
        return scope.origins(args.query, args.limit, args.offset)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = main(command())
    except (OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
