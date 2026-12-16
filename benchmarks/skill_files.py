"""Compare file queries across real one-shot Agent processes on the same synthetic tree."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def benchmark(base, options):
    folder = base / "tree"
    folder.mkdir()
    expected = set()
    query = "paperhit"
    for i in range(options.dirs):
        directory = folder / f"dir{i:05}"
        directory.mkdir()
        for j in range(100):
            hit = j == 0 and i in range(0, options.dirs, options.dirs//20)
            name = (query if hit else "example") + f"{j:03}.txt"
            file = directory / name
            file.touch()
            if hit:
                expected.add(file.relative_to(folder).as_posix())
    assert len(expected) == 20
    measured = {}

    def call(label, *args):
        start = time.perf_counter()
        p = subprocess.run([*runner, *args], capture_output=True, encoding="utf8",
                           env=env, cwd=base, timeout=180)
        ms = (time.perf_counter() - start)*1000
        if p.returncode:
            raise RuntimeError(p.stdout+p.stderr)
        if label:
            measured.setdefault(label, []).append(ms)
        return json.loads(p.stdout)

    def check(*pages):
        rows = [row["path"] for page in pages for row in page["items"]]
        assert all(page["total"] == 20 and page["complete"] for page in pages)
        assert len(rows) == 20 and set(rows) == expected

    builds = {"new": options.skill}
    if options.baseline:
        builds["old"] = options.baseline
    for trial in range(options.repeat):
        for name in list(builds)[::1 if trial % 2 else -1]:
            runner = [sys.executable, "-I", "-S", "-B", "-X", "utf8",
                      str(builds[name].resolve() / "scripts/run.py")]
            env = dict(os.environ, LOCALAPPDATA=str(base / name))
            call(None, "disconnect")
            call(None, "setup", "--core", ROOT, "--folder", folder)
            first = call(name+"_first", "files", query)
            if first["next_offset"] is None:
                check(first)
                total = measured[name+"_first"][-1]
            else:
                second = call(name+"_second", "files", query, "--offset", str(first["next_offset"]))
                check(first, second)
                total = measured[name+"_first"][-1] + measured[name+"_second"][-1]
            measured.setdefault(name+"_all_default", []).append(total)
            check(call(name+"_warm_other", "files", "file:paperhit ext:txt", "--limit", "50"))
            a = call(name+"_warm_12", "files", query, "--limit", "12")
            b = call(name+"_warm_offset_12", "files", query, "--offset", "12")
            check(a, b)
        print("completed", trial+1, "of", options.repeat, file=sys.stderr, flush=True)
    return dict(files=options.dirs * 100, dirs=options.dirs+1, expected_hits=20, runs=options.repeat,
                median_ms={k: round(statistics.median(v), 2) for k, v in measured.items()},
                samples_ms={k: [round(x, 2) for x in v] for k, v in measured.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--skill", type=Path, default=ROOT / "skills/tracefs")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--dirs", type=int, default=100)
    opts = parser.parse_args()
    if opts.dirs < 20 or opts.dirs % 20 or opts.repeat < 1:
        parser.error("dirs must be a positive multiple of 20, repeat must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(benchmark(Path(tmp).resolve(), opts), indent=2))
