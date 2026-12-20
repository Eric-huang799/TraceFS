"""Preflight every path and object. Copy only into a fresh directory."""
from pathlib import Path, PureWindowsPath
import hashlib
import json
import os
import re
import tempfile

from . import catalog, collect, store
from .maintenance import maintenance
from .ops import OperationCancelled


def validate_paths(paths):
    seen, files = {}, set()
    for name in paths:
        parts = name.split("/")
        for i, part in enumerate(parts):
            if (part in {"", ".", ".."} or part.endswith((" ", "."))
                    or any(c in '<>:"\\|?*' or ord(c) < 32 for c in part)
                    or PureWindowsPath(part).is_reserved()):
                raise ValueError(f"不安全的相对路径 {name}")
            prefix = "/".join(parts[:i+1])
            key = prefix.casefold()
            leaf = i + 1 == len(parts)
            if key in seen and (seen[key] != prefix or key in files or leaf):
                raise ValueError(f"目标路径冲突 {seen[key]} / {name}")
            seen[key] = prefix
            if leaf:
                files.add(key)


def host_source(db, snap):
    if not snap["environment"].startswith("wsl:"):
        return Path(snap["root"])
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mounted_sources'").fetchone():
        row = db.execute("SELECT host_path FROM mounted_sources WHERE snapshot=?", (snap["id"],)).fetchone()
        if row:
            return Path(row[0])
    # Older databases have no saved mapping. Conservatively guard the standard drive mount.
    m = re.fullmatch(r"/mnt/([a-zA-Z])(?:/(.*))?", snap["root"], re.S)
    return Path(m[1]+":/", m[2] or "") if m else None


def manifest_key(db, repo, snap, target, file, rows, cancel=None):
    stat = (repo/"catalog.sqlite3").stat()
    identity = catalog.library_id(db,repo)
    key = [str(repo.resolve()), stat.st_dev, stat.st_ino, identity, dict(snap),
           str(target.resolve()), file]
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode())
    for index, row in enumerate(rows):
        if cancel is not None and index % 1000 == 0 and cancel.is_set():
            raise OperationCancelled()
        digest.update(json.dumps(list(row), separators=(",",":")).encode())
    return digest.hexdigest()


def restore(db, repo, label, destination, dry_run=False, file=None, expected=None,
            progress=None, cancel=None):
    with maintenance(repo):
        return _restore(db, repo, label, destination, dry_run, file, expected,
                        progress=progress, cancel=cancel)


def _restore(db, repo, label, destination, dry_run=False, file=None, expected=None,
             progress=None, cancel=None):
    def stopped():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    stopped()
    if not db.in_transaction:
        db.execute("BEGIN")
    snap = catalog.by_label(db, label)
    target = collect.absolute(destination)
    collect.separate(repo.resolve(), target.resolve())
    src = host_source(db, snap)
    if src is not None and target.resolve().is_relative_to(src.resolve()):
        source = src.resolve()
        if source.parent != source:
            raise ValueError("请选择快照源目录之外的新目录")
    if target.exists():
        raise ValueError(f"目标已存在，请换一个新目录 {target}")
    if not target.parent.is_dir():
        raise ValueError(f"目标的父目录不存在 {target.parent}")
    if file is not None:
        if not snap["environment"].startswith("wsl:"):
            file = file.replace("\\", "/")
        validate_paths([file])
    rows = catalog.manifest(db, snap["id"], file)
    if file is not None and not rows:
        raise ValueError(f"快照 {label} 中未找到 {file}")
    paths = [row["path"] for row in rows]
    validate_paths(paths)
    stamp = manifest_key(db, repo, snap, target, file, rows, cancel=cancel)
    if expected is not None and stamp != expected:
        raise ValueError("归档库、清单或目标已变化，请重新预检")
    checked, issues = {}, []
    total = len(rows)
    for index, row in enumerate(rows, 1):
        stopped()
        if progress is not None:
            progress("verify", f"正在校验归档对象 {index}/{total}", index, total)
        digest = row["sha256"]
        if digest not in checked:
            checked[digest] = store.check(repo, digest, row["archived"], cancel=cancel)
        if checked[digest] != "verified":
            issues.append(dict(path=row["path"], problem=checked[digest], sha256=digest))
    report = dict(label=label, target=str(target), dry_run=dry_run, paths=paths, file=file,
                  verified=0, issues=issues, manifest_key=stamp)
    if issues or dry_run:
        return report

    # Keep a private staging directory next to the destination on the same volume.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".tracefs-") as tmp:
        stage = collect.absolute(tmp) / "files"
        stage.mkdir()
        for index, row in enumerate(rows, 1):
            stopped()
            if progress is not None:
                progress("restore", f"正在恢复 {index}/{total}", index, total)
            obj = store.object_path(repo, row["sha256"])
            out = stage / row["path"]
            out.parent.mkdir(exist_ok=True, parents=True)
            store.reject_links(out)
            store.reject_links(obj)
            with obj.open("rb") as src:
                if store.try_native(obj, src, out, row["size"], cancel):
                    store._sync_file(out)
                else:
                    with out.open("xb") as dest:
                        store.stream(src, dest, cancel)
                        dest.flush()
                        os.fsync(dest.fileno())
            if store.sha256(out, cancel=cancel) != row["sha256"]:
                raise ValueError(f"恢复后校验失败 {row['path']}")
            report["verified"] += 1
        # File data is durable per object above.  Persist the staged directory
        # entries too where the filesystem supports directory flushing.
        for directory in [stage, *(path for path in stage.rglob("*") if path.is_dir())]:
            stopped()
            store.sync_before_commit(directory)
        stopped()
        store.reject_links(target)
        if target.exists():
            raise ValueError(f"目标已存在 {target}")
        stage.rename(target)
        store.sync_directory_best_effort(target.parent)
    return report
