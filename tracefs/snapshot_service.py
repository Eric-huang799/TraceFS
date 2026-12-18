"""Shared snapshot entry point for the quick launcher, CLI helpers and Agent/Skill."""
import os
from pathlib import Path

from . import bundled, catalog, collect, store
from .snapshot_naming import auto_label, unique_label


def resolve_library(home=None, repo=None):
    """Resolve an explicit repo, then TRACEFS_REPO, last desktop library, default."""
    home = Path(home) if home else bundled.profile()
    if repo:
        return Path(repo).expanduser().absolute()
    env = os.environ.get("TRACEFS_REPO")
    if env:
        return Path(env).expanduser().absolute()
    config = home / "desktop-library.txt"
    try:
        saved = Path(config.read_text(encoding="utf8").strip())
    except OSError:
        saved = None
    if (saved and saved.is_absolute() and saved.is_dir()
            and (saved / "catalog.sqlite3").is_file()
            and bundled.default_library(home, saved) == saved):
        return saved
    return home / ".tracefs"


def _existing_db(repo):
    return (Path(repo) / "catalog.sqlite3").is_file()


def auto_snapshot_label(repo, source):
    """Choose a readable, unused label for the folder without touching the archive."""
    base = auto_label(Path(str(source).rstrip("/\\")).name)
    if not _existing_db(repo):
        return base
    try:
        with catalog.catalog(repo) as db:
            return unique_label(db, base)
    except (ValueError, OSError):
        return base


def create_snapshot(source, repo=None, label="", *, home=None, best_effort=True,
                    limit=64 * store.BLOCK, progress=None, cancel=None):
    """Create one local snapshot through the shared core and include useful context."""
    source = collect.absolute(source)
    repo = resolve_library(home, repo)
    repo = Path(repo).resolve()
    if not source.is_dir():
        raise ValueError("请选择真实文件夹，链接与文件不能直接建快照")
    collect.separate(repo, source.resolve())

    requested = str(label or "").strip()
    chosen = requested or auto_snapshot_label(repo, source)
    try:
        result = catalog.snapshot(repo, source, chosen, "local", limit,
                                  best_effort=best_effort, progress=progress, cancel=cancel)
    except ValueError as exc:
        # A concurrent quick snapshot may have taken the pre-checked name.
        if requested or "快照名已存在" not in str(exc):
            raise
        try:
            with catalog.catalog(repo) as db:
                chosen = unique_label(db, auto_label(Path(str(source).rstrip("/\\")).name))
        except (ValueError, OSError):
            raise
        result = catalog.snapshot(repo, source, chosen, "local", limit,
                                  best_effort=best_effort, progress=progress, cancel=cancel)
    result["repo"] = str(repo)
    result["source"] = str(source)
    return result
