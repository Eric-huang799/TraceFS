"""Keep installed data outside the one-file executable's temporary directory."""
import os
from pathlib import Path
import shutil
import tempfile
import time

from . import catalog, collect, record, store
from .restore import restore


def profile():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()/"AppData"/"Local")/"TraceFS"


def default_library(home, repo):
    if not repo or repo in (home/"work"/d/".tracefs" for d in ("desktop-demo","classroom","ubuntu-stage2")):
        return home/".tracefs"
    return repo


def _publish_sample(staged, target):
    # A newly populated sample directory may still be in use on Windows.
    for attempt in range(6):
        store.reject_links(staged)
        if store.reject_links(target) is not None:
            raise FileExistsError(f"样例目录已存在，未覆盖 {target}")
        try:
            staged.rename(target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.05)


def prepare(folder, resources=None):
    """Install the two pre-rendered examples once. Never run external Python."""
    base = collect.absolute(folder)
    repo = base/".tracefs"
    if (repo/"catalog.sqlite3").is_file():
        return repo
    if base.exists():
        raise ValueError(f"样例目录已存在，未覆盖。请先将它移到别处 {base}")
    assets = resources or Path(__file__).resolve().parents[1]/"samples"
    base.parent.mkdir(parents=True, exist_ok=True)
    names = ("plot.py", "scores.csv", "loss.png")
    with tempfile.TemporaryDirectory(dir=base.parent) as tmp:
        staged = Path(tmp)/"sample"
        library = staged/".tracefs"
        for label, version, source, env, run in (
            ("V1","V1","demo","local-A","L07"),
            ("V2","V2","demo","local-A","L08"),
            ("W1","V1","peer","local-B","W02"),
        ):
            directory = staged/source
            directory.mkdir(parents=True, exist_ok=True)
            for name in names:
                shutil.copyfile(assets/version/name, directory/name)
            # Store final paths so the sample can still be verified after relaunch.
            rows = ((name, *store.capture(library, directory/name, 64*store.BLOCK,timed=True)) for name in names)
            catalog.publish(library, str(base/source), label, env, rows)
            with catalog.catalog(library) as db:
                record.record(db, label, run, "plot.py", ["scores.csv"], [], ["loss.png"])
        with catalog.catalog(library) as db:
            result = restore(db, library, "V1", staged/"restored")
            if result["issues"] or result["verified"] != len(names):
                raise ValueError("演示文件校验失败")
        _publish_sample(staged, base)
    return repo
