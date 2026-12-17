"""Scan only an explicitly selected tree. Never follow directory links."""
import os
from pathlib import Path

from .ops import OperationCancelled
from .store import reject_links

# Reparse points, offline files and files that would trigger cloud recall.
SKIP_ATTRS = 0x400 | 0x1000 | 0x40000 | 0x400000


def absolute(path):
    path = Path(path).expanduser()
    if ".." in path.parts:
        raise ValueError("请使用不含 .. 的路径")
    path = path.absolute()
    reject_links(path)
    return path


def separate(repo, root):
    if root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("归档库和工作目录不能相互包含")


def scan(root, *, best_effort=False, exclude=(), skipped=None, cancel=None):
    """Yield regular files under root.

    Strict mode (default) raises on links or unreadable entries, preserving the
    all-or-nothing snapshot contract.  best_effort skips links, unreadable
    directories/files and offline placeholders, appending (relative path,
    reason) to skipped.  Entries in exclude are omitted entirely (used for the
    archive repository itself when it lives inside the snapshotted root).
    Setting cancel aborts with OperationCancelled between entries.
    """
    root = Path(root)
    excluded = {os.path.normcase(str(Path(item))) for item in exclude}

    def stopped():
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()

    def note(path, reason):
        if skipped is None:
            return
        try:
            name = Path(path).relative_to(root).as_posix()
        except ValueError:
            name = str(path)
        skipped.append((name, reason[:240]))

    def walk(directory):
        stopped()
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda e: e.name)
        except OSError as exc:
            if not best_effort:
                raise
            note(directory, f"无法读取目录：{exc.strerror or exc}")
            return
        for entry in children:
            stopped()
            path = Path(entry.path)
            if os.path.normcase(str(path)) in excluded:
                continue
            try:
                link = entry.is_symlink() or (
                    getattr(entry, "is_junction", None) and entry.is_junction())
            except OSError as exc:
                if not best_effort:
                    raise
                note(path, f"无法读取属性：{exc.strerror or exc}")
                continue
            if link:
                if best_effort:
                    note(path, "链接或联接点，未跟随")
                    continue
                raise ValueError(f"发现链接或联接点，已取消本次快照 {path}")
            if best_effort:
                try:
                    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                except OSError as exc:
                    note(path, f"无法读取属性：{exc.strerror or exc}")
                    continue
                if attributes & SKIP_ATTRS:
                    note(path, "链接、脱机或占位文件，未读取")
                    continue
            try:
                directory_entry = entry.is_dir(follow_symlinks=False)
            except OSError as exc:
                if not best_effort:
                    raise
                note(path, f"无法读取属性：{exc.strerror or exc}")
                continue
            if directory_entry:
                yield from walk(path)
                continue
            yield path

    yield from walk(root)
