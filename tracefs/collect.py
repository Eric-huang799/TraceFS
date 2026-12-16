"""Scan only an explicitly selected tree. Never follow directory links."""
import os
from pathlib import Path

from .store import reject_links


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


def scan(root):
    with os.scandir(root) as entries:
        children = sorted(entries, key=lambda e: e.name)
    for entry in children:
        path = Path(entry.path)
        if entry.is_symlink() or path.is_junction():
            raise ValueError(f"发现链接或联接点，已取消本次快照 {path}")
        if entry.is_dir(follow_symlinks=False):
            yield from scan(path)
        else:
            yield path
