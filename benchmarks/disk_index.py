"""Measure the Rust metadata index on --root or a private --smoke fixture.

The benchmark uses a fresh temporary profile, so the first ready time is a cold
scan.  A second DiskIndex instance on the same profile measures cache loading.
The first observed cached status and first completed probe are measured
separately from full rescan completion. Queries are warmed once and repeated
seven times. The Rust child's RSS is sampled when psutil is installed.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import tempfile
import threading
import time

try:
    import psutil
except ImportError:  # Allow the smoke test to run in a core-only installation.
    psutil = None

from tracefs.disk import DiskIndex

QUERIES = [
    ("ext:png", "ext:png"),
    ("ext:jpg;png", "ext:jpg;png"),
    ("name loss.png", "file:loss.png"),
    ("name report ext:png", "report ext:png"),
    ("path workspace ext:py", "path:deepseek-harness ext:py"),
    ("large files", "size:>1gb"),
    ("pdf by date", "dm:2026-01-01..2026-12-31 ext:pdf"),
]


class ChildSampler:
    def __init__(self, index):
        self.index = index
        self.peak = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        if psutil is None:
            return
        while not self.stop.is_set():
            child = self.index.child
            if child is not None and child.poll() is None:
                try:
                    self.peak = max(self.peak, psutil.Process(child.pid).memory_info().rss)
                except (psutil.Error, OSError):
                    pass
            self.stop.wait(0.05)

    def finish(self):
        self.stop.set()
        self.thread.join(2)
        return self.peak or None


def wait_ready(index, timeout=900):
    started = time.perf_counter()
    last = None
    cache_visible_ms = cache_first_query_ms = None
    cache_query_before_ready = False
    while time.perf_counter() - started < timeout:
        last = index.status()
        observed = round((time.perf_counter() - started) * 1000, 3)
        if last["cached"] and cache_visible_ms is None:
            cache_visible_ms = observed
            # A tiny tree may finish before the first poll. Do not claim a
            # query used the uncalibrated cache if the reply was already ready.
            probe = index.query("ext:png", limit=1)
            cache_first_query_ms = round((time.perf_counter() - started) * 1000, 3)
            cache_query_before_ready = not bool(probe["ready"])
        if last["ready"]:
            return dict(last, ready_ms=observed, cache_visible_ms=cache_visible_ms,
                        cache_first_query_ms=cache_first_query_ms,
                        cache_query_before_ready=cache_query_before_ready)
        time.sleep(0.01 if observed < 1000 else 0.1)
    raise TimeoutError(f"disk index did not become ready: {last}")


def queries(index):
    result = []
    for name, expression in QUERIES:
        index.query(expression)
        samples = []
        total = 0
        for _ in range(7):
            started = time.perf_counter()
            answer = index.query(expression)
            samples.append(round((time.perf_counter() - started) * 1000, 3))
            total = answer["total"]
        result.append(dict(name=name, expression=expression, total=total, ms=samples,
                           median_ms=statistics.median(samples),
                           p95_ms=sorted(samples)[6], max_ms=max(samples)))
    return result


def measure(profile, roots):
    index = DiskIndex(profile, roots)
    previous_bytes = index.cache.stat().st_size if index.cache.is_file() else 0
    try:
        sampler = ChildSampler(index)
        try:
            status = wait_ready(index)
        finally:
            peak = sampler.finish()
        status.update(child_peak_rss=peak, cache_bytes_before=previous_bytes,
                      cache_bytes=index.cache.stat().st_size if index.cache.is_file() else 0)
        timings = queries(index)
    finally:
        index.close()
    status["stderr"] = list(index.stderr)
    return status, timings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--root", type=Path, help="Explicit directory or volume to scan")
    scope.add_argument("--smoke", action="store_true", help="Use only generated temporary files")
    args = parser.parse_args()
    if args.root is not None and not args.root.is_dir():
        parser.error("--root must be an existing directory")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if psutil is None:
        report = dict(started=datetime.now(timezone.utc).isoformat())
    else:
        from .snapshot_scale import environment
        report = environment()
    with tempfile.TemporaryDirectory(prefix="tracefs-disk-stress-") as tmp:
        profile = Path(tmp) / "profile"
        if args.smoke:
            root = Path(tmp) / "fixture"
            root.mkdir()
            for group in range(8):
                folder = root / f"group-{group}"
                folder.mkdir()
                for filename in ("loss.png", "report.png", "input.jpg", "notes.pdf"):
                    (folder / filename).touch()
        else:
            root = args.root.resolve()
        roots = [root]
        report["cold"], report["queries"] = measure(profile, roots)
        report["cached"], report["cached_queries"] = measure(profile, roots)
        if args.smoke:
            for phase in ("cold", "cached"):
                report[phase]["roots"] = ["<smoke>"]
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat(),
                  smoke=args.smoke, roots=report["cold"]["roots"])
    (out / "disk_index.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: report[k] for k in ("cold", "cached", "queries")},
                     ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
