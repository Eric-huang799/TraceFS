"""Measure the local core with actual hardware-capped edition policies.

The standalone runner changes neither power plans nor CPU affinity. An external
driver can still call --tier for one trial under its own resource limits.
"""

import argparse
import csv
import hashlib
import json
import os
import random
import tempfile
import time
from pathlib import Path
from statistics import median
from unittest.mock import patch

from tracefs import catalog, collect, edition, lineage, record
from tracefs.disk import DiskIndex
from tracefs.restore import restore
from tracefs.search import search
from tracefs.version import VERSION
from winbuild.hardware_build import build as build_probe

from .disk_index import wait_ready
from .snapshot_scale import environment, make_files, timed

SEED = 20261220
FILES = 128
SIZE = 4096
REPEATS = 7
TIERS = tuple(reversed(edition.DESKTOP))
# Each edition occupies each position once and follows each other edition once.
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
METRICS = ("first_ms", "dedupe_ms", "restore_ms", "disk_query_ms",
           "archive_query_ms", "lineage_ms")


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


def _hardware():
    with tempfile.TemporaryDirectory(prefix="tracefs-probe-") as temp:
        base = Path(temp).resolve()
        build_probe(base)
        hardware = edition._probe(base)
    _require(hardware, "Hardware probe failed")
    return hardware


def _policies(tier, hardware):
    index = edition.DESKTOP.index(tier)
    pair = (tier, edition.AGENT[index])
    expected = min(index + 1, os.cpu_count() or 1)
    policies = [edition.policy(name, hardware, version=VERSION) for name in pair]
    for policy in policies:
        _require(policy["tier"] == tier, f"{tier}: {policy['reason']}")
        with patch.object(edition, "_current", return_value=policy):
            _require(catalog._snapshot_workers() == expected, "Unexpected worker limit")
    return policies[0], pair[1], expected


def measure(tier, *, files=FILES, hardware=None):
    if tier not in edition.DESKTOP or not 3 <= files <= 1000:
        raise ValueError("Invalid tier or fixture size")
    policy, agent, workers = _policies(tier, hardware or _hardware())
    # Supply the resolved policy only in this benchmark process. Observe the
    # real executors requested by both snapshots without altering their size.
    executor = catalog.ThreadPoolExecutor
    limits = []

    def observed(max_workers, **kwargs):
        limits.append(max_workers)
        return executor(max_workers, **kwargs)

    with patch.object(edition, "_current", return_value=policy), \
            patch.object(catalog, "ThreadPoolExecutor", observed):
        report = _measure(tier, files)
    _require(limits == ([workers, workers] if workers > 1 else []), "Wrong pool sizes")
    report.update(agent=agent, snapshot_workers=workers, executor_limits=limits)
    return report


def _measure(tier, files):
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
        "scope": "Local desktop core with the selected policy. Matching Agent cap checked separately.",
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


def _all(out, hardware):
    raw, table = out / "measurements.json", out / "editions.csv"
    if raw.exists() or table.exists():
        raise FileExistsError("Use a new output directory")
    info = environment()
    runs = []
    for trial, order in enumerate(ORDERS, 1):
        for position, index in enumerate(order, 1):
            tier = TIERS[index]
            print(f"{trial}/{len(ORDERS)} {tier}", flush=True)
            sample = measure(tier, hardware=hardware)
            runs.append(dict(trial=trial, position=position, **sample))
    _require(len({r["corpus_sha256"] for r in runs}) == 1, "Fixture changed")
    rows = []
    for tier in TIERS:
        group = [r for r in runs if r["tier"] == tier]
        rows.append(dict(
            version=VERSION, tier=tier, agent=group[0]["agent"],
            snapshot_workers=group[0]["snapshot_workers"], files=FILES, file_bytes=SIZE,
            trials=len(group),
            **{k: round(median(r[k] for r in group), 4) for k in METRICS},
        ))
    data = dict(version=VERSION, workload="local-core", env=info, hardware=hardware,
                power_plan_changed=False, affinity_changed=False, samples=runs, medians=rows)
    with raw.open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.write("\n")
    with table.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(table)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tier", choices=edition.DESKTOP)
    mode.add_argument("--all", action="store_true", help="Measure four interleaved rounds")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = collect.absolute(os.path.abspath(args.out))
    out.mkdir(parents=True, exist_ok=True)
    if args.all:
        return _all(out, _hardware())
    target = out / "edition_core.json"
    if target.exists():
        parser.error("Use a new output directory")
    report = measure(args.tier)
    with target.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
        f.write("\n")
    print(
        json.dumps({"tier": args.tier, "complete": True, "wall_ms": report["wall_ms"]})
    )


if __name__ == "__main__":
    main()
