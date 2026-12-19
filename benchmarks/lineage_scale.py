"""Stress the content-addressed lineage graph with long chains of recorded runs."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import time

from .snapshot_scale import environment, PeakSampler

from tracefs import catalog, lineage, record

MiB = 1024 ** 2


def rows_for(n):
    script = "pipeline.py"
    yield script, hashlib.sha256(script.encode()).hexdigest(), len(script), False
    for i in range(n + 1):
        path = f"data/f{i:06d}.csv"
        yield path, hashlib.sha256(path.encode()).hexdigest(), len(path), False


def measure(n):
    base = Path(tempfile.mkdtemp(prefix=f"tracefs-lineage-{n}-"))
    repo = base / "library"
    try:
        rows = list(rows_for(n))
        build_start = time.perf_counter()
        catalog.publish(repo, str(base / "offline"), "M", "synthetic", rows)
        publish_ms = round((time.perf_counter() - build_start) * 1000, 3)
        sampler = PeakSampler()
        with catalog.catalog(repo) as db:
            run_start = time.perf_counter()
            for i in range(n):
                record.record(
                    db, "M", f"R{i}", "pipeline.py",
                    [f"data/f{i:06d}.csv"], [], [f"data/f{i+1:06d}.csv"],
                )
            build_ms = round((time.perf_counter() - run_start) * 1000, 3)
            build_peak = sampler.finish()
            digits = [hashlib.sha256(f"data/f{i:06d}.csv".encode()).hexdigest()
                      for i in (0, n - 1, n)]
            first, middle, last = digits
            result = dict(
                nodes=n + 2,
                runs=n,
                edges=n * 2,
                publish_ms=publish_ms,
                runs_build_ms=build_ms,
                build_peak_rss=build_peak,
                db_bytes=(repo / "catalog.sqlite3").stat().st_size,
            )
            # Repeat the same query sequence; the graph is derived from SQLite.
            samples = dict(upstream=[], descendants=[], depth10=[], depth100=[],
                           compare=[])
            qsampler = PeakSampler()
            for _ in range(3):
                for key, work in (
                    ("upstream", lambda: lineage.lineage(db, last, "upstream")),
                    ("descendants", lambda: lineage.lineage(db, first, "downstream")),
                    ("depth10", lambda: lineage.trace_ancestors(db, last, depth=10)),
                    ("depth100", lambda: lineage.trace_ancestors(db, last, depth=100)),
                    ("compare", lambda: lineage.compare_lineage(db, last, middle)),
                ):
                    started = time.perf_counter()
                    value = work()
                    samples[key].append(round((time.perf_counter() - started) * 1000, 3))
                    if key == "upstream":
                        assert len(value["nodes"]) == n + 2
                        assert len(value["edges"]) == n * 2
                        assert value["nodes"][0]["sha256"] == last
                    elif key == "descendants":
                        assert len(value["nodes"]) == n + 1
                        assert value["nodes"][0]["sha256"] == first
                    elif key == "depth10":
                        assert len(value) == min(10, n) + 1
                    elif key == "depth100":
                        assert len(value) == min(100, n) + 1
                    elif key == "compare":
                        assert len(value["only_a"]) == 1
                        assert value["only_b"] == []
            result["query_peak_rss"] = qsampler.finish()
            result["samples_ms"] = samples
            return result
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scales", default="1000,10000,50000,100000")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    scales = [200] if args.smoke else [int(x) for x in args.scales.split(",") if x.strip()]
    report = environment()
    cases = []
    for n in scales:
        result = measure(n)
        cases.append(result)
        print("lineage", n, result["runs_build_ms"], result["samples_ms"]["upstream"][-1],
              flush=True)
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat(),
                  cases=cases)
    (out / "lineage_scale.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote", out / "lineage_scale.json")


if __name__ == "__main__":
    main()
