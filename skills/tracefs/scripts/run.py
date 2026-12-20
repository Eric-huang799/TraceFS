"""One-shot JSON tools over the installed TraceFS Python core. Python 3.12+, Windows."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import connection


def files(scope, query, limit, offset, refresh=False):
    from file_index import search_files
    return search_files(scope, query, limit, offset, refresh)


def command():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("setup", help="Connect approved roots to this Skill installation")
    for name in ("core", "folder", "gallery", "repo", "models"):
        setup.add_argument("--" + name, type=Path)
    setup.add_argument("--snapshot", action="store_true",
                       help="Also allow creating snapshots from --folder into --repo")
    setup.add_argument("--replace", action="store_true")
    sub.add_parser("status")
    sub.add_parser("disconnect", help="Remove only this Skill's saved directory grants")
    snap = sub.add_parser("snapshot", help="Create a local snapshot of the authorized folder")
    snap.add_argument("--label", default="", help="Optional snapshot label")
    for name in ("files", "images", "archive", "trace"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--offset", type=int, default=0)
        if name == "images":
            cmd.add_argument("query", nargs="?", default="")
            cmd.add_argument("--reference", default="")
        else:
            cmd.add_argument("query", metavar="SHA256" if name == "trace" else "QUERY")
            cmd.add_argument("--limit", type=int, default=50 if name == "files" else 12)
        if name == "files":
            cmd.add_argument("--refresh", action="store_true", help="Rebuild the authorized file index")
        if name == "archive":
            cmd.add_argument("--latest", action="store_true")
    return parser.parse_args()


def main(args):
    if os.name != "nt" or sys.version_info < (3, 12):
        raise ValueError("需要 Windows 本机 Python 3.12 或更高版本")
    if args.action == "disconnect":
        connection.CONFIG.unlink(missing_ok=True)
        connection.clear_file_index()
        return {"connected": False}
    cfg = connection.configure(args) if args.action == "setup" else connection.settings()
    if cfg.get("models"):
        os.environ["TRACEFS_MODELS"] = cfg["models"]
    if args.action != "setup":
        connection.load_core()
    from tracefs.agent import AgentScope
    from tracefs.version import VERSION
    available = {"files": "folder", "images": "gallery", "archive": "repo", "trace": "repo"}
    if cfg.get("snapshot"):
        available["snapshot"] = "snapshot"
    tools = [name for name, key in available.items() if cfg.get(key)]
    if args.action in ("setup", "status"):
        return {"version": VERSION, "tools": tools}
    if args.action not in tools:
        raise ValueError("此工具尚未授权，请确认需要的目录")
    if args.action != "snapshot":
        if not 0 <= args.offset <= 2**63-1 or not 1 <= getattr(args, "limit", 12) <= 50:
            raise ValueError("offset 必须为非负整数，limit 需在 1 到 50 之间")
        if len(args.query) > 512 or (not args.query.strip() and not getattr(args, "reference", "")):
            raise ValueError("请提供不超过 512 字符的查询或图库内参考图")
    scope_args = {name: cfg[name] for name in ("folder", "gallery", "repo") if cfg.get(name)}
    with closing(AgentScope(**scope_args, allow_snapshot=bool(cfg.get("snapshot")))) as scope:
        connection.require_current(cfg)
        if args.action == "snapshot":
            return scope.snapshot(label=args.label)
        if args.action == "files":
            result = files(scope, args.query, limit=args.limit, offset=args.offset, refresh=args.refresh)
        elif args.action == "images":
            result = scope.images(args.query, args.reference, offset=args.offset)
        elif args.action == "archive":
            result = scope.archive(args.query, args.latest, offset=args.offset, limit=args.limit)
        else:
            result = scope.origins(args.query, offset=args.offset, limit=args.limit)
        connection.require_current(cfg)
        return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = main(command())
    except (OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
