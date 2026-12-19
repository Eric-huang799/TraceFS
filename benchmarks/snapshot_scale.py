"""Stress the archive path with real files: many files, duplicates and large files.

This is deliberately separate from ``benchmarks.disk`` (which compares Windows
and WSL on small/medium workloads).  All fixtures are generated in private
temporary trees and removed afterwards.  Every timing is a monotonic-clock wall
measurement; ``peak_rss`` is sampled from this process while the operation runs.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import tempfile
import threading
import time

import psutil

from tracefs import catalog, store
from tracefs.restore import restore
from tracefs.search import search
from tracefs.trace import trace

MiB = 1024 ** 2
GiB = 1024 ** 3


def environment():
    cpu = platform.processor()
    if os.name == "nt":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    result = dict(
        started=datetime.now(timezone.utc).isoformat(),
        cpu=cpu,
        logical=os.cpu_count(),
        os=platform.platform(),
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        ram_bytes=psutil.virtual_memory().total,
    )
    try:
        result["physical"] = psutil.cpu_count(logical=False)
    except Exception:
        pass
    return result


class PeakSampler:
    """Sample RSS in a background thread so a single huge batch is still seen."""

    def __init__(self, interval=0.02):
        self.interval = interval
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        process = psutil.Process()
        while not self._stop.is_set():
            try:
                self.peak = max(self.peak, process.memory_info().rss)
            except (psutil.Error, OSError):
                pass
            self._stop.wait(self.interval)

    def finish(self):
        self._stop.set()
        self._thread.join(2)
        return self.peak


def content(case, index, unique, size):
    key = index % unique
    prefix = f"{case}:{key:09d}\n".encode()
    return (prefix * (size // len(prefix) + 1))[:size]


def make_files(root, n, unique, size=4096, case="files"):
    expected = {}
    unique_data = [content(case, i, unique, size) for i in range(min(unique, n))]
    writer_start = time.perf_counter()
    for i in range(n):
        relative = f"group-{i // 1000:03d}/file-{i:06d}.dat"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = unique_data[i % unique]
        path.write_bytes(data)
        expected[relative] = hashlib.sha256(data).hexdigest()
    return expected, (time.perf_counter() - writer_start)


def timed(operation):
    started = time.perf_counter()
    result = operation()
    return result, round((time.perf_counter() - started) * 1000, 3)


def snapshot_case(base, name, n, unique, size=4096):
    root = base / ("source-" + name)
    root.mkdir(parents=True)
    expected, generation_ms = make_files(root, n, unique, size, name)
    repo = base / ("repo-" + name)
    with tempfile.TemporaryDirectory(dir=base) as td:
        result = {}
        sampler = PeakSampler()
        snap, ms = timed(lambda: catalog.snapshot(repo, root, "A"))
        result["first"] = dict(snap, ms=ms, peak_rss=sampler.finish())
        sampler = PeakSampler()
        again, ms = timed(lambda: catalog.snapshot(repo, root, "B"))
        result["rescan"] = dict(again, ms=ms, peak_rss=sampler.finish())
        dest = Path(td) / "restored"
        with catalog.catalog(repo) as db:
            sampler = PeakSampler()
            restored, ms = timed(lambda: restore(db, repo, "A", dest))
            result["restore"] = dict(restored, ms=ms, peak_rss=sampler.finish())
            result["restore"]["files_on_disk"] = sum(
                1 for path in dest.rglob("*") if path.is_file()
            )
            first_sha = next(iter(expected.values()))
            traced, ms = timed(lambda: trace(db, repo, first_sha))
            result["trace"] = dict(runs=len(traced["runs"]), ms=ms)
            found, ms = timed(lambda: search(db, "ext:dat", count=True))
            result["search"] = dict(total=found["count"], ms=ms)
        result.update(
            name=name,
            files=n,
            unique=unique,
            size=size,
            generation_ms=round(generation_ms * 1000, 3),
            db_bytes=(repo / "catalog.sqlite3").stat().st_size,
            expected_versions=n,
        )
        if result["first"]["files"] != n or result["restore"]["verified"] != n:
            raise AssertionError(result)
        return result


def large_cases(base):
    results = []
    for size in (64 * MiB, 64 * MiB + 1, 256 * MiB, GiB):
        name = f"{size // MiB}MiB" + ("+1" if size % MiB else "")
        root = base / ("large-" + name)
        root.mkdir()
        path = root / "payload.bin"
        block = b"tracefs-large-file-stress\n" * 40960
        with path.open("wb") as stream:
            remaining = size
            while remaining:
                stream.write(block[: min(len(block), remaining)])
                remaining -= min(len(block), remaining)
        repo = base / ("repo-large-" + name)
        sampler = PeakSampler()
        snap, ms = timed(lambda: catalog.snapshot(repo, root, "L"))
        result = dict(
            name=name,
            bytes=size,
            ms=ms,
            peak_rss=sampler.finish(),
            files=snap["files"],
            index_only=snap["index_only"],
            objects=snap["objects"],
            added_bytes=snap["added_bytes"],
        )
        with catalog.catalog(repo) as db:
            sha = store.sha256(path)
            dest = base / ("restore-large-" + name)
            try:
                result["restore"] = restore(db, repo, "L", dest)
            except Exception as exc:
                result["restore_error"] = str(exc)
            result["trace"] = trace(db, repo, sha)["archive"]
        results.append(result)
        shutil.rmtree(root, ignore_errors=True)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scales", default="10000,50000,100000")
    parser.add_argument("--dedupe", default="50000:1000",
                        help="n:unique case, or an empty string to skip")
    parser.add_argument("--no-large", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = environment()
    cases = []
    dedupe = []
    try:
        if args.smoke:
            scales = [1000]
            dedupe_spec = ""
        else:
            scales = [int(x) for x in args.scales.split(",") if x.strip()]
            dedupe_spec = args.dedupe
        base = Path(tempfile.mkdtemp(prefix="tracefs-scale-"))
        try:
            for n in scales:
                result = snapshot_case(base, f"files-{n}", n, n)
                cases.append(result)
                print("snapshot", n, result["first"]["ms"], flush=True)
            if dedupe_spec:
                n, unique = map(int, dedupe_spec.split(":"))
                result = snapshot_case(base, f"dedupe-{n}-{unique}", n, unique)
                dedupe.append(result)
                print("dedupe", n, unique, result["first"]["ms"], flush=True)
            large = [] if args.no_large or args.smoke else large_cases(base)
        finally:
            shutil.rmtree(base, ignore_errors=True)
    finally:
        pass
    report.update(
        finished=datetime.now(timezone.utc).isoformat(),
        complete=True,
        cases=cases,
        dedupe=dedupe,
        large=large if "large" in locals() else [],
        current_rss=psutil.Process().memory_info().rss,
    )
    (out / "snapshot_scale.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote", out / "snapshot_scale.json")


if __name__ == "__main__":
    main()
