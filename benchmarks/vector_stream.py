"""Dorian's bounded 512-row Gallery scorer on the synthetic vector_scale dataset.

Both queries read vectors from SQLite. The second can reuse candidates, the query
vector and OS file cache. Neither is a full-matrix cache hit. Do not compare these
times directly to vector_scale's seven warm runs. No model or photos are loaded.
"""

import argparse
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

if __name__ == "__main__":
    # Only the dedicated benchmark process sets thread limits, before importing NumPy.
    for key in (
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OMP_NUM_THREADS",
        "BLIS_NUM_THREADS",
    ):
        os.environ[key] = "1"

import numpy as np
import psutil

from tracefs.visual_worker import Gallery

from .snapshot_scale import PeakSampler, environment
from .vector_scale import Stub

MiB = 2**20
RESERVE = 2048 * MiB
SEED = 7054
COMMIT_ROWS = 16384


class StreamStub(Stub):
    tier = "Dorian"


class InsufficientResources(Exception):
    pass


def guard(folder, n, remaining=0):
    # Candidate tuples, paths, sorting and scores still grow with n. Keep space
    # for each FP16 blob, SQLite pages/indices and one bounded WAL transaction.
    ram = RESERVE + 256 * MiB + n * 2048
    disk = RESERVE + 256 * MiB + remaining * (2 * Stub.width + 2048)
    for name, need, free in (
        ("RAM", ram, psutil.virtual_memory().available),
        ("temporary disk", disk, shutil.disk_usage(folder).free),
    ):
        if free < need:
            raise InsufficientResources(
                f"{name}: need {need / MiB:.1f} MiB, available {free / MiB:.1f} MiB"
            )


def timed(work):
    process = psutil.Process()
    before = process.memory_info().rss
    sampler = PeakSampler(interval=0.02)
    try:
        start = time.perf_counter()
        value = work()
        ms = round((time.perf_counter() - start) * 1000, 3)
    finally:
        peak = sampler.finish()
    return value, ms, max(peak, before, process.memory_info().rss)


def populate(index, n):
    # Keep the same random draws, normalization, SHA placeholders and IDs as
    # vector_scale. Smaller transactions bound WAL space on the temporary disk.
    rng = np.random.default_rng(SEED)
    for base in range(0, n, COMMIT_ROWS):
        guard(index.root, n, n - base)
        with index.db:
            for start in range(base, min(base + COMMIT_ROWS, n), 1024):
                rows = rng.standard_normal(
                    (min(1024, n - start), Stub.width), dtype=np.float32
                )
                rows /= np.linalg.norm(rows, axis=1, keepdims=True)
                index.encoder.vector = rows[-1:].copy()
                index.db.executemany(
                    "INSERT INTO vectors(sha,vec) VALUES(?,?)",
                    (
                        ((start + j).to_bytes(32, "little"), row.tobytes())
                        for j, row in enumerate(rows.astype("<f2"))
                    ),
                )
    for base in range(0, n, COMMIT_ROWS):
        guard(index.root, n)
        with index.db:
            index.db.executemany(
                "INSERT INTO files VALUES(?,?,?,?,?,?)",
                (
                    (
                        str(index.root / str(i)),
                        1,
                        0,
                        "webp" if i % 4 == 0 else "png",
                        i,
                        1,
                    )
                    for i in range(base + 1, min(base + COMMIT_ROWS, n) + 1)
                ),
            )
    if index.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        raise RuntimeError("SQLite checkpoint did not finish")


def query(index, n):
    guard(index.root, n)
    if not index.low_memory or index.blocks or index.last_id:
        raise RuntimeError("Dorian streaming mode is required")
    result, wall, peak = timed(lambda: index.search("synthetic"))
    if result["count"] != n or len(index.ranked) != n:
        raise RuntimeError("incomplete ranking")
    score, row = index.ranked[0]
    if row[0] != n or not score >= 0.999 or result["rows"][0]["path"] != str(n):
        raise RuntimeError("query did not retrieve its source vector")
    if index.blocks or index.last_id:
        raise RuntimeError("unexpected retained vector blocks")
    return {
        "ms": result["ms"],
        "rank_ms": result["rank_ms"],
        "wall_ms": wall,
        "peak_rss": peak,
        "top1": row[0],
        "score": score,
    }


def measure(n):
    if n <= 0:
        raise ValueError("size must be positive")
    with tempfile.TemporaryDirectory(prefix="tracefs-stream-") as tmp:
        folder = Path(tmp)
        guard(folder, n, n)
        path = folder / "data.sqlite3"
        encoder = StreamStub()
        writer = Gallery(path, folder, encoder)
        try:
            _, build_ms, build_peak = timed(lambda: populate(writer, n))
        finally:
            writer.close()
        # Reopen in production read-only mode. It returns metadata without trying
        # to decode image pixels for the synthetic filenames.
        reader = Gallery(path, folder, encoder, read_only=True)
        try:
            first = query(reader, n)
            repeat = query(reader, n)
            return {
                "vectors": n,
                "width": encoder.width,
                "skipped": False,
                "build_ms": build_ms,
                "build_peak_rss": build_peak,
                "sqlite_mib": round(path.stat().st_size / MiB, 3),
                "first_read_ms": first["ms"],
                "repeat_read_ms": repeat["ms"],
                "first_top1": first["top1"],
                "repeat_top1": repeat["top1"],
                "first": first,
                "repeat": repeat,
                "resident_blocks": len(reader.blocks),
                "matrix_mib": sum(b.nbytes for _, b in reader.blocks) / MiB,
                "query_peak_rss": max(first["peak_rss"], repeat["peak_rss"]),
            }
        finally:
            reader.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sizes", default="1000000")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    try:
        sizes = [1000] if args.smoke else [int(s) for s in args.sizes.split(",")]
    except ValueError:
        parser.error("sizes must be comma-separated integers")
    if any(n <= 0 for n in sizes):
        parser.error("sizes must be positive")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = dict(
        environment(),
        tier="Dorian",
        seed=SEED,
        numpy=np.__version__,
        blas_threads_requested=1,
        stream_rows=512,
        rss_sample_ms=20,
        note=__doc__.strip(),
        cases=[],
    )
    for n in sizes:
        try:
            case = measure(n)
        except InsufficientResources as exc:
            case = {"vectors": n, "skipped": True, "reason": str(exc)}
        report["cases"].append(case)
        print(
            "vectors",
            n,
            case.get("first_read_ms"),
            case.get("repeat_read_ms"),
            case.get("reason", ""),
            flush=True,
        )
    report.update(
        complete=not any(c["skipped"] for c in report["cases"]),
        finished=datetime.now(UTC).isoformat(),
    )
    (out / "vector_stream.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return 0 if report["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
