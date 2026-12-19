"""Aggregate the final benchmark run into summary JSON/CSV and charts.

The raw files come from both the standard benchmark scripts and the new
stress scripts.  Nothing here reruns a workload; it only validates shapes and
computes statistics from the measurements already on disk.
"""
import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def describe(values):
    values = sorted(values)
    if not values:
        return None
    count = len(values)
    return {
        "n": count,
        "min": min(values),
        "median": statistics.median(values),
        "mean": statistics.mean(values),
        "p95": values[math.ceil(count * 0.95) - 1],
        "max": max(values),
    }


def key_phases(index):
    phases = ("sha_lookup", "name", "trace", "run", "ext", "substring", "path",
              "page", "cli")
    return {phase: index[phase]["median"] for phase in phases if phase in index}


def build(root):
    standard = root / "standard"
    stress = root / "stress"
    summary = {"root": str(root), "complete": {name: (root / name).exists()
                                              for name in ("standard", "stress")}}
    environment = root / "environment.json"
    summary["environment"] = read_json(environment) if environment.exists() else {}

    # Version metadata / SQLite search.
    index_rows = rows(standard / "index.csv")
    index_groups = defaultdict(list)
    index_sizes = {}
    for row in index_rows:
        n = int(row["n"])
        index_groups[(n, row["phase"])].append(float(row["ms"]))
        index_sizes[n] = int(row["db_bytes"])
    scales = sorted({n for n, _ in index_groups})
    summary["index"] = {
        "scales": {
            str(n): {
                "db_bytes": index_sizes[n],
                "phases": {
                    phase: describe(values)
                    for (nn, phase), values in index_groups.items() if nn == n
                },
            }
            for n in scales
        }
    }
    accuracy = read_json(standard / "accuracy.json")
    summary["index"]["attribution"] = {
        "cases": len(accuracy),
        "correct": sum(item["expected"] == item["trace"] for item in accuracy),
    }

    # Archive snapshot / restore, three paired Windows/WSL trials.
    disk_rows = rows(standard / "disk.csv")
    disk_groups = defaultdict(list)
    disk_cases = {}
    for row in disk_rows:
        disk_groups[(row["source"], row["case"], row["phase"])].append(float(row["ms"]))
        disk_cases[row["case"]] = {
            key: int(row[key]) for key in ("n", "size", "unique", "changed")
        }
    summary["disk"] = {
        "cases": disk_cases,
        "results": {
            source: {
                case: {phase: describe(values)
                       for (src, name, phase), values in disk_groups.items()
                       if src == source and name == case}
                for case in disk_cases
            }
            for source in sorted({src for src, _, _ in disk_groups})
        },
    }

    # End-to-end run cost: script-only vs tracefs run.
    run_rows = rows(standard / "run.csv")
    run_groups = defaultdict(list)
    run_pairs = defaultdict(dict)
    for row in run_rows:
        run_groups[(row["source"], row["mode"])].append(float(row["ms"]))
        run_pairs[(row["source"], int(row["trial"]))][row["mode"]] = float(row["ms"])
    summary["run"] = {"modes": {
        f"{source}/{mode}": describe(values)
        for (source, mode), values in run_groups.items()
    }}
    overhead = defaultdict(list)
    for (source, _trial), modes in run_pairs.items():
        if {"record", "script"} <= modes.keys():
            overhead[source].append(modes["record"] - modes["script"])
    summary["run"]["overhead"] = {source: describe(values)
                                  for source, values in overhead.items()}

    summary["visual_standard"] = read_json(standard / "visual.json")
    summary["visual_batches"] = read_json(standard / "visual_batches.json")
    summary["visual_scale"] = read_json(standard / "visual_scale.json")

    semantic = {}
    for name in ("semantic-charts", "semantic-trends"):
        path = standard / name / "result.json"
        if path.exists():
            data = read_json(path)
            semantic[name] = {
                "built": data["built"],
                "elapsed_s": data["elapsed_s"],
                "reused": data["reused"],
                "top1": data["top1"],
                "top3": data["top3"],
                "queries": len(data["queries"]),
                "latencies": describe([q["latency_ms"] for q in data["queries"]]),
            }
    summary["semantic"] = semantic

    summary["stress"] = {}
    if (stress / "snapshot_scale.json").exists():
        data = read_json(stress / "snapshot_scale.json")
        cases = []
        for case in data["cases"] + data["dedupe"]:
            total = case["files"] * case["size"]
            cases.append({
                **case,
                "throughput_mb_s": round(total / (case["first"]["ms"] / 1000) / 1e6, 3),
            })
        summary["stress"]["snapshot"] = {
            "cases": cases,
            "large": data["large"],
        }
    if (stress / "lineage_scale.json").exists():
        data = read_json(stress / "lineage_scale.json")
        cases = []
        for case in data["cases"]:
            cases.append({
                **case,
                "query_medians": {
                    key: statistics.median(values)
                    for key, values in case["samples_ms"].items()
                },
            })
        summary["stress"]["lineage"] = cases
    if (stress / "visual_stress.json").exists():
        summary["stress"]["visual"] = read_json(stress / "visual_stress.json")
    if (stress / "vector_scale.json").exists():
        data = read_json(stress / "vector_scale.json")
        summary["stress"]["vector"] = data["cases"]
    if (stress / "disk_index.json").exists():
        data = read_json(stress / "disk_index.json")
        summary["stress"]["disk_index"] = {
            "cold": data["cold"],
            "cached": data["cached"],
            "queries": data["queries"],
            "cached_queries": data["cached_queries"],
        }
    return summary


def write_csv(summary, path):
    records = []

    def add(suite, case, phase, values, unit="ms"):
        if not values:
            return
        for key in ("n", "min", "median", "mean", "p95", "max"):
            if key in values:
                records.append([suite, case, phase, key, values[key], unit])

    for n, item in summary["index"]["scales"].items():
        for phase, values in item["phases"].items():
            add("index", n, phase, values)
    for source, cases in summary["disk"]["results"].items():
        for case, phases in cases.items():
            for phase, values in phases.items():
                add("disk", f"{source}/{case}", phase, values)
    for key, values in summary["run"]["modes"].items():
        add("run", key, "elapsed", values)
    for source, values in summary["run"].get("overhead", {}).items():
        add("run", source, "record_minus_script", values)
    for case in summary["stress"].get("snapshot", {}).get("cases", []):
        for phase in ("first", "rescan", "restore"):
            add("snapshot-stress", f"{case['files']} files/{case['unique']} unique",
                phase, {"median": case[phase]["ms"], "n": 1})
        add("snapshot-stress", f"{case['files']} files/{case['unique']} unique",
            "throughput", {"median": case["throughput_mb_s"], "n": 1}, "MB/s")
    for case in summary["stress"].get("lineage", []):
        for phase, value in case["query_medians"].items():
            records.append(["lineage-stress", case["runs"], phase, "median", value, "ms"])
    for case in summary["stress"].get("vector", []):
        if case.get("skipped"):
            continue
        records.append(["vector-stress", case["vectors"], "first_read", "ms",
                        case["first_read_ms"], "ms"])
        records.append(["vector-stress", case["vectors"], "warm", "median",
                        case["median_warm_ms"], "ms"])
    for name, query in (("cold", summary["stress"].get("disk_index", {}).get("queries", [])),
                        ("cached", summary["stress"].get("disk_index", {}).get("cached_queries", []))):
        for item in query:
            records.append(["disk-index", name, item["name"], "median", item["median_ms"], "ms"])
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["suite", "case", "phase", "stat", "value", "unit"])
        writer.writerows(records)


def plot(summary, folder):
    matplotlib.rcParams.update({"font.size": 9, "axes.grid": True,
                                "grid.alpha": 0.25, "figure.autolayout": True})
    scale = summary["index"]["scales"]
    ns = sorted(int(n) for n in scale)
    figure, axis = plt.subplots(figsize=(8.2, 4.6))
    for phase in ("sha_lookup", "ext", "substring", "path", "page", "cli"):
        x, y = [], []
        for n in ns:
            values = scale[str(n)]["phases"].get(phase)
            if values:
                x.append(n)
                y.append(values["median"])
        if x:
            axis.plot(x, y, marker="o", linewidth=1.8, label=phase)
    axis.set_xscale("log")
    axis.set_yscale("log")
    axis.set_xlabel("version rows in the SQLite catalog")
    axis.set_ylabel("median latency (ms)")
    axis.set_title("Catalog query latency vs. number of version rows")
    axis.legend(ncol=3, fontsize=8)
    figure.savefig(folder / "01-index-latency.png", dpi=160)
    plt.close(figure)

    snapshot = summary["stress"].get("snapshot", {})
    if snapshot.get("cases"):
        figure, axis = plt.subplots(figsize=(8.2, 4.6))
        # Only the unique-content cases form the scaling line; the dedupe case
        # is shown in the report table so the 20k duplicate-content point does
        # not look like a second independent measurement at the same size.
        cases = sorted((item for item in snapshot["cases"]
                        if item["files"] == item["unique"]),
                       key=lambda item: item["files"])
        x = [item["files"] for item in cases]
        standard_many = summary["disk"]["results"].get("Windows", {}).get("many", {})
        if standard_many:
            x = [4096] + x
        for phase in ("first", "rescan", "restore"):
            y = [item[phase]["ms"] for item in cases]
            if standard_many:
                y = [standard_many[phase]["median"]] + y
            axis.plot(x, y, marker="o", linewidth=1.8, label=phase)
        axis.set_xscale("log")
        axis.set_yscale("log")
        axis.set_xlabel("files in a synthetic archive snapshot")
        axis.set_ylabel("latency (ms)")
        axis.set_title("Archive stress: snapshot and restore latency")
        axis.legend()
        figure.savefig(folder / "02-snapshot-stress.png", dpi=160)
        plt.close(figure)

    lineage = summary["stress"].get("lineage", [])
    if lineage:
        figure, axis = plt.subplots(figsize=(8.2, 4.6))
        cases = sorted(lineage, key=lambda item: item["runs"])
        x = [item["runs"] for item in cases]
        for phase in ("upstream", "depth100", "compare"):
            axis.plot(x, [item["query_medians"][phase] for item in cases], marker="o",
                      linewidth=1.8, label=phase)
        axis.set_xscale("log")
        axis.set_yscale("log")
        axis.set_xlabel("recorded runs in a chain")
        axis.set_ylabel("median latency (ms)")
        axis.set_title("Lineage query latency vs. graph size")
        axis.legend()
        figure.savefig(folder / "03-lineage.png", dpi=160)
        plt.close(figure)

    vectors = [item for item in summary["stress"].get("vector", [])
               if not item.get("skipped")]
    if vectors:
        figure, axis = plt.subplots(figsize=(8.2, 4.6))
        vectors = sorted(vectors, key=lambda item: item["vectors"])
        x = [item["vectors"] for item in vectors]
        axis.plot(x, [item["first_read_ms"] for item in vectors], marker="o",
                  linewidth=1.8, label="first read")
        axis.plot(x, [item["median_warm_ms"] for item in vectors], marker="o",
                  linewidth=1.8, label="warm median")
        axis.set_xscale("log")
        axis.set_yscale("log")
        axis.set_xlabel("stored 2048-dimensional vectors")
        axis.set_ylabel("latency (ms)")
        axis.set_title("Vector scorer: cold read and warm search")
        axis.legend()
        figure.savefig(folder / "04-vector-scale.png", dpi=160)
        plt.close(figure)

    labels, values = [], []
    visual = summary.get("visual_standard", {})
    if visual.get("build"):
        labels.append("136 small, batch 12")
        values.append(visual["images_per_s"])
    for batch in summary.get("visual_batches", {}).get("results", []):
        labels.append(f"48 large, batch {batch['batch']}")
        values.append(batch["images_per_s"])
    stress_visual = summary["stress"].get("visual", {})
    if stress_visual.get("build"):
        labels.append(f"{stress_visual['image_count']} small, adaptive")
        values.append(stress_visual["build"]["images_per_s"])
    if labels:
        figure, axis = plt.subplots(figsize=(9.2, 4.2))
        axis.bar(range(len(values)), values, color="#2b7bba")
        axis.set_xticks(range(len(values)), labels, rotation=20, ha="right")
        axis.set_ylabel("images/s")
        axis.set_title("Visual index throughput (image size / batch noted)")
        for i, value in enumerate(values):
            axis.text(i, value, f"{value:.1f}", ha="center", va="bottom", fontsize=8)
        figure.savefig(folder / "05-visual-throughput.png", dpi=160)
        plt.close(figure)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    summary = build(root)
    (root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csv(summary, root / "summary.csv")
    charts = root / "charts"
    charts.mkdir(exist_ok=True)
    plot(summary, charts)
    print("wrote", root / "summary.json", root / "summary.csv", charts)


if __name__ == "__main__":
    main()
