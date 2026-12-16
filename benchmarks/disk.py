"""Run real file workloads. Use --smoke first. All test data live in private temp trees."""
import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time

from tracefs import catalog, wsl
from tracefs.restore import restore
from tracefs.trace import trace

ROOT = Path(__file__).resolve().parents[1]
MiB = 1024**2
# name, count, size, unique files
CASES = [
    ("tiny", 128, 4096, 128), ("small", 1024, 4096, 1024),
    ("copies", 1024, 4096, 256), ("many", 4096, 4096, 4096),
    ("medium", 128, MiB, 128), ("large", 8, 16*MiB, 8),
]
REMOTE = {"small", "medium", "large"}
FIELDS = "source case n size unique changed trial phase sample ms cpu_ms added objects verified db_bytes".split()


def check(condition, what):
    if not condition:
        raise AssertionError(what)


def meta():
    cpu = platform.processor()
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    result = dict(started=datetime.now(timezone.utc).isoformat(), cpu=cpu,
                  logical=os.cpu_count(), os=platform.platform(), sqlite=sqlite3.sqlite_version,
                  python=platform.python_version())
    try:
        import psutil
        result.update(physical=psutil.cpu_count(logical=False), ram_bytes=psutil.virtual_memory().total)
    except ImportError:
        pass
    return result


def peak():
    try:
        import psutil
        return getattr(psutil.Process().memory_info(), "peak_wset", None)
    except ImportError:
        return None


def name(i):
    return f"part_{i//128:04d}/item_{i:06d}.dat"


def populate(src, case, mode):
    _, n, size, unique = case
    changed = max(1, round(n*.05))
    limit = n if mode == "new" else changed
    for i in range(limit):
        f = src / name(i)
        if i % 128 == 0:
            f.parent.mkdir(exist_ok=True, parents=True)
        key = i % unique
        data = hashlib.shake_256(f"tracefs-{key}".encode()).digest(size)
        if mode == "edit":
            data = data[:-1]+bytes([data[-1] ^ 1])
        f.write_bytes(data)


def truth(src):
    def sha(path):
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    return {p.relative_to(src).as_posix(): sha(p) for p in src.rglob("*") if p.is_file()}


def fixture():
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="tracefs-perf-") as td:
        src = Path(td)
        for line in sys.stdin:
            mode, case = json.loads(line)
            if mode == "close":
                break
            populate(src, case, mode)
            print(json.dumps([td, truth(src), platform.python_version()]), flush=True)


@contextmanager
def samples(temp, case, distro):
    if distro:
        with tempfile.TemporaryFile() as log, subprocess.Popen(
            ["wsl.exe", "-d", distro, "--cd", str(ROOT), "--exec", "python3", "-B", "-S",
             "-m", "benchmarks.disk", "--fixture"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
        ) as proc:
            def generate(mode):
                proc.stdin.write((json.dumps([mode, case])+"\n").encode())
                proc.stdin.flush()
                if mode != "close":
                    line = proc.stdout.readline()
                    if not line.startswith(b"["):
                        log.seek(0)
                        raise RuntimeError(f"WSL sample failed {line[:200]!r} {log.read(300)!r}")
                    return json.loads(line)
            try:
                yield generate
            finally:
                if proc.poll() is None:
                    generate("close")
                    proc.stdin.close()
                    check(proc.wait(timeout=30) == 0, "Linux temporary directory cleanup")
    else:
        src = temp / "source"
        def generate(mode):
            populate(src, case, mode)
            return src, truth(src), None
        yield generate


def batch(out, case, distro, repeats, smoke, report, writer, handle):
    tag, n, size, unique = case
    changed = max(1, round(n*.05))
    source = "WSL" if distro else "Windows"
    with tempfile.TemporaryDirectory(dir=out) as td, samples(Path(td), case, distro) as create:
        directory, expected, version = create("new")
        if version:
            report["linux_python"] = version
        report["manifests"][source+"/"+tag] = hashlib.sha256(
            json.dumps(expected, sort_keys=True).encode()).hexdigest()
        for trial in range(1, repeats+1):
            if trial > 1:
                check(create("reset")[1] == expected, "reset")
            print(f"{source} {tag} {trial}/{repeats}", flush=True)
            with tempfile.TemporaryDirectory(dir=td) as run:
                data = Path(run)
                repo = data/"repo"
                def timed(phase, work, sample=1):
                    cpu = time.process_time_ns()
                    start = time.perf_counter_ns()
                    result = work()
                    elapsed = (time.perf_counter_ns()-start)/1e6
                    cost = (time.process_time_ns()-cpu)/1e6
                    db_file = repo / "catalog.sqlite3"
                    writer.writerow([source, tag, n, size, unique, changed, trial, phase,
                                     sample, elapsed, cost, result.get("added_bytes", ""),
                                     result.get("objects", ""), result.get("verified", ""),
                                     db_file.stat().st_size if db_file.exists() else 0])
                    return result

                def take(label, limit=64*MiB):
                    if distro:
                        return wsl.capture(repo, directory, label, distro, limit, None)
                    return catalog.snapshot(repo, directory, label, limit=limit)

                if not distro:
                    check(timed("hash_scan", lambda: truth(directory)) == expected, "baseline")
                for phase, label, delta in (("first", "A", unique), ("rescan", "B", 0),
                                            ("update", "C", changed)):
                    if label == "C":
                        edited = create("edit")[1]
                        check(sum(expected[k] != edited[k] for k in expected) == changed, "fixture")
                    result = timed(phase, lambda: take(label))
                    check(result["files"] == n and result["added_bytes"] == delta*size, result)
                    with catalog.catalog(repo) as db:
                        sid = catalog.by_label(db, label)["id"]
                        check({r["path"]: r["sha256"] for r in catalog.manifest(db, sid)}
                              == (edited if label == "C" else expected), "content mismatch")
                    handle.flush()
                with catalog.catalog(repo) as db:
                    dest = data/"recovered"
                    preview = timed("preview", lambda: restore(db, repo, "A", dest, True))
                    check(not preview["issues"] and not dest.exists(), "preview")
                    recovered = timed("restore", lambda: restore(db, repo, "A", dest))
                    check(recovered["verified"] == n and truth(dest) == expected, "independent restore")
                    one = timed("single", lambda: restore(db, repo, "A", data/"single", file=name(0)))
                    check(one["verified"] == 1 and truth(data/"single") == {name(0): expected[name(0)]},
                          "single file restore")
                    for phase, query in [("trace_sha", expected[name(0)]),
                                         ("trace_file", str(dest/name(0)))]:
                        for k in range(1, (2 if smoke else (7 if size > MiB else 21))+1):
                            r = timed(phase, lambda: trace(db, repo, query), k)
                            check(r["archive"] == "verified" and r["sha256"] == expected[name(0)]
                                  and {m["label"] for m in r["matches"]} ==
                                  ({"A", "B", "C"} if n != unique else {"A", "B"}), "trace")
                    if distro:
                        for k in range(1, (2 if smoke else 5)+1):
                            live = timed("live", lambda: trace(db, repo, edited[name(0)], True), k)
                            check(live["matches"][0]["state"] == "current", "WSL verification")
                    check(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "SQLite")
                # Fresh index-only repository for the same file count and byte volume.
                repo = data/"metadata"
                result = timed("index_only", lambda: take("D", -1))
                check(result["index_only"] == n and result["objects"] == 0, "index-only")
                handle.flush()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--distro")
    p.add_argument("--fixture", action="store_true")
    args = p.parse_args()
    if args.fixture:
        fixture()
        return
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    repeats = 1 if args.smoke else 3
    report = dict(meta(), repeats=repeats, distro=args.distro, manifests={}, complete=False)
    cases = [("small", 12, 4096, 12)] if args.smoke else CASES
    with (out/"disk.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        for case in cases:
            for distro in ([None, args.distro] if args.distro and case[0] in REMOTE else [None]):
                batch(out, case, distro, repeats, args.smoke, report, writer, handle)
                if distro:
                    m = report["manifests"]
                    check(m["WSL/"+case[0]] == m["Windows/"+case[0]], "not paired")
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat(), peak_bytes=peak())
    (out/"disk.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Disk checks passed", flush=True)


if __name__ == "__main__":
    main()
