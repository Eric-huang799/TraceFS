"""Stress the in-memory vector scorer beyond the 100k-vector release check.

Only SQLite storage, vector reads and cosine ranking are timed; no image or
text model is involved.  A memory guard prevents a test from driving the host
into swap, and skipped cases are recorded with the reason.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import tempfile
import time

import numpy as np
import psutil

from .snapshot_scale import environment, PeakSampler
from tracefs.visual_worker import Gallery


class Stub:
    width = 2048

    def encode(self, frames=(), text=""):
        return self.vector


def measure(n):
    available = psutil.virtual_memory().available
    estimate = n * Stub.width * 6 + 2 * 1024 ** 3
    if estimate > available:
        return dict(vectors=n, skipped=True,
                    reason=f"estimated {estimate / 2**30:.2f} GiB > available "
                           f"{available / 2**30:.2f} GiB")
    with tempfile.TemporaryDirectory(prefix=f"tracefs-vectors-{n}-") as tmp:
        folder = Path(tmp)
        path = folder / "data.sqlite3"
        stub = Stub()
        index = Gallery(path, folder, stub)
        rng = np.random.default_rng(7054)
        try:
            sampler = PeakSampler(interval=0.05)
            started = time.perf_counter()
            with index.db:
                for start in range(0, n, 1024):
                    vector = rng.standard_normal(
                        (min(1024, n - start), stub.width), dtype=np.float32
                    )
                    vector /= np.linalg.norm(vector, axis=1, keepdims=True)
                    stub.vector = vector[-1:].copy()
                    index.db.executemany(
                        "INSERT INTO vectors(sha,vec) VALUES(?,?)",
                        ((int(start + j).to_bytes(32, "little"), row.tobytes())
                         for j, row in enumerate(vector.astype("<f2"))),
                    )
                index.db.executemany(
                    "INSERT INTO files VALUES(?,?,?,?,?,?)",
                    ((str(folder / str(i)), 1, 0, "webp" if i % 4 == 0 else "png", i, 1)
                     for i in range(1, n + 1)),
                )
            build_ms = round((time.perf_counter() - started) * 1000, 3)
            build_peak = sampler.finish()
            index.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            index.page = lambda offset: index.last_search
            cold = index.search("synthetic")
            assert index.ranked[0][1][0] == n
            warm = []
            for _ in range(7):
                started = time.perf_counter()
                index.search("synthetic")
                warm.append(round((time.perf_counter() - started) * 1000, 3))
            matrix_mib = round(sum(block.nbytes for _, block in index.blocks) / 2 ** 20, 3)
            return dict(
                vectors=n,
                width=stub.width,
                build_ms=build_ms,
                build_peak_rss=build_peak,
                sqlite_mib=round(path.stat().st_size / 2 ** 20, 3),
                matrix_mib=matrix_mib,
                first_read_ms=cold["ms"],
                warm_ms=warm,
                median_warm_ms=statistics.median(warm),
                p95_warm_ms=sorted(warm)[max(0, round(len(warm) * 0.95) - 1)],
            )
        finally:
            index.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sizes", default="10000,100000,300000,500000")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sizes = [1000] if args.smoke else [int(x) for x in args.sizes.split(",") if x.strip()]
    report = environment()
    cases = []
    for n in sizes:
        try:
            case = measure(n)
        except Exception as exc:
            case = dict(vectors=n, skipped=True,
                        reason=f"{type(exc).__name__}: {exc}")
        cases.append(case)
        report.update(cases=cases)
        (out / "vector_scale.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("vectors", n, case.get("median_warm_ms"), case.get("skipped", ""), flush=True)
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat(),
                  cases=cases)
    (out / "vector_scale.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote", out / "vector_scale.json")


if __name__ == "__main__":
    main()
