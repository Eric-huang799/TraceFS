"""One pass of the shared core, for interleaved desktop edition measurements.

The selected edition labels a trial. None of the measured production functions
consult the visual resource policy. No hardware limits are simulated.
"""

import argparse
import hashlib
import json
import random
import tempfile
import time
from pathlib import Path
from statistics import median

from tracefs import catalog, edition, lineage, record
from tracefs.disk import DiskIndex
from tracefs.restore import restore
from tracefs.search import search
from tracefs.version import VERSION

from .disk_index import wait_ready
from .snapshot_scale import make_files, timed

SEED = 20261220
FILES = 128
SIZE = 4096
REPEATS = 7


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _sample(report, key, operation, check):
    """Validate every answer outside the timing window, including the warm-up."""
    check(operation())
    samples = []
    for _ in range(REPEATS):
        result, elapsed = timed(operation)
        samples.append(elapsed)
        check(result)
    report["samples_ms"][key] = samples
    report[key] = median(samples)
    return result


def _disk(base, root, expected, report):
    # Always pass one explicit fixture root. An omitted root means all fixed drives.
    index = DiskIndex(base / "profile", roots=[root])
    try:
        ready = wait_ready(index, timeout=30)
        _require(
            not ready["cached"] and not ready["skipped"],
            "Unexpected cached or partial scan",
        )
        report["disk_ready_ms"] = ready["ready_ms"]

        def check(answer):
            hits = {
                Path(row["path"]).relative_to(root).as_posix() for row in answer["rows"]
            }
            _require(
                answer["total"] == len(expected) and hits == expected.keys(),
                "Incorrect disk hits",
            )

        result = _sample(
            report,
            "disk_query_ms",
            lambda: index.query("ext:dat", order="name", limit=len(expected)),
            check,
        )
        report["disk_hits"] = result["total"]
    finally:
        index.close()


def _archive(db, repo, root, target, expected, report):
    restored, report["restore_ms"] = timed(lambda: restore(db, repo, "B", target))
    _require(
        restored["verified"] == len(expected) and not restored["issues"],
        "Restore failed",
    )

    def verify():
        files = {
            p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()
        }
        _require(files == expected.keys(), "Restored file set differs")
        for name in files:
            data = (target / name).read_bytes()
            _require(
                data == (root / name).read_bytes()
                and len(data) == SIZE
                and hashlib.sha256(data).hexdigest() == expected[name],
                "Restored bytes differ",
            )
        return len(files)

    report["verified_files"], report["verify_ms"] = timed(verify)
    report["verified_bytes"] = report["verified_files"] * SIZE

    def check(answer):
        rows = answer["candidates"]
        _require(
            len(rows) == len(expected)
            and all(row["label"] == "B" for row in rows)
            and {row["path"]: row["sha256"] for row in rows} == expected,
            "Incorrect archive hits",
        )

    result = _sample(
        report,
        "archive_query_ms",
        lambda: search(db, "ext:dat", latest=True, limit=len(expected)),
        check,
    )
    report["archive_hits"] = len(result["candidates"])


def _lineage(db, expected, report):
    # One shared script role, a starting input and a chain of unique outputs.
    # These declarations do not execute any file.
    names = sorted(expected)
    random.Random(SEED).shuffle(names)
    script, *data = names
    runs = len(data) - 1

    def build():
        with db:
            for i in range(runs):
                record.record(
                    db, "B", f"step-{i}", script, [data[i]], [], [data[i + 1]]
                )

    _, report["lineage_build_ms"] = timed(build)
    last = expected[data[-1]]
    edges = {
        (expected[source], expected[data[i + 1]])
        for i in range(runs)
        for source in (script, data[i])
    }

    def check(graph):
        _require(
            {node["sha256"] for node in graph["nodes"]} == set(expected.values())
            and len(graph["edges"]) == 2 * runs
            and {(edge["source"], edge["target"]) for edge in graph["edges"]} == edges,
            "Lineage graph differs",
        )

    graph = _sample(
        report, "lineage_ms", lambda: lineage.lineage(db, last, "upstream"), check
    )
    report.update(
        lineage_runs=runs,
        lineage_nodes=len(graph["nodes"]),
        lineage_edges=len(graph["edges"]),
    )


def measure(tier, *, files=FILES):
    if tier not in edition.DESKTOP or not 3 <= files <= 1000:
        raise ValueError("Invalid tier or fixture size")
    start = time.perf_counter()
    report = {
        "version": VERSION,
        "tier": tier,
        "seed": SEED,
        "files": files,
        "file_bytes": SIZE,
        "shared_modules": [
            "snapshot",
            "dedupe",
            "restore",
            "archive_query",
            "disk_index",
            "lineage",
        ],
        "scope": "Shared production APIs. Tier labels trials only. No visual model or hardware simulation.",
        "warmups": 1,
        "repeats": REPEATS,
        "samples_ms": {},
    }
    with tempfile.TemporaryDirectory(prefix="tracefs-core-") as tmp:
        base = Path(tmp).resolve()
        root, repo = base / "source", base / "library"
        expected, _ = make_files(root, files, files, SIZE, case=f"core-{SEED}")
        _require(len(set(expected.values())) == files, "Fixture is not unique")
        report["corpus_sha256"] = hashlib.sha256(
            json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        first, report["first_ms"] = timed(lambda: catalog.snapshot(repo, root, "A"))
        again, report["dedupe_ms"] = timed(lambda: catalog.snapshot(repo, root, "B"))
        for snap in (first, again):
            _require(
                snap["files"] == snap["objects"] == files
                and not snap["index_only"]
                and not snap["skipped"],
                "Incomplete snapshot",
            )
        _require(
            first["new_objects"] == files
            and first["added_bytes"] == files * SIZE
            and again["new_objects"] == again["added_bytes"] == 0,
            "Dedupe mismatch",
        )
        report.update(
            first_objects=first["new_objects"],
            dedupe_new_objects=again["new_objects"],
            dedupe_added_bytes=again["added_bytes"],
        )
        with catalog.catalog(repo) as db:
            _archive(db, repo, root, base / "restored", expected, report)
            _lineage(db, expected, report)
        _disk(base, root, expected, report)
    report.update(complete=True, wall_ms=round((time.perf_counter() - start) * 1000, 3))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", required=True, choices=edition.DESKTOP)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    report = measure(args.tier)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "edition_core.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    print(
        json.dumps({"tier": args.tier, "complete": True, "wall_ms": report["wall_ms"]})
    )


if __name__ == "__main__":
    main()
