"""Inspect the declared dependencies of one successful run, without running it."""

import hashlib
import json
import sqlite3
import sys
import time
from contextlib import ExitStack, contextmanager

from . import catalog, collect, environment, health, record, reproduce_bundle, store
from .ops import OperationCancelled
from .reproduce_bundle import verify_bundle
from .restore import validate_paths

__all__ = ["check_run", "compare_run_environment", "export_run", "verify_bundle"]


def _manifest(db, label, run):
    row = db.execute(
        """
        SELECT r.id, r.snapshot, r.status, r.environment
        FROM runs r JOIN snapshots s ON s.id=r.snapshot
        WHERE s.label=? AND r.run=?
    """,
        (label, run),
    ).fetchone()
    if not row:
        raise ValueError("当前快照中没有该运行记录")
    if row["status"] != "success":
        raise ValueError("只能检查已登记的成功运行")
    timing = None
    if record.has_log(db):
        timing = db.execute(
            "SELECT started,finished FROM observations WHERE run_id=?", (row["id"],)
        ).fetchone()
    # Keep broken references visible. An inner join could silently drop a
    # missing dependency and incorrectly mark the run ready.
    files = [
        dict(item)
        for item in db.execute(
            """
        SELECT f.role, f.path, v.sha256, c.size, c.archived
        FROM run_files f
        LEFT JOIN versions v ON f.snapshot=? AND v.snapshot=f.snapshot AND v.path=f.path
        LEFT JOIN contents c ON c.sha256=v.sha256
        WHERE f.run_id=? ORDER BY f.rowid
    """,
            (row["snapshot"], row["id"]),
        )
    ]
    if (
        sum(f["role"] == "script" for f in files) != 1
        or not any(f["role"] == "output" for f in files)
        or any(f["role"] not in ("script", "input", "config", "output") for f in files)
    ):
        raise ValueError("运行登记不完整，请检查归档库")
    return {
        "label": label,
        "run": run,
        "environment": row["environment"],
        "evidence": "observed" if timing else "manual",
        "started": timing["started"] if timing else None,
        "finished": timing["finished"] if timing else None,
        "files": files,
    }


def _stop(cancel):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


def _inventory(repo, files, cancel):
    # A full inventory in the run's config list is an explicit association.
    # Do not search other files, consult the live project, or infer from time.
    selected = None
    invalid = False
    for item in files:
        _stop(cancel)
        name = item["path"]
        if item["role"] != "config" or not name.lower().endswith(".json"):
            continue
        reserved = name.rsplit("/", 1)[-1].lower() == "tracefs-environment.json"
        if item["state"] != "verified" or item["size"] > environment.MAX_BYTES:
            invalid |= reserved
            continue
        path = store.object_path(repo, item["sha256"])
        try:
            store.reject_links(path)
            if not path.is_file():
                raise ValueError()
            with path.open("rb") as stream:
                raw = stream.read(environment.MAX_BYTES + 1)
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise ValueError()
            data = environment.parse_environment(raw)
        except (OSError, ValueError):
            invalid |= reserved
            continue
        if selected:
            return "ambiguous", "", None
        selected = name, data
    if invalid:
        return "invalid", "", None
    if selected:
        return "available", *selected
    return "missing", "", None


def _inspect(db, repo, label, run, expected, progress, cancel):
    report = _manifest(db, label, run)
    snap = catalog.by_label(db, label)
    stat = (repo / "catalog.sqlite3").stat()
    fingerprint = [
        str(repo.resolve()),
        stat.st_dev,
        stat.st_ino,
        catalog.library_id(db, repo),
        dict(snap),
        report,
    ]
    key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    if expected is not None and expected != key:
        raise ValueError("归档库、快照或运行登记已变化，请重新检查实验材料")
    summary = {"verified": 0, "index_only": 0, "missing": 0, "corrupt": 0, "unavailable": 0}
    warnings = []
    files = report["files"]
    inputs = [item for item in files if item["role"] != "output"]
    checked = {}
    last = 0.0
    for index, item in enumerate(inputs, 1):
        _stop(cancel)
        obj = item["sha256"], item["size"], item["archived"]
        if obj not in checked:
            checked[obj] = health.check_object(repo, *obj, cancel=cancel)
        item["state"] = checked[obj]
        summary[item["state"]] += 1
        if progress and (index == len(inputs) or time.monotonic() - last >= 0.25):
            progress("verify", f"已核对运行依赖 {index} / {len(inputs)}", index, len(inputs))
            last = time.monotonic()
    _stop(cancel)

    for item in files:
        digest = item["sha256"]
        if not isinstance(digest, str) or not store.SHA.fullmatch(digest):
            item["sha256"] = ""
        if item["role"] == "output":
            if not item["sha256"] or item["archived"] not in (0, 1):
                item["state"] = "corrupt"
            else:
                item["state"] = "not_checked" if item["archived"] else "index_only"
        item["archived"] = item["archived"] == 1

    inputs_ready = summary["verified"] == len(inputs)
    try:
        validate_paths(sorted({item["path"] for item in inputs}))
    except ValueError:
        inputs_ready = False
        warnings.append("依赖路径存在冲突或不能安全恢复到 Windows 目录。")
    if summary["index_only"]:
        warnings.append("部分依赖只保存了摘要，需另行提供对应版本的原文件。")
    if summary["missing"] or summary["corrupt"] or summary["unavailable"]:
        warnings.append("部分依赖缺失、损坏或不可访问，请检查归档库。")
    if report["evidence"] == "manual":
        warnings.append("此运行由人工补录，未自动观察运行过程。")
    status, name, inventory = _inventory(repo, inputs, cancel)
    if inventory:
        warnings.extend(environment.inventory_warnings(inventory, "归档清单"))
    elif status == "invalid":
        warnings.append("环境清单未归档、已损坏、超过 4 MiB 或格式不正确。")
    elif status == "ambiguous":
        warnings.append("登记了多个环境清单，无法唯一确定所用环境。")
    else:
        warnings.append("没有关联环境清单，无法确认当时的依赖版本。")
    warnings.append(
        "仅核验已登记的脚本、输入和配置。未核验运行环境、未登记的依赖或输出文件，未执行代码。"
    )
    report.update(
        inputs_ready=inputs_ready,
        summary=summary,
        warnings=warnings,
        export_key=key,
        environment_file=name,
        environment_status=status,
        packages=len(inventory["packages"]) if inventory else 0,
    )
    return report, inventory, snap


@contextmanager
def _checked(repo, label, run, expected, progress, cancel):
    try:
        with health.read_catalog(repo, cancel) as db:
            db.row_factory = sqlite3.Row
            report, inventory, snap = _inspect(db, repo, label, run, expected, progress, cancel)
            _stop(cancel)
            yield db, report, inventory, snap
            _stop(cancel)
    except sqlite3.DatabaseError:
        _stop(cancel)
        raise ValueError("无法读取运行记录，请检查归档库") from None


def check_run(repo, label, run, *, progress=None, cancel=None):
    """Verify declared dependencies once per distinct object. Outputs are metadata only."""
    with _checked(collect.absolute(repo), label, run, None, progress, cancel) as checked:
        return checked[1]


def compare_run_environment(
    repo, label, run, *, candidate=None, expected=None, progress=None, cancel=None
):
    """Compare a recorded inventory with one explicitly supplied file or interpreter."""
    repo = collect.absolute(repo)
    with _checked(repo, label, run, expected, progress, cancel) as (_, report, inventory, _):
        if not inventory:
            raise ValueError("这次运行没有唯一可用的归档环境清单")
    if progress:
        progress("compare", "正在比对环境与包版本", 0, 1)
    _stop(cancel)
    if candidate is not None:
        current = environment.load_environment(candidate)
    else:
        if getattr(sys, "frozen", False):
            raise ValueError("请使用 --against 指定外部 Python 生成的环境清单，避免误用打包环境")
        current = environment.environment_manifest()
    result = environment.compare_environments(inventory, current)
    result.update(
        label=label,
        run=run,
        environment_file=report["environment_file"],
        candidate="file" if candidate is not None else "interpreter",
    )
    if progress:
        progress("compare", "完成环境比对", 1, 1)
    _stop(cancel)
    return result


def export_run(repo, label, run, target, *, expected=None, progress=None, cancel=None):
    """Publish only after the complete staged export and catalog exit checks succeed."""
    repo = collect.absolute(repo)
    target = collect.absolute(target)
    _stop(cancel)
    with (
        ExitStack() as cleanup,
        _checked(repo, label, run, expected, progress, cancel) as (db, report, inventory, snap),
    ):
        if not report["inputs_ready"]:
            raise ValueError("依赖不完整或路径冲突，无法导出实验材料")
        stage = cleanup.enter_context(reproduce_bundle.staging(db, snap, repo, target, cancel))
        result = reproduce_bundle.write_bundle(
            repo, target, stage, report, inventory, progress, cancel
        )
    return result
