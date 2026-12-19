"""Stress the Rust metadata index on the whole fixed C: volume.

The benchmark uses a fresh temporary profile, so the first ready time is a cold
scan.  A second DiskIndex instance on the same profile measures cache loading.
Queries are warmed once and then repeated seven times.  The Rust child's RSS is
sampled while it is running.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import tempfile
import threading
import time

import psutil

from .snapshot_scale import environment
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
        return self.peak


def wait_ready(index, timeout=900):
    started = time.perf_counter()
    last = None
    while time.perf_counter() - started < timeout:
        last = index.status()
        if last["ready"]:
            return last, round((time.perf_counter() - started) * 1000, 3)
        time.sleep(0.15)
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--root", default="C:\\")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = environment()
    roots = [Path(args.root)]
    with tempfile.TemporaryDirectory(prefix="tracefs-disk-stress-") as profile:
        profile = Path(profile)
        index = DiskIndex(profile, roots)
        sampler = ChildSampler(index)
        try:
            status, cold_ms = wait_ready(index)
            cold_peak = sampler.finish()
            report["cold"] = dict(status, ready_ms=cold_ms, child_peak_rss=cold_peak,
                                  cache_bytes=(index.cache.stat().st_size
                                               if index.cache.exists() else 0))
            report["queries"] = queries(index)
        finally:
            index.close()
        cached = DiskIndex(profile, roots)
        sampler = ChildSampler(cached)
        try:
            status, warm_ms = wait_ready(cached)
            report["cached"] = dict(status, ready_ms=warm_ms,
                                    child_peak_rss=sampler.finish())
            report["cached_queries"] = queries(cached)
        finally:
            cached.close()
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat(),
                  roots=[str(root) for root in roots])
    (out / "disk_index.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: report[k] for k in ("cold", "cached", "queries")},
                     ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
