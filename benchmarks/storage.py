"""Compare two local TraceFS source trees with warm, same-volume snapshots and restores.

Run with --baseline OLD --candidate NEW --work-dir TEMP --output REPORT.json.
Trial zero warms each case and is retained only in the raw samples. Each tree
runs in a fresh interpreter with a disposable archive. Time snapshot() and the
large-file restore() separately, excluding independent checks and catalog open.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import sqlite3
from statistics import median
import subprocess
import sys
import tempfile
import time

MIB = 1024 ** 2


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(root):
    files = {p.relative_to(root).as_posix(): digest(p)
             for p in (root / "tracefs").rglob("*.py")}
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def populate(src, count, unique, size):
    src.mkdir()
    for i in range(count):
        path = src / f"group-{i // 128:04d}" / f"file-{i:06d}.bin"
        path.parent.mkdir(exist_ok=True)
        rng = random.Random(i % unique)
        with path.open("xb") as f:
            for offset in range(0, size, MIB):
                f.write(rng.randbytes(min(MIB, size - offset)))


def verify(repo, label, expected, size, unique, result):
    # Validate independently of the implementation's manifest and object readers.
    added = unique if label == "first" else 0
    counters = dict(files=len(expected), objects=unique, skipped=0, index_only=0,
                    new_objects=added, added_bytes=added * size)
    if any(result[key] != value for key, value in counters.items()):
        raise AssertionError(f"Unexpected snapshot counts: {result!r}")
    with closing(sqlite3.connect(repo / "catalog.sqlite3")) as db:
        rows = db.execute("""
            SELECT v.path, v.sha256, c.size, c.archived FROM versions v
            JOIN snapshots s ON v.snapshot=s.id JOIN contents c ON v.sha256=c.sha256
            WHERE s.label=?
        """, (label,))
        if {p: (sha, n, saved) for p, sha, n, saved in rows} != expected:
            raise AssertionError(f"Incorrect manifest for {label}")
    hashes = {sha for sha, _, _ in expected.values()}
    objects = {repo / "objects" / sha[:2] / sha[2:]: sha for sha in hashes}
    if len(objects) != unique or set((repo / "objects").glob("*/*")) != objects.keys():
        raise AssertionError("Incorrect object layout or deduplication")
    for path, sha in objects.items():
        if digest(path) != sha:
            raise AssertionError(f"Object content mismatch: {sha}")


def verify_restore(target, expected, result):
    if result["issues"] or result["verified"] != len(expected):
        raise AssertionError(f"Unexpected restore result: {result!r}")
    actual = {}
    for path in target.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise AssertionError(f"Unexpected link in restored tree: {path}")
        if not path.is_dir():
            actual[path.relative_to(target).as_posix()] = (digest(path), path.stat().st_size, 1)
    if actual != expected:
        raise AssertionError("Restored paths, SHA-256 or sizes differ from source")


def worker(tree, src, repo, case, size, unique):
    sys.path.insert(0, str(tree))
    from tracefs import catalog
    if Path(catalog.__file__).resolve() != tree / "tracefs" / "catalog.py":
        raise RuntimeError("Wrong TraceFS import")
    expected = {p.relative_to(src).as_posix(): (digest(p), p.stat().st_size, 1)
                for p in src.glob("*/*.bin")}
    samples = []
    for label in (("first", "rescan") if case == "small" else ("first",)):
        cpu = time.process_time_ns()
        start = time.perf_counter_ns()
        result = catalog.snapshot(repo, src, label, limit=max(64 * MIB, size))
        elapsed = time.perf_counter_ns() - start
        cost = time.process_time_ns() - cpu
        verify(repo, label, expected, size, unique, result)
        samples.append(dict(case=f"{case}.{label}", files=len(expected), size=size,
                            verified_objects=unique, ms=elapsed / 1e6, cpu_ms=cost / 1e6))
    if case.endswith("MiB"):
        from tracefs.restore import restore
        target = repo.parent / "restored"
        with catalog.catalog(repo) as db:
            cpu = time.process_time_ns()
            start = time.perf_counter_ns()
            result = restore(db, repo, "first", target)
            elapsed = time.perf_counter_ns() - start
            cost = time.process_time_ns() - cpu
        verify_restore(target, expected, result)
        samples.append(dict(case=f"{case}.restore", files=len(expected), size=size,
                            verified_objects=result["verified"], ms=elapsed / 1e6, cpu_ms=cost / 1e6))
    print(json.dumps(samples))


def run_case(args, trees, case, count, unique, size):
    with tempfile.TemporaryDirectory(prefix="tracefs-storage-", dir=args.work_dir) as base:
        src = Path(base) / "source"
        populate(src, count, unique, size)
        order = list(trees)
        for trial in range(args.trials + 1):
            print(f"{case} {trial}/{args.trials}", flush=True)
            for position, variant in enumerate(order if trial % 2 else order[::-1], 1):
                with tempfile.TemporaryDirectory(dir=base) as td:
                    cmd = [sys.executable, "-I", "-B", "-S", "-X", "utf8",
                           str(Path(__file__).resolve()), "--worker", str(trees[variant]),
                           str(src), str(Path(td) / "repo"), case, str(size), str(unique)]
                    rows = json.loads(subprocess.check_output(cmd, cwd=td))
                    for row in rows:
                        if row["files"] != count:
                            raise AssertionError("Missing source files")
                        yield dict(variant=variant, trial=trial, position=position, **row)


def summarize(samples):
    summary = {}
    for case in dict.fromkeys(s["case"] for s in samples):
        data = [s for s in samples if s["case"] == case and s["trial"] > 0]
        old, new = (median(s["ms"] for s in data if s["variant"] == key)
                    for key in ("baseline", "candidate"))
        summary[case] = dict(baseline_ms=round(old, 3), candidate_ms=round(new, 3),
                             elapsed_reduction_pct=round((1 - new / old) * 100, 2))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "work-dir", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--trials", type=int, default=4)
    parser.add_argument("--small-count", type=int, default=128, help="0 skips small files")
    parser.add_argument("--sizes-mib", nargs="*", type=int, default=[2, 8, 16, 32, 64],
                        help="One file per size, empty list skips this workload")
    args = parser.parse_args()
    trees = dict(baseline=args.baseline.resolve(), candidate=args.candidate.resolve())
    if any(not (tree / "tracefs" / "catalog.py").is_file() for tree in trees.values()):
        parser.error("Each source root must contain tracefs/catalog.py")
    if args.trials < 1 or args.small_count < 0 or any(n <= 0 for n in args.sizes_mib):
        parser.error("Trials and file sizes must be positive, small-count nonnegative")
    if not args.small_count and not args.sizes_mib:
        parser.error("Select at least one workload")
    if args.output.exists():
        parser.error("Choose a new output filename")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cases = []
    if n := args.small_count:
        cases += [("small", n, n, 4096), ("duplicates", n, max(1, n // 16), 4096)]
    cases += [(f"{n}MiB", 1, 1, n * MIB) for n in dict.fromkeys(args.sizes_mib)]
    report = dict(started=datetime.now(timezone.utc).isoformat(), os=platform.platform(),
                  logical_cpus=os.cpu_count(), python=platform.python_version(),
                  sqlite=sqlite3.sqlite_version, trials=args.trials, warmup_trial=0,
                  source_sha256={k: fingerprint(v) for k, v in trees.items()})
    samples = [row for case in cases for row in run_case(args, trees, *case)]
    report.update(samples=samples, medians=summarize(samples))
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    print(json.dumps(report["medians"], indent=2))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(*map(Path, sys.argv[2:5]), sys.argv[5], *map(int, sys.argv[6:8]))
    else:
        main()
