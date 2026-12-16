"""Separate metadata scaling from byte capture. No external dataset required."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .disk import ROOT, check, meta, peak
from tracefs import catalog, record
from tracefs.search import search
from tracefs.trace import trace, candidates


def sample(i):
    path = f"set{i//1000:04d}/result_{i:08d}.{'csv' if i%4 else 'png'}"
    return path, hashlib.sha256(path.encode()).hexdigest(), len(path), False


def accuracy(base):
    """Six mechanisms, four cases each. Explicit run manifests are the known inputs."""
    repo = base/"truth"
    cases = []
    for group in ("unique", "renamed", "overwritten", "duplicate", "edited", "unrecorded"):
        for k in range(4):
            key = f"{group}-{k}"
            src = base/key
            src.mkdir()
            (src/"code.py").write_bytes(b"pass")
            original = key.encode()
            basename = key+".png"
            def save(suffix, data, status="success"):
                (src/basename).write_bytes(data)
                label = key + suffix
                catalog.snapshot(repo, src, label)
                if status:
                    with catalog.catalog(repo) as db:
                        record.record(db, label, label, "code.py", [], [], [basename], status)
                return label
            run = save("A", original, None if group == "unrecorded" else "success")
            expected = [run]
            if group == "overwritten":
                save("B", original+b"changed")
            elif group == "duplicate":
                expected.append(save("B", original))
            elif group in {"edited", "unrecorded"}:
                expected = []
            if group == "unique":
                save("X", original, "failed")
            query = base/("report-"+basename if group == "renamed" else basename)
            query.write_bytes(original + (b"!" if group == "edited" else b""))
            cases.append((key, group, query, expected))
    results = []
    with catalog.catalog(repo) as db:
        for key, group, query, expected in cases:
            by_name = [r[0] for r in db.execute("""
                SELECT r.run FROM runs r JOIN versions v ON r.snapshot=v.snapshot
                JOIN run_files f ON f.run_id=r.id AND f.path=v.path
                WHERE v.name_key=? AND r.status='success' AND f.role='output'
                ORDER BY v.snapshot
            """, (query.name.casefold(),))]
            by_content = [r["run"] for r in trace(db, repo, str(query))["runs"]]
            check(by_content == expected, key)
            results.append(dict(case=key, group=group, expected=expected, name=by_name,
                                newest=by_name[-1:], trace=by_content))
    return results


def benchmark(folder, n, writer, smoke):
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        base = Path(temp)
        repo = base/"library"
        t0 = time.perf_counter_ns()
        catalog.publish(repo, str(base/"offline"), "M", "synthetic", (sample(i) for i in range(n)))
        build = (time.perf_counter_ns()-t0)/1e6
        points = [sample((i*7919+19) % n) for i in range(103)]
        with catalog.catalog(repo) as db:
            for j, (path, *_) in enumerate(points):
                record.record(db, "M", f"R{j}", sample(0)[0], [], [], [path])
        db_bytes = (repo/"catalog.sqlite3").stat().st_size
        writer.writerow([n, "build", 1, build, n, db_bytes])
        with catalog.catalog(repo) as db:
            def invoke(phase, j):
                path, sha, *_ = points[j]
                name = path.split("/")[1]
                if phase == "sha_lookup":
                    rows = db.execute("SELECT path FROM versions WHERE sha256=?", (sha,)).fetchall()
                    return [r[0] for r in rows]
                if phase == "trace":
                    hit = trace(db, repo, sha)
                    return [r["run"] for r in hit["runs"]]
                if phase == "cli":
                    cmd = [sys.executable, "-B", "-S", "-X", "utf8", "-m", "tracefs", "--repo",
                           repo, "--json", "trace", sha]
                    data = json.loads(subprocess.check_output(cmd, cwd=ROOT, timeout=30))
                    return [r["run"] for r in data["runs"]]
                if phase == "name":
                    rows = candidates(db, name)["candidates"]
                elif phase == "ext":
                    return search(db, "ext:png", count=True)["count"]
                elif phase == "page":
                    rows = search(db, "ext:png", limit=50)["candidates"]
                else:
                    expr = dict(substring=name, path="path:"+path, run=f"run:R{j}")[phase]
                    rows = search(db, expr)["candidates"]
                return [r["path"] for r in rows]

            for phase in ("sha_lookup", "name", "trace", "run", "ext", "substring", "path", "page", "cli"):
                count = (101 if phase in {"sha_lookup","name","trace","run"} else
                         11 if phase in {"ext","cli"} else 7)
                if smoke:
                    count = 2
                for j in range(count + 1):
                    start = time.perf_counter_ns()
                    got = invoke(phase, j)
                    ms = (time.perf_counter_ns()-start)/1e6
                    expected = [points[j][0]]
                    if phase in ("trace", "cli"):
                        expected = [f"R{j}"]
                    if phase == "ext":
                        expected = n//4
                    if phase == "page":
                        expected = [sample(4*k)[0] for k in range(50)]
                    check(got == expected, (phase, got, expected))
                    if j:
                        writer.writerow([n, phase, j, ms, got if type(got) is int else len(got), db_bytes])
            check(db.execute("SELECT count(*) FROM versions").fetchone()[0] == n, n)
            check(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", n)
        print("index", n, round(build), "ms", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = meta()
    scales = [1000] if args.smoke else [1000, 10000, 100000, 1000000]
    with (out/"index.csv").open("x", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow("n phase sample ms hits db_bytes".split())
        for n in scales:
            benchmark(out, n, writer, args.smoke)
            handle.flush()
    with tempfile.TemporaryDirectory(dir=out) as td:
        cases = accuracy(Path(td))
        (out/"accuracy.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")
    report.update(complete=True, peak_bytes=peak())
    (out/"index.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
