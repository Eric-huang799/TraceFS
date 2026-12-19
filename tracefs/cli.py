"""CLI with a human-readable view and the same results as structured JSON."""
import argparse
import json
import signal
import sqlite3
import sys
import threading

from . import catalog, collect, store
from .experiment import declaration, run_python
from .ops import OperationCancelled
from .record import history, record
from .search import search
from .restore import restore
from .trace import candidates, trace


STATUS = {
    "verified": "该文件的归档对象已校验",
    "index_only": "仅有摘要，缺少归档字节",
    "missing": "归档对象缺失", "corrupt": "归档对象损坏", "unknown": "无匹配",
    "unavailable": "不可访问，待核实", "current": "当前文件已核对",
    "changed": "最新快照后内容已变", "history": "历史记录", "absent": "原路径已无文件",
    "last_seen": "WSL 最近快照，当前未核对",
}
HINTS = {"verified": "整份快照可用 restore --dry-run 预检"}


def parser():
    p = argparse.ArgumentParser(prog="tracefs", description="按内容查询文件版本并恢复归档")
    p.add_argument("--repo", default=".tracefs", help="归档库位置，默认 .tracefs")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    commands = p.add_subparsers(dest="cmd", required=True)
    snap = commands.add_parser("snapshot", help="为选定目录创建快照")
    run = commands.add_parser("run", help="执行选定的 Python 脚本并核对输入输出")
    commands.add_parser("runs", help="查看自动记录、失败原因和人工补录")
    run.add_argument("directory")
    run.add_argument("--label", required=True, help="库内唯一名称")
    snap.add_argument("directory")
    label = snap.add_mutually_exclusive_group(required=True)
    label.add_argument("--label", help="库内唯一名称")
    label.add_argument("--label-auto", action="store_true",
                       help="按目录名和时间自动生成快照名")
    for s in (snap, run):
        origin = s.add_mutually_exclusive_group()
        origin.add_argument("--env", default="local", help="本地环境标识")
        origin.add_argument("--wsl", metavar="DISTRO", help="在指定 WSL 发行版中使用 Linux 绝对路径")
        mode = s.add_mutually_exclusive_group()
        mode.add_argument("--index-only", action="store_true", help="只保存摘要")
        mode.add_argument("--max-mib", type=int, default=64, help="单文件归档上限，默认 64 MiB")
    snap.add_argument("--best-effort", action="store_true",
                      help="跳过链接、无法读取或采集时变化的项目，适合整盘快照")
    info = commands.add_parser("info", help="查看快照统计")
    info.add_argument("label")
    delete = commands.add_parser("delete", help="删除快照并回收未被引用的归档对象")
    delete.add_argument("label")
    delete.add_argument("--dry-run", action="store_true", help="只预览将删除和可释放的内容")
    delete.add_argument("--keep-objects", action="store_true", help="只删目录记录，保留对象文件")
    delete.add_argument("--vacuum", action="store_true", help="删除后压缩 SQLite 文件")
    rename = commands.add_parser("rename", help="重命名快照")
    rename.add_argument("label")
    rename.add_argument("new_label")
    gc = commands.add_parser("gc", help="清理未引用对象并检查缺失对象")
    gc.add_argument("--dry-run", action="store_true", help="只统计不删除")
    commands.add_parser("list", help="列出已提交快照")
    q = commands.add_parser("search", help="从索引中筛选版本，支持 ext:、path:、snap:、env:、run:")
    q.add_argument("expression", nargs="?", default="", help="示例 'loss ext:png !backup'")
    q.add_argument("--limit", type=int, default=50)
    q.add_argument("--offset", type=int, default=0)
    q.add_argument("--latest", action="store_true", help="每个环境与根目录只取最后一次快照")
    q.add_argument("--count", action="store_true", help="只统计版本数")
    rec = commands.add_parser("record", help="为既有快照补录实验运行")
    rec.add_argument("label")
    rec.add_argument("--status", choices=("success", "failed"), default="success")
    for command in (run, rec):
        command.add_argument("--run", required=True, help="同一环境内唯一的运行编号")
        command.add_argument("--script", required=True)
        for role in ("input", "config", "output"):
            command.add_argument("--" + role, action="append", default=[], help="相对路径，可重复")
    t = commands.add_parser("trace", help="查询文件、SHA-256 或同名候选")
    t.add_argument("query")
    t.add_argument("--live", action="store_true", help="对已运行的 WSL 发行版重新核对当前文件")
    t.add_argument("--name", action="store_true", help="只按文件名列候选")
    lin = commands.add_parser("lineage", help="查看成功运行记录构成的数据血缘图")
    lin.add_argument("query", help="现有文件路径或完整 SHA-256")
    lin.add_argument("--direction", choices=("upstream", "downstream", "both"), default="both",
                     help="追溯方向，默认同时查看上下游")
    lin.add_argument("--depth", type=int, help="限制追溯层数，1 表示只看直接依赖")
    lin.add_argument("--compare", metavar="QUERY", help="与另一份内容比较上游血缘")
    lin.add_argument("--mermaid", action="store_true", help="进一步输出 Mermaid 流程图源码")
    r = commands.add_parser("restore", help="恢复到不存在的新目录")
    r.add_argument("label")
    r.add_argument("--to", required=True)
    r.add_argument("--file", help="只恢复一个文件，按快照中的相对路径精确选择")
    r.add_argument("--dry-run", action="store_true", help="仅预览并核查对象")
    sem = commands.add_parser("semantic", help="通过内置推理组件按描述查找本地图片")
    sub = sem.add_subparsers(dest="action", required=True)
    sub.add_parser("clear", help="清空本库的语义缓存，保留文件归档")
    for name in ("status","build","query"):
        op = sub.add_parser(name)
        op.add_argument("--label")
        if name=="build":
            op.add_argument("--limit", type=int,default=32)
        if name=="query":
            op.add_argument("text")
            op.add_argument("--filter",dest="expression",default="")
            op.add_argument("--environment")
            op.add_argument("--latest",action="store_true")
            op.add_argument("--time-field",choices=("modified_on","taken_on","run_on","snapshot_on"),default="modified_on")
            op.add_argument("--start")
            op.add_argument("--end")
            op.add_argument("--strict", action="store_true")
            op.add_argument("--limit",type=int,default=10)
            op.add_argument("--offset",type=int,default=0)
    return p


def execute(args, cancel=None):
    repo = collect.absolute(args.repo)
    if args.cmd=="semantic":
        from .semantic import dispatch
        return dispatch(repo,args.action,**{k:v for k,v in vars(args).items()
                       if k not in {"cmd","repo","json","action"}})
    if args.cmd in ("snapshot", "run"):
        if args.max_mib < 0:
            raise ValueError("归档上限不能为负数")
        limit = -1 if args.index_only else args.max_mib * store.BLOCK
        label = args.label
        if args.cmd == "snapshot" and getattr(args, "label_auto", False):
            from .snapshot_service import auto_snapshot_label
            label = auto_snapshot_label(repo, args.directory)
        job = (declaration(args.run, args.script, args.input, args.config, args.output,
                           linux=args.wsl is not None)
               if args.cmd == "run" else None)
        if args.wsl is not None:
            if getattr(args, "best_effort", False):
                raise ValueError("WSL 快照暂不支持 --best-effort")
            from .wsl import capture
            return capture(repo, args.directory, label, args.wsl, limit, job,
                           cancel=cancel)
        if job:
            return run_python(repo, args.directory, label, args.env, limit, job)
        return catalog.snapshot(repo, args.directory, label, args.env, limit,
                                best_effort=getattr(args, "best_effort", False),
                                cancel=cancel)
    if args.cmd == "delete":
        return catalog.delete_snapshot(repo, args.label, dry_run=args.dry_run,
                                       keep_objects=args.keep_objects, vacuum=args.vacuum,
                                       cancel=cancel)
    if args.cmd == "gc":
        return catalog.gc(repo, dry_run=args.dry_run, cancel=cancel)
    with catalog.catalog(repo) as db:
        if args.cmd == "runs":
            return history(db)
        if args.cmd == "list":
            return catalog.snapshots(db)
        if args.cmd == "info":
            return catalog.snapshot_info(db, args.label)
        if args.cmd == "rename":
            return catalog.rename_snapshot(db, args.label, args.new_label, repo=repo)
        if args.cmd == "search":
            return search(db, args.expression, args.latest, args.count, args.limit, args.offset)
        if args.cmd == "record":
            return record(db, args.label, args.run, args.script,
                          args.input, args.config, args.output, args.status)
        if args.cmd == "trace":
            return candidates(db, args.query) if args.name else trace(db, repo, args.query, args.live)
        if args.cmd == "lineage":
            from .lineage import compare_lineage, lineage, mermaid, resolve
            digest = resolve(args.query)
            if args.depth is not None and args.depth < 1:
                raise ValueError("血缘深度必须是正整数")
            if args.compare:
                if args.mermaid:
                    raise ValueError("比较模式不能同时输出 Mermaid")
                return compare_lineage(db, digest, resolve(args.compare), depth=args.depth)
            data = lineage(db, digest, direction=args.direction, depth=args.depth)
            if args.mermaid:
                data["mermaid"] = mermaid(data)
            return data
        if args.cmd == "restore":
            return restore(db, repo, args.label, args.to, args.dry_run, args.file,
                           cancel=cancel)


def display(cmd, data):
    if "error" in data:
        print(f"未完成  {data['error']}", file=sys.stderr)
    elif cmd=="semantic":
        if data.get("status")=="cleared":
            print("已清空本库语义索引，原始归档保留")
        elif "hits" in data:
            print(f"已索引 {data['ready']}/{data['unique']} 份内容。语义候选 {data['total']} 组，按相关度排序。")
            if data["status"]=="index_not_ready":
                print("尚未建立可用索引，请运行 semantic build")
            for n,h in enumerate(data["hits"],data["offset"]+1):
                print(f"{n}. {h['caption']}  ·  {h['sha256']}")
                for row in h["versions"]:
                    day="、".join(row["dates"]) or "未知"
                    print(f"   {row['label']}  [{row['environment']}]  {row['path']}  {day}")
                    if row.get("clue"):
                        print(f"   关联线索  {row['clue']}")
        else:
            print(f"图片版本 {data['versions']}，不同内容 {data['unique']}，已索引 {data['ready']}，"
                  f"本次新增 {data['encoded']}，跳过 {data['skipped']}，失败 {data['failed']}，待处理 {data['remaining']}")
            for item in data["errors"]:
                print(f"  {item['sha256']}  {item['error']}",file=sys.stderr)
    elif cmd in ("snapshot", "run"):
        if cmd == "run":
            print(f"运行 {data['run']} 成功，核对 {data['verified_inputs']} 份脚本、输入及配置")
        print(f"快照 {data['label']}  ·  {data['files']} 个文件，其中 {data['index_only']} 个仅有摘要")
        if data.get("skipped"):
            print(f"跳过 {data['skipped']} 项（链接、无法读取或采集时变化的内容）")
        print(f"库内共 {data['versions']} 条版本记录，{data['objects']} 个归档对象")
        print(f"本次新增 {data['new_objects']} 个对象，{data['added_bytes']:,} 字节")
    elif cmd == "list":
        for s in data["snapshots"]:
            print(f"{s['label']}  {s['created']}  {s['files']} 个文件  [{s['environment']}] {s['root']}")
    elif cmd == "info":
        print(f"快照 {data['label']}  [{data['environment']}]  {data['root']}")
        print(f"采集于 {data['created']}，{data['files']} 个文件，{data['unique']} 份不同内容，"
              f"{data['archived']} 个已归档，{data['index_only']} 个仅摘要")
        print(f"占用 {data['bytes']:,} 字节，其中删除本快照可释放 {data['reclaimable']:,} 字节；"
              f"与其它快照共享 {data['shared']:,} 字节；关联运行 {data['runs']} 条")
        if data.get("skipped"):
            print(f"采集时跳过 {data['skipped']} 项")
            for item in data.get("skipped_sample", []):
                print(f"  {item['path']}  ·  {item['reason']}")
    elif cmd == "delete":
        if data.get("dry_run"):
            print(f"预览：删除快照 {data['label']} 会移除 {data['files']} 个文件记录，"
                  f"可释放 {data['planned']:,} 字节（{data['objects']} 个对象）")
        else:
            print(f"已删除快照 {data['label']}，移除 {data['files']} 个文件记录，"
                  f"回收 {data['freed']:,} 字节（{data['objects']} 个对象）")
            for item in data.get("failed", []):
                print(f"  未能删除对象 {item['sha256']}：{item['error']}", file=sys.stderr)
            if data.get("vacuum_error"):
                print(f"  压缩 SQLite 失败：{data['vacuum_error']}", file=sys.stderr)
    elif cmd == "rename":
        print(f"已将快照 {data['previous']} 重命名为 {data['label']}")
    elif cmd == "gc":
        verb = "可清理" if data.get("dry_run") else "已清理"
        print(f"{verb} {data['contents']} 条无引用内容记录、{data['objects']} 个对象，"
              f"共 {data['bytes']:,} 字节")
        if data["missing"]:
            print(f"警告：{data['missing']} 个已归档对象缺失（不自动删除记录）", file=sys.stderr)
            for digest in data.get("missing_sample", []):
                print(f"  {digest}", file=sys.stderr)
        for item in data.get("failed", []):
            print(f"  未能删除对象 {item['sha256']}：{item['error']}", file=sys.stderr)
    elif cmd == "runs":
        for run in data["runs"]:
            kind = "自动记录" if run["evidence"] == "observed" else "人工补录"
            print(f"{run['run']}  [{run['environment']}]  {run['label']}  {kind}  "
                  f"{run['status']}  {run.get('error') or ''}")
    elif cmd == "record":
        print(f"已补录 {data['run']}  ·  {data['label']}  ·  {data['status']}")
    elif "count" in data:
        print(f"共 {data['count']} 个匹配版本")
    elif "candidates" in data:
        print(f"本页 {len(data['candidates'])} 个候选版本，可用完整摘要反查")
        for item in data["candidates"]:
            print(f"  {item['label']}  [{item['environment']}] {item['root']} / {item['path']}")
            print(f"    {item['sha256']}")
    elif cmd == "trace":
        archive = STATUS[data["archive"]]
        if data["archive"] in HINTS:
            archive += "；" + HINTS[data["archive"]]
        print(f"SHA-256  {data['sha256']}\n归档  {archive}")
        for item in data["matches"]:
            print(f"  {item['label']}  {STATUS[item['state']]}  [{item['environment']}] "
                  f"{item['root']} / {item['path']}")
            if item["environment"].startswith("wsl:"):
                print(f"    采集于 {item['created']}")
        runs = data["runs"]
        if not runs:
            print("来源未知，尚无匹配的成功运行记录")
        elif len(runs) > 1:
            print(f"有 {len(runs)} 次运行输出相同内容，无法唯一确定来源")
        else:
            print("找到一条输出内容相同的运行记录，复制路径未知")
        roles = {"script": "脚本", "input": "输入", "config": "配置", "output": "输出"}
        for run in runs:
            kind = "自动记录" if run["evidence"] == "observed" else "人工补录"
            print(f"  {run['run']}  [{run['environment']}]  快照 {run['label']}  ·  {kind}")
            for f in run["files"]:
                change = run.get("changes", {}).get(f["path"])
                tip = {"created":"新建","changed":"内容变化","replaced":"同内容替换"}.get(change,"")
                print(f"    {roles[f['role']]}  {f['path']}  {f['sha256']}  {tip}".rstrip())
    elif cmd == "lineage":
        if "common" in data:
            print(f"血缘比较  {data['a'][:12]}  ↔  {data['b'][:12]}")
            print(f"共同上游 {len(data['common'])} 项；仅 A {len(data['only_a'])} 项；"
                  f"仅 B {len(data['only_b'])} 项")
            for title, items in (("共同", data["common"]), ("仅 A", data["only_a"]),
                                 ("仅 B", data["only_b"])):
                for node in items:
                    print(f"  {title}  {node['name']}  {node['sha256'][:12]}")
        else:
            print(f"SHA-256  {data['sha256']}")
            nodes = data["nodes"]
            if len(nodes) <= 1:
                print("尚无匹配的成功运行记录，或该内容不在归档中")
            else:
                label = {"upstream": "上游", "downstream": "下游", "both": "上下游"}[data["direction"]]
                print(f"{label}血缘  {len(nodes) - 1} 个节点，{len(data['edges'])} 条边")
                for node in nodes:
                    if node["depth"] == 0:
                        continue
                    print(f"  深度 {node['depth']}  {node['name']}  {node['sha256'][:12]}")
                    for item in node["paths"][:2]:
                        print(f"    {item['label']}  {item['path']}")
                if data["edges"]:
                    print("边：")
                    for edge in data["edges"]:
                        print(f"  {edge['run']}  {edge['source_path']} → {edge['target_path']}")
            if data.get("mermaid"):
                print()
                print(data["mermaid"])
    elif cmd == "restore":
        if data["issues"]:
            print("所选内容无法完整恢复，未写入目标目录")
            for issue in data["issues"]:
                print(f"  {issue['path']}  {STATUS[issue['problem']]}")
        elif data["dry_run"]:
            print(f"归档校验通过，将写入 {data['target']}")
            for path in data["paths"]:
                print(f"  {path}")
        else:
            what = data["label"] + (" / " + data["file"] if data.get("file") else "")
            print(f"{what} 已恢复至 {data['target']}，逐文件校验通过 {data['verified']} 项")


def main():
    args = parser().parse_args()
    cancel = threading.Event()
    previous = None
    if args.cmd in ("snapshot", "delete", "gc", "restore"):
        try:
            previous = signal.signal(signal.SIGINT, lambda _sig, _frame: cancel.set())
        except (ValueError, OSError):
            previous = None
    try:
        data = execute(args, cancel=cancel)
    except OperationCancelled as exc:
        data = dict(exc.partial or {})
        data["cancelled"] = True
        data["error"] = "已取消"
    except KeyboardInterrupt:
        data = {"error": "已取消"}
    except (ValueError, OSError, sqlite3.Error) as exc:
        data = {"error": str(exc)}
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        display(args.cmd, data)
    return int("error" in data or bool(data.get("issues")) or bool(data.get("failed")))
