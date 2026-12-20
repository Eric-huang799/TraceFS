"""Portable, inert copies of declared experiment inputs with offline verification."""

import hashlib
import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager

from . import collect, environment, store
from .ops import OperationCancelled
from .restore import host_source, validate_paths

_FORMAT = "tracefs-experiment/1"
_MAX_MANIFEST = 32 * 1024 * 1024
_GUIDE = """TraceFS 实验材料 · 手动复现指引

1. 先检查来源。在材料目录之外运行 TraceFS 的 verify-bundle 命令，指定材料目录和
   --sha256 参数。摘要请向提供方另行获取。只核对包内摘要无法验证来源。
2. 打开 manifest.json。files 中的 script 是入口脚本，input 为输入，config 为配置。
   project/ 保留了登记的相对路径。检查脚本和配置是否可信，确认数据使用权限。
   expected_outputs 仅列出登记时的输出路径、字节数和 SHA-256，未附加输出副本。
3. 在隔离环境中使用 project/ 的工作副本。请向原作者确认启动参数、随机种子、
   外部数据、硬件、驱动和其他未登记依赖。请勿在原始材料包中直接修改或运行文件。
4. 在自己确认安全后，按原实验记录的工作目录和命令手动运行。TraceFS 不会执行代码、
   安装依赖或推断命令行。用新输出的 SHA-256 对照 expected_outputs，非确定性实验
   还需要按原实验指标评估。文件校验成功本身不保证实验结果相同。

"""
_WITH_ENV = """包内 environment.json 源自本次运行登记的环境清单，描述采集时的 Python 与平台。
requirements.txt 是其中版本唯一的包清单，可能包含与实验无关的包。多版本包请在
environment.json 中逐一确认。该清单未记录镜像、构建来源、安装介质或发行包摘要。
请先审核包名、可信软件来源及平台适配情况，再自行准备实验所需的依赖。
"""
_NO_ENV = """本次运行没有唯一可用的环境清单。请向原作者索取当时的 Python、系统和依赖版本。
本材料包未使用导出电脑的当前环境补填历史信息。
"""


def _stop(cancel):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


def _json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(path, raw):
    store.reject_links(path)
    with path.open("xb") as dest:
        dest.write(raw)
        dest.flush()
        os.fsync(dest.fileno())


def _requirements(inventory):
    lines = [
        "# Recorded inventory. Review package sources and platform before use.",
        "# Packages with multiple versions are listed as comments only.",
    ]
    for name, versions in environment.versions(inventory).items():
        if len(versions) == 1:
            lines.append(f"{name}=={versions[0]}")
        else:
            lines.append(f"# {name} has multiple versions: {', '.join(versions)}")
    return ("\n".join(lines) + "\n").encode()


def _fresh(target):
    store.reject_links(target)
    if target.exists() or not target.parent.is_dir():
        raise ValueError("请在已有父目录下指定一个尚不存在的新目录")


@contextmanager
def staging(db, snap, repo, target, cancel):
    """Keep staging and publication on one volume, outside the source and library."""
    _fresh(target)
    validate_paths([target.name])
    collect.separate(repo.resolve(), target.resolve())
    source = host_source(db, snap)
    if source is not None:
        source = source.resolve()
        if source != source.parent and target.resolve().is_relative_to(source):
            raise ValueError("请在快照源目录之外导出实验材料")
    parent_id = store.signature(target.parent.stat())[:2]
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".tracefs-experiment-") as tmp:
        stage = collect.absolute(tmp) / "bundle"
        stage.mkdir()
        yield stage
        _stop(cancel)
        _fresh(target)
        store.reject_links(stage)
        if store.signature(target.parent.stat())[:2] != parent_id:
            raise ValueError("导出期间目标父目录已变化")
        stage.rename(target)
        store.sync_directory_best_effort(target.parent)


def _copy(repo, stage, row, cancel):
    src = store.object_path(repo, row["sha256"])
    out = stage / row["path"]
    store.reject_links(src)
    if not src.is_file() or src.stat().st_size != row["size"]:
        raise ValueError("导出期间归档对象已变化")
    store.reject_links(out)
    out.parent.mkdir(exist_ok=True, parents=True)
    with src.open("rb") as reader, out.open("xb") as writer:
        left = row["size"]
        while left:
            _stop(cancel)
            block = reader.read(min(left, store.BLOCK))
            if not block:
                raise ValueError("导出期间归档对象被截断")
            left -= writer.write(block)
        if reader.read(1):
            raise ValueError("导出期间归档对象大小已变化")
        writer.flush()
        os.fsync(writer.fileno())


def write_bundle(repo, target, stage, report, inventory, progress, cancel):
    project, outputs = {}, []
    for item in report["files"]:
        _stop(cancel)
        path = item["path"]
        role = item["role"]
        if role == "output":
            if item["state"] == "corrupt" or type(item["size"]) is not int or item["size"] < 0:
                raise ValueError("登记的输出摘要或大小无效，无法导出")
            outputs.append({"path": path, "size": item["size"], "sha256": item["sha256"]})
            continue
        row = project.setdefault(
            path,
            {"path": "project/" + path, "size": item["size"], "sha256": item["sha256"], "roles": []},
        )
        row["roles"].append(role)
    validate_paths([o["path"] for o in outputs])
    files = list(project.values())
    last = 0.0
    for index, row in enumerate(files, 1):
        _stop(cancel)
        _copy(repo, stage, row, cancel)
        if progress and (index == len(files) or time.monotonic() - last >= 0.25):
            progress("export", f"正在导出实验材料 {index} / {len(files)}", index, len(files))
            last = time.monotonic()

    def add(path, role, raw):
        _stop(cancel)
        _write(stage / path, raw)
        files.append({"path": path, "roles": [role], "size": len(raw), "sha256": _digest(raw)})

    add("REPRODUCE.txt", "guide", (_GUIDE + (_WITH_ENV if inventory else _NO_ENV)).encode())
    if inventory:
        # Preserve the exact validated bytes from the original, including formatting.
        original = stage / project[report["environment_file"]]["path"]
        store.reject_links(original)
        with original.open("rb") as stream:
            raw = stream.read(environment.MAX_BYTES + 1)
        if _digest(raw) != project[report["environment_file"]]["sha256"]:
            raise ValueError("导出环境清单时校验失败")
        add("environment.json", "inventory", raw)
        add("requirements.txt", "pins", _requirements(inventory))

    manifest = {
        "format": _FORMAT,
        "label": report["label"],
        "run": report["run"],
        "evidence": report["evidence"],
        "started": report["started"],
        "finished": report["finished"],
        "environment_file": report["environment_file"],
        "files": files,
        "expected_outputs": outputs,
    }
    raw = _json_bytes(manifest)
    if len(raw) > _MAX_MANIFEST:
        raise ValueError("材料清单超过 32 MiB，请减少本次登记的文件数量")
    digest = _digest(raw)
    _write(stage / "manifest.json", raw)
    _write(stage / "manifest.sha256", (digest + "  manifest.json\n").encode())
    checked = verify_bundle(stage, expected=digest, progress=progress, cancel=cancel)
    if not checked["valid"]:
        raise ValueError("导出后校验失败，已取消发布")
    for directory in [stage, *(p for p in stage.rglob("*") if p.is_dir())]:
        _stop(cancel)
        store.sync_directory_best_effort(directory)
    return {
        "target": str(target),
        "files": len(files),
        "project_files": len(project),
        "bytes": sum(row["size"] for row in files),
        "packages": report["packages"],
        "environment_saved": inventory is not None,
        "manifest_sha256": digest,
        "warnings": report["warnings"],
    }


def _valid_digest(value):
    return isinstance(value, str) and store.SHA.fullmatch(value) is not None


def _entry(row):
    return (
        isinstance(row, dict)
        and isinstance(row.get("path"), str)
        and len(row["path"]) < 32768
        and row["path"].count("/") < 256
        and _valid_digest(row.get("sha256"))
        and type(row.get("size")) is int
        and row["size"] >= 0
    )


def _validate_manifest(data):
    """Treat the portable manifest as untrusted, even with a matching sidecar."""
    if (
        not isinstance(data, dict)
        or data.get("format") != _FORMAT
        or not isinstance(data.get("files"), list)
        or not isinstance(data.get("expected_outputs"), list)
        or not data["expected_outputs"]
        or not isinstance(data.get("environment_file"), str)
        or not all(isinstance(data.get(k), str) and data[k] for k in ("run", "label"))
        or data.get("evidence") not in ("manual", "observed")
    ):
        raise ValueError("无效的实验材料清单")
    allowed = {"REPRODUCE.txt": "guide"}
    name = data["environment_file"]
    if name:
        allowed.update({"environment.json": "inventory", "requirements.txt": "pins"})
    scripts = 0
    for row in data["files"]:
        if (
            not _entry(row)
            or not isinstance(row.get("roles"), list)
            or not row["roles"]
            or not all(isinstance(role, str) for role in row["roles"])
        ):
            raise ValueError("材料条目无效")
        path, roles = row["path"], row["roles"]
        if path.startswith("project/"):
            if not set(roles) <= {"script", "input", "config"} or len(set(roles)) != len(roles):
                raise ValueError("无效的项目文件角色")
            scripts += "script" in roles
        elif path not in allowed or roles != [allowed[path]]:
            raise ValueError("材料文件位置无效")
    if not all(_entry(o) for o in data["expected_outputs"]):
        raise ValueError("输出条目无效")
    validate_paths([o["path"] for o in data["expected_outputs"]])
    validate_paths([row["path"] for row in data["files"]])
    rows = {row["path"]: row for row in data["files"]}
    if scripts != 1 or not allowed.keys() <= rows.keys():
        raise ValueError("材料缺少入口脚本、指引或依赖清单")
    if name:
        config = rows.get("project/" + name)
        if (
            not config
            or "config" not in config["roles"]
            or config["sha256"] != rows["environment.json"]["sha256"]
        ):
            raise ValueError("环境清单与登记配置不一致")
    return rows


def _read(path, limit):
    store.reject_links(path)
    if not path.is_file():
        raise ValueError("找不到材料清单或清单摘要")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("清单或清单摘要超过大小上限")
    return raw


def _state(path, row, cancel):
    try:
        store.reject_links(path)
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size != row["size"]:
            return "corrupt", None
        if store.sha256(path, cancel=cancel) != row["sha256"]:
            return "corrupt", None
        if store.signature(before) != store.signature(path.lstat()):
            return "corrupt", None
    except FileNotFoundError:
        return "missing", None
    except (ValueError, OSError):
        return "unavailable", None
    return "verified", store.signature(before)


def verify_bundle(target, *, expected=None, progress=None, cancel=None):
    """Verify all files in an offline directory. Optionally pin a trusted digest."""
    _stop(cancel)
    target = collect.absolute(target)
    if not target.is_dir():
        raise ValueError("请选择实验材料所在的目录")
    if expected is not None and not _valid_digest(expected):
        raise ValueError("请提供清单的完整 64 位 SHA-256")
    result = {
        "valid": False,
        "target": str(target),
        "verified": 0,
        "files": 0,
        "issues": [],
        "manifest_sha256": "",
        "pinned": expected is not None,
        "issue_count": 0,
    }

    def issue(path, state):
        result["issue_count"] += 1
        if len(result["issues"]) < 100:
            result["issues"].append({"path": path, "state": state})

    try:
        raw = _read(target / "manifest.json", _MAX_MANIFEST)
        digest = result["manifest_sha256"] = _digest(raw)
        if expected is not None and digest != expected.lower():
            issue("manifest.json", "mismatch")
            return result
        try:
            sidecar = _read(target / "manifest.sha256", 128)
        except (ValueError, OSError):
            issue("manifest.sha256", "invalid")
            return result
        if sidecar != (digest + "  manifest.json\n").encode():
            issue("manifest.sha256", "mismatch")
            return result
        rows = _validate_manifest(environment.parse_json(raw))
    except (ValueError, OSError):
        issue("manifest.json", "invalid")
        return result
    total = result["files"] = len(rows)
    verified = {}
    last = 0.0
    for index, (name, row) in enumerate(rows.items(), 1):
        _stop(cancel)
        state, signature = _state(target / name, row, cancel)
        if state == "verified":
            verified[name] = signature
            result["verified"] += 1
        else:
            issue(name, state)
        if progress and (index == total or time.monotonic() - last >= 0.25):
            progress("bundle", f"核对材料包 {index} / {total}", index, total)
            last = time.monotonic()

    # A rogue module beside the script can affect Python's import resolution.
    # Include undeclared files and refuse links anywhere, including extra folders.
    try:
        for path in collect.scan(target, cancel=cancel):
            name = path.relative_to(target).as_posix()
            if name in verified:
                if store.signature(path.lstat()) != verified.pop(name):
                    issue(name, "corrupt")
                    result["verified"] -= 1
            elif name not in rows and name not in {"manifest.json", "manifest.sha256"}:
                issue(name, "unexpected")
        for name in verified:
            issue(name, "missing")
            result["verified"] -= 1
        if (
            _read(target / "manifest.json", _MAX_MANIFEST) != raw
            or _read(target / "manifest.sha256", 128) != sidecar
        ):
            issue("manifest.json", "mismatch")
    except (ValueError, OSError, RecursionError):
        issue(".", "unavailable")
    _stop(cancel)
    result["valid"] = result["issue_count"] == 0
    return result
