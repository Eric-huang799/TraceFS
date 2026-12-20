"""One-shot JSON entry point. Visual setup and indexing are local CLI actions only."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

from . import bundled, catalog, edition, visual_install
from .agent import AgentScope, edition_info, wait_visual
from .ops import OperationCancelled
from .visual import VisualSession, local


class CommandError(ValueError):
    """An actionable message with no user input or local paths in it."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally repeats the entire invalid argument on stderr.
        raise CommandError("参数无效，请使用 cli --help 查看命令，并将授权参数放在命令之前。")


def parser_for(info):
    parser = Parser(prog="TraceFS-Agent cli", description="本机 Agent 命令，返回 JSON。默认只读。",
                    allow_abbrev=False)
    parser.add_argument("--managed", help="使用桌面受管授权标识，不能与手动授权混用")
    parser.add_argument("--folder", help="允许搜索或建立快照的本机文件夹")
    parser.add_argument("--gallery", help="允许检索的图库，或显式建库的目标")
    parser.add_argument("--repo", help="已授权的本地归档库")
    parser.add_argument("--allow-snapshot", action="store_true", help="显式授权文件夹写入已存在的归档库")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("edition", help="查看安装档位、硬件限制、可用工具和当前授权")
    commands.add_parser("init", help="在单独指定的 --repo 空目录中创建归档库")
    files = commands.add_parser("files", help="按文件名和属性搜索")
    files.add_argument("query")
    files.add_argument("--wait-seconds", type=int, default=60, help="等待文件名索引的秒数（0–3600）")
    archive = commands.add_parser("archive", help="搜索归档版本")
    archive.add_argument("query")
    archive.add_argument("--latest", action="store_true", help="仅搜索各来源最新一次快照")
    trace = commands.add_parser("trace", help="从文件摘要追溯已登记的运行和版本")
    trace.add_argument("sha256")
    compare = commands.add_parser("diff", help="按路径和摘要对比快照")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.add_argument("--kind", choices=["added", "removed", "modified", "moved"], default="")
    timeline = commands.add_parser("history", help="列出文件的历史版本")
    timeline.add_argument("label")
    timeline.add_argument("path")
    graph = commands.add_parser("lineage", help="成功运行的直接上下游")
    graph.add_argument("sha256")
    graph.add_argument("--direction", choices=["upstream", "downstream"], default="upstream")
    for sub in (files, archive, trace, compare, timeline, graph):
        sub.add_argument("--limit", type=int, default=12)
        sub.add_argument("--offset", type=int, default=0)
    snapshot = commands.add_parser("snapshot", help="按单独的快照授权写入归档库")
    snapshot.add_argument("--label", default="", help="最多 64 字，省略时自动命名")
    if info["visual"]:
        images = commands.add_parser("images", help="在本机已有索引中搜图，支持描述、参考图或两者")
        images.add_argument("query", nargs="?", default="")
        images.add_argument("--reference", default="", help="图库内的相对路径")
        images.add_argument("--offset", type=int, default=0)
        commands.add_parser("index-images", help="使用已有本地模型建立或更新 --gallery 的索引")
    if info["qwen_download"]:
        commands.add_parser("setup-visual", help="检查本地视觉环境，下载缺失的运行时和 Qwen 模型")
    return parser


def init_repo(grant):
    if (not grant["repo"] or grant["allow_snapshot"] or
            any(grant[key] is not None for key in ("folder", "gallery", "managed"))):
        raise CommandError("初始化需要单独指定 --repo 和一个新目录或空目录。")
    repo = local(grant["repo"])
    if repo.is_reserved() or repo == repo.parent:
        raise CommandError("请指定本机磁盘上的独立目录。")
    repo.mkdir(parents=True, exist_ok=True)
    if any(repo.iterdir()):
        raise CommandError("目录非空，已拒绝初始化。")
    # Finish schema creation privately. Never open or replace an existing catalog.
    with tempfile.TemporaryDirectory(prefix=".tracefs-init-", dir=repo) as staging:
        with catalog.catalog(Path(staging), create=True):
            pass
        source = Path(staging) / "catalog.sqlite3"
        target = local(repo / "catalog.sqlite3")
        if os.name == "nt":
            source.rename(target)  # On Windows this fails if target already exists.
        else:
            os.link(source, target)
    return {"created": True}


def setup_visual():
    """Called only by a standalone explicit command, never by a search or by MCP."""
    edition.require_download()
    if not edition_info()["qwen_download"]:
        raise CommandError("此档位或设备不允许准备视觉模型。")

    def report(stage, message, done=0, total=0):
        # Installer messages can include absolute paths. Emit only coarse local progress.
        if sys.stderr.isatty() and stage in ("check", "runtime", "model", "done"):
            print(f"\r{stage}: {done}/{total}    ", end="", file=sys.stderr, flush=True)

    result = visual_install.install(bundled.profile(), report=report)
    if sys.stderr.isatty():
        print(file=sys.stderr)
    return {"ready": True, "device": "cuda" if result.get("device") == "cuda" else "cpu"}


def index_images(scope):
    if scope.managed is not None or not scope.gallery or scope.folder or scope.repo:
        raise CommandError("建库需要在本机单独指定 --gallery，受管查询授权不能用于建库。")
    edition.require_visual()
    session = VisualSession(scope.home, gallery=scope.gallery, build_only=True)
    try:
        wait_visual(session)
        state = session.dispatch("build")
        while state["busy"]:
            time.sleep(.25)
            state = session.status()
        if state.get("error") or not state["info"].get("completed"):
            raise CommandError("索引未完成，请检查本地模型、磁盘空间和目录访问权限。")
        progress = state.get("progress", {})
        counts = {key: int(progress.get(key, 0)) for key in
                  ("scanned", "encoded", "reused", "skipped", "inaccessible")}
        return dict(counts, complete=True, total=int(state["info"]["total"]),
                    unique=int(state["info"]["unique"]))
    finally:
        session.close()


def run(argv):
    info = edition_info()
    if argv[:1] == ["setup-visual"] and not info["qwen_download"]:
        raise CommandError("此档位或设备不允许下载视觉模型。")
    args = vars(parser_for(info).parse_args(argv))
    command = args.pop("command")
    grant = {key: args.pop(key) for key in ("folder", "gallery", "repo", "allow_snapshot", "managed")}
    scoped = any(grant[key] is not None for key in ("folder", "gallery", "repo", "managed"))
    if command == "init":
        return init_repo(grant)
    if command == "setup-visual":
        if scoped or grant["allow_snapshot"]:
            raise CommandError("准备视觉环境只能在本机单独运行，不接受授权参数。")
        return setup_visual()
    if command == "edition" and not scoped and not grant["allow_snapshot"]:
        return info
    if not scoped:
        raise CommandError("请在命令之前指定授权目录或 --managed 标识。")
    if not 1 <= args.get("limit", 12) <= 50:
        raise CommandError("每页应为 1 到 50 项。")
    maximum = 50000 if command in ("files", "archive", "trace", "images") else 2**63 - 1
    if not 0 <= args.get("offset", 0) <= maximum:
        raise CommandError("分页偏移量超出范围。")
    if not 0 <= args.get("wait_seconds", 0) <= 3600:
        raise CommandError("等待时间应为 0 到 3600 秒。")
    if "query" in args and not (args["query"].strip() or args.get("reference")):
        raise CommandError("请提供查询条件。")
    if len(args.get("query", "")) > 512 or len(args.get("reference", "")) > 1024:
        raise CommandError("查询条件或参考图路径过长。")
    scope = AgentScope(**grant)
    try:
        if command == "edition":
            return edition_info(scope)
        if command == "index-images":
            return index_images(scope)
        if command == "snapshot" and not scope.allow_snapshot:
            raise CommandError("默认只读。建立快照需同时授权文件夹、归档库和快照许可。")
        methods = {"diff": scope.compare_snapshots, "history": scope.file_history,
                   "lineage": scope.get_lineage, "files": scope.files,
                   "archive": scope.archive, "trace": scope.origins,
                   "images": scope.images, "snapshot": scope.snapshot}
        return scope.invoke(methods[command], **args)
    finally:
        scope.close()


def main(argv=None):
    try:
        data = run(list(sys.argv[1:] if argv is None else argv))
    except CommandError as exc:
        data = {"error": str(exc)}
    except (KeyboardInterrupt, OperationCancelled):
        data = {"error": "操作已取消。"}
    except (OSError, ValueError, sqlite3.Error, RuntimeError, subprocess.SubprocessError,
            zipfile.BadZipFile, OverflowError):
        data = {"error": "操作失败，请检查授权、档位、目录、索引、快照名或本地视觉环境。"}
    print(json.dumps(data, ensure_ascii=True))
    return int("error" in data)


if __name__ == "__main__":
    raise SystemExit(main())
