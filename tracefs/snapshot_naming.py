"""Shared human-readable snapshot labels for the desktop, CLI and quick entry."""
from datetime import datetime
from pathlib import Path
import re

LABEL_LIMIT = 64
STEM_LIMIT = 44
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def clean_stem(value):
    stem = _INVALID.sub("-", str(value or ""))
    stem = re.sub(r"\s+", " ", stem).strip(" .-")
    if not stem:
        return "snapshot"
    return stem[:STEM_LIMIT].rstrip(" .-") or "snapshot"


def auto_label(folder_name, now=None):
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"{clean_stem(folder_name)}-{stamp}"


def unique_label(db, base):
    """Return the first unused label, using -2..-10 for collisions."""
    base = base[:LABEL_LIMIT]
    for index in range(1, 11):
        suffix = "" if index == 1 else f"-{index}"
        candidate = base[:LABEL_LIMIT - len(suffix)] + suffix
        if db is None or not db.execute(
                "SELECT 1 FROM snapshots WHERE label=?", (candidate,)).fetchone():
            return candidate
    raise ValueError("同名快照已存在，请在主程序里重命名后再试")


def label_for_path(source, now=None):
    return auto_label(Path(str(source).rstrip("/\\")).name, now)
