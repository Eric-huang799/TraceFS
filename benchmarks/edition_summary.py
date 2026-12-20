"""Collect public measurements from the private runs or rebuild tables from vetted JSON."""

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

from tracefs.version import VERSION

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / "performance/final-2026-12-19"
LEGACY_VERSION = "1.2.0beta1"
TIERS = {"Lydian": "Lydix", "Ionian": "Ionix", "Dorian": "Dorix", "Locrian": "Locrix"}
CAPS = {"Lydian": (100, 24), "Ionian": (80, 12), "Dorian": (65, 8), "Locrian": (45, 4)}


def check(ok, label):
    if not ok:
        raise ValueError(label)


def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def keep(row, keys):
    return {k: row[k] for k in keys.split()}


def rows(p):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def base_results(standard, stress, *, old=False):
    disk = read(stress / "disk_index.json")
    check(
        disk["complete"]
        and not disk.get("smoke", False)
        and disk["cold"]["count"] > 1000000,
        "incomplete disk scan",
    )
    result = {"cold": {}, "cached": {}}
    for name in ("cold", "cached"):
        v = disk[name]
        check(
            v["ready"] and not v["rows"] and not v.get("stderr"),
            "disk result or error data",
        )
        result[name] = keep(v, "count skipped ready_ms cached child_peak_rss")
        if not old:
            result[name].update(
                keep(
                    v,
                    "cache_bytes cache_first_query_ms cache_query_before_ready cache_visible_ms",
                )
            )
    if not old:
        check(
            not disk["cold"]["cache_bytes_before"]
            and disk["cached"]["cached"]
            and disk["cached"]["cache_query_before_ready"],
            "cache probe",
        )
    for name in ("queries", "cached_queries"):
        first = disk[name][0]
        check(
            first["expression"] == "ext:png" and len(first["ms"]) == 7, "disk queries"
        )
        result[name] = first["ms"]
    lines = [r for r in rows(standard / "index.csv") if int(r["n"]) == 1000000]
    result["index"] = {}
    for key, repeat in (("build", 1), ("sha_lookup", 101), ("path", 7)):
        values = [float(r["ms"]) for r in lines if r["phase"] == key]
        check(len(values) == repeat, key)
        result["index"][key] = values
    d = read(standard / "disk.json")
    result["fixture"] = d["manifests"]["Windows/many"]
    check(d["complete"] and d["repeats"] == 3, "disk repeats")
    lines = [
        r
        for r in rows(standard / "disk.csv")
        if r["source"] == "Windows" and r["case"] == "many"
    ]
    result["standard"] = {}
    for phase in ("first", "rescan", "restore"):
        group = [r for r in lines if r["phase"] == phase]
        check(
            len(group) == 3 and {r["trial"] for r in group} == {"1", "2", "3"},
            "archive cases",
        )
        check(all(r["n"] == "4096" and r["size"] == "4096" for r in group), "fixture")
        if phase == "restore":
            check(all(int(r["verified"]) == 4096 for r in group), "restore")
        result["standard"][phase] = [float(r["ms"]) for r in group]
    snaps = read(stress / "snapshot_scale.json")
    check(snaps["complete"], "archive stress")
    for key, unique in (("cases", 20000), ("dedupe", 1000)):
        x = next(v for v in snaps[key] if v["files"] == 20000)
        check(
            x["unique"] == x["first"]["new_objects"] == unique
            and x["size"] == 4096
            and x["first"]["added_bytes"] == unique * 4096
            and not x["first"]["skipped"]
            and not x["rescan"]["added_bytes"]
            and not x["restore"]["issues"]
            and x["restore"]["verified"] == x["restore"]["files_on_disk"] == 20000,
            key,
        )
        result[key] = {
            k: keep(x[k], "ms peak_rss") for k in ("first", "rescan", "restore")
        }
        result[key].update(
            keep(x["first"], "files new_objects added_bytes"),
            verified=x["restore"]["verified"],
        )
    graph = next(
        x for x in read(stress / "lineage_scale.json")["cases"] if x["runs"] == 100000
    )
    check(
        graph["edges"] == 200000
        and graph["nodes"] == 100002
        and all(len(v) == 3 for v in graph["samples_ms"].values()),
        "lineage",
    )
    result["lineage"] = keep(
        graph, "runs edges nodes samples_ms runs_build_ms query_peak_rss"
    )
    vis = read(stress / "visual_stress.json")
    check(
        vis["image_count"]
        == vis["build"]["encoded"]
        == vis["repeat"]["reused"]
        == 1024,
        "visual coverage",
    )
    result["visual"] = keep(vis["build"], "images_per_s wall_ms peak_rss peak_cuda_mib")
    result["visual"]["profile"] = keep(
        vis["build"]["profile"], "batch precision device"
    )
    queries = vis["queries"]["queries"]
    check(len(queries) == 8 and all(v["rank"] >= 1 for v in queries), "visual queries")
    result["visual"]["queries"] = [
        keep(x, "rank ms with_thumbnails_ms") for x in queries
    ]
    return result


def one_run(folder, tier, *, version, native=False, visual=False):
    m = read(folder / "meters.json")
    ac, cpu = (100, 24) if native else CAPS[tier]
    check(
        m["tier"] == tier
        and m["processor_max_ac_pct"] == [ac, ac]
        and len(set(m["affinity"])) == cpu
        and m["samples"] > 0,
        "resource envelope",
    )
    if not visual:
        d = read(folder / "edition_core.json")
        check(
            d["tier"] == tier
            and d["version"] == version
            and d["complete"]
            and d["verified_files"] == d["archive_hits"] == d["disk_hits"] == 128
            and d["verified_bytes"] == 128 * 4096
            and d["dedupe_new_objects"] == d["dedupe_added_bytes"] == 0
            and d["lineage_runs"] == 126
            and d["lineage_edges"] == 252,
            "core checks",
        )
        r = keep(
            d,
            "first_ms restore_ms dedupe_ms disk_ready_ms archive_query_ms disk_query_ms lineage_ms samples_ms corpus_sha256",
        )
    else:
        d = read(folder / "edition_visual.json")
        check(
            d["complete"]
            and d["version"] == version
            and d["tier"] == tier
            and d["download_calls"] == 0
            and d["blocked"] == (tier == "Locrian"),
            "visual checks",
        )
        r = keep(d, "image_count blocked download_calls")
        if d["blocked"]:
            check(d["download_blocked"] and not d["image_count"], "visual gate")
        else:
            n = d["image_count"]
            check(
                n in (8, 1024)
                and d["build"]["encoded"] == n
                and not d["build"]["skipped"]
                and d["profile"]["mode"] == tier,
                "image count",
            )
            r["fixture_sha256"] = d["fixture_sha256"]
            r["profile"] = keep(d["profile"], "device precision batch threads")
            r["build"] = keep(
                d["build"],
                "wall_ms worker_elapsed_ms worker_images_per_s model_load_ms worker_retired",
            )
            r["runtime_verify_ms"] = d["runtime_verify_ms"]
            keys = "wall_ms ms rank model_loads model_load_ms worker_retired model_held_at_start"
            r["queries"] = [keep(q, keys) for q in d["queries"]["rows"]]
            r["reference"] = keep(d["reference"], keys)
            check(len(r["queries"]) == (8 if n == 1024 else 1), "question count")
            if tier == "Dorian":
                check(
                    d["profile"]["device"] == "cpu"
                    and all(
                        w["worker_retired"]
                        for w in [r["build"], *r["queries"], r["reference"]]
                    ),
                    "Dorian release",
                )
    r["meters"] = keep(
        m,
        "tier workload envelope processor_max_ac_pct affinity samples wall_s tree_rss_mib board_w board_used_mib gpu_initial_w gpu_initial_used_mib system_processor_performance_pct",
    )
    return r


def collect(root):
    base = root / "baseline"
    version = read(root / "core/core-1-Lydian/edition_core.json")["version"]
    check(version in (LEGACY_VERSION, VERSION), "unsupported raw version")
    old = base_results(OLD / "standard", OLD / "stress", old=True)
    new = base_results(base, base)
    check(new["fixture"] == old["fixture"], "different standard archive fixture")
    check(read(base / "index.json")["complete"], "version test")
    env = keep(
        read(base / "disk_index.json"),
        "started cpu physical logical ram_bytes python sqlite os",
    )
    env["gpu"] = read(base / "visual_stress.json")["device"]
    core = {
        t: [one_run(root / f"core/core-{i}-{t}", t, version=version)
            for i in range(1, 4)] for t in TIERS
    }
    check(
        len({x["corpus_sha256"] for trials in core.values() for x in trials}) == 1,
        "core fixtures",
    )
    visual = {t: one_run(root / f"visual/visual-1-{t}", t, version=version,
                         visual=True) for t in TIERS}
    control = {
        t: one_run(
            root / f"{t.lower()}-native/visual-1-{t}", t, version=version,
            native=True, visual=True
        )
        for t in ("Ionian", "Dorian")
    }
    check(
        len(
            {
                x["fixture_sha256"]
                for x in [*visual.values(), *control.values()]
                if not x["blocked"]
            }
        )
        == 1,
        "matched image fixtures",
    )
    large = one_run(root / "lydian/stress-1-Lydian", "Lydian", version=version,
                    native=True, visual=True)
    check(large["image_count"] == 1024, "stress count")
    attempts = []
    for name in ("baseline", "vector-retry", "vector-500k"):
        f = root / name / "vector_scale.json"
        if f.exists():
            case = read(f)["cases"][0]
            if case.get("skipped"):
                check(
                    case["reason"].startswith("estimated ")
                    and "GiB > available" in case["reason"],
                    "unexpected vector error",
                )
                attempts.append(keep(case, "vectors skipped reason"))
            else:
                check(case["width"] == 2048 and len(case["warm_ms"]) == 7, "vectors")
                attempts.append(
                    keep(
                        case,
                        "vectors width matrix_mib first_read_ms warm_ms sqlite_mib",
                    )
                )
    size = next(c["vectors"] for c in attempts if not c.get("skipped"))
    prior = next(
        c
        for c in read(OLD / "stress/vector_scale.json")["cases"]
        if c["vectors"] == size
    )
    old["vectors"] = keep(
        prior, "vectors width matrix_mib first_read_ms warm_ms sqlite_mib"
    )
    stream = read(root / "stream-1m/vector_stream.json")["cases"][0]
    check(
        not stream["skipped"]
        and stream["vectors"]
        == stream["first_top1"]
        == stream["repeat_top1"]
        == 1000000
        and stream["resident_blocks"] == 0
        and stream["width"] == 2048,
        "streaming validation",
    )
    return {
        "version": version,
        "env": env,
        "old": old,
        "current": new,
        "core": core,
        "visual": visual,
        "control": control,
        "stress": large,
        "vectors": attempts,
        "stream": keep(
            stream,
            "vectors width first_read_ms repeat_read_ms query_peak_rss resident_blocks first_top1 repeat_top1 sqlite_mib",
        ),
    }


def visual_summary(r):
    if r["blocked"]:
        return None
    m = r["meters"]
    return {
        **r["profile"],
        "build_s": round(r["build"]["wall_ms"] / 1000, 6),
        "text_s": round(median(q["wall_ms"] for q in r["queries"]) / 1000, 6),
        "reference_s": round(r["reference"]["wall_ms"] / 1000, 6),
        "rss_mib": m["tree_rss_mib"]["peak"],
        "board_peak_w": m["board_w"]["peak"],
        "vram_peak_mib": m["board_used_mib"]["peak"],
    }


def summarize(data):
    check(data["version"] in (LEGACY_VERSION, VERSION), "unexpected version")
    env = data["env"]
    history = []
    old = data["old"]
    current = data["current"].copy()
    current["vectors"] = next(x for x in data["vectors"] if not x.get("skipped"))
    size = current["vectors"]["vectors"]
    check(size == old["vectors"]["vectors"], "vector size mismatch")

    def add(label, load, fn, unit, note, higher=False):
        history.append(
            {
                "label": label,
                "workload": load,
                "old": round(fn(old), 7),
                "current": round(fn(current), 7),
                "unit": unit,
                "note": note,
                "higher": higher,
            }
        )

    add(
        "全盘首次扫描",
        "系统盘元数据",
        lambda x: x["cold"]["ready_ms"] / 1000,
        "秒",
        "条目和系统缓存有变化，新版生成持久缓存",
    )
    add(
        "按扩展名搜索",
        "ext:png",
        lambda x: median(x["queries"]),
        "毫秒",
        "完整扫描后预热 1 次，测 7 次",
    )
    for key, label in (("first", "首次快照"), ("restore", "整份恢复")):
        add(
            label,
            "4,096 × 4 KiB",
            lambda x, k=key: median(x["standard"][k]) / 1000,
            "秒",
            "固定样本，3 轮中位数",
        )
    for key, label in (("first", "首次快照"), ("restore", "整份恢复")):
        add(
            label,
            "20,000 × 4 KiB",
            lambda x, k=key: x["cases"][k]["ms"] / 1000,
            "秒",
            "全部内容唯一，单轮",
        )
    add(
        "去重快照",
        "20,000 份文件，1,000 份内容",
        lambda x: x["dedupe"]["first"]["ms"] / 1000,
        "秒",
        "仅写入 1,000 个内容对象",
    )
    add(
        "版本建库",
        "100 万条",
        lambda x: median(x["index"]["build"]) / 1000,
        "秒",
        "模拟版本元数据，单次",
    )
    add(
        "摘要反查",
        "100 万条",
        lambda x: median(x["index"]["sha_lookup"]) * 1000,
        "微秒",
        "数据库已打开，101 次中位数",
    )
    add(
        "上游追溯",
        "10 万次运行，20 万条边",
        lambda x: median(x["lineage"]["samples_ms"]["upstream"]) / 1000,
        "秒",
        "3 次中位数",
    )
    add(
        "比较上游",
        "相邻的两个输出",
        lambda x: median(x["lineage"]["samples_ms"]["compare"]) / 1000,
        "秒",
        "3 次中位数",
    )
    add(
        "视觉建库",
        "1,024 张，480 × 352",
        lambda x: x["visual"]["images_per_s"],
        "张/秒",
        "通用自动策略，已加载模型",
        True,
    )
    add(
        "文字搜图",
        "1,024 张，8 道题",
        lambda x: median(q["ms"] for q in x["visual"]["queries"]),
        "毫秒",
        "通用自动策略，不含首屏缩略图",
    )
    add(
        "文字首位命中",
        "同一组 8 道题",
        lambda x: sum(q["rank"] == 1 for q in x["visual"]["queries"]),
        "/8",
        "仅适用于这组样本",
        True,
    )
    add(
        "向量首次读取",
        f"{size // 10000} 万 × 2,048 维",
        lambda x: x["vectors"]["first_read_ms"] / 1000,
        "秒",
        "全缓存，含候选读取和排序",
    )
    add(
        "向量缓存查询",
        f"{size // 10000} 万 × 2,048 维",
        lambda x: median(x["vectors"]["warm_ms"]),
        "毫秒",
        "同一矩阵上 7 次中位数",
    )
    tiers = []
    for t, agent in TIERS.items():
        trials = data["core"][t]
        check(len(trials) == 3, "three trials required")
        ac, cores = CAPS[t]
        metrics = {
            k: median(v[k] for v in trials)
            for k in (
                "first_ms",
                "restore_ms",
                "dedupe_ms",
                "archive_query_ms",
                "disk_query_ms",
                "lineage_ms",
            )
        }
        tiers.append(
            {
                "tier": t,
                "agent": agent,
                "ac": ac,
                "cores": cores,
                **metrics,
                "core_peak_mib": median(
                    v["meters"]["tree_rss_mib"]["peak"] for v in trials
                ),
                "visual": visual_summary(data["visual"][t]),
            }
        )
    return {
        "version": data["version"],
        "date": env["started"][:10],
        "cpu": env["cpu"],
        "gpu": env["gpu"],
        "ram_gib": round(env["ram_bytes"] / 2**30, 2),
        "editions": tiers,
        "native": {k: visual_summary(v) for k, v in data["control"].items()},
        "cache_s": data["current"]["cached"]["cache_first_query_ms"] / 1000,
        "calibration_s": data["current"]["cached"]["ready_ms"] / 1000,
        "stream_s": data["stream"]["first_read_ms"] / 1000,
        "stream_rss": data["stream"]["query_peak_rss"] / 2**20,
        "history": history,
    }


def dashboard(out, summary, name):
    raw = json.dumps(summary, ensure_ascii=False, allow_nan=False).replace(
        "<", r"\u003c"
    )
    template = Path(__file__).with_name(name).read_text("utf8")
    check(template.count("__TRACEFS_JSON__") == 1, "template")
    template = template.replace("__TRACEFS_VERSION__", summary["version"])
    (out / "dashboard.html").write_text(
        template.replace("__TRACEFS_JSON__", raw), encoding="utf8", newline="\n"
    )


def write_files(out, data):
    summary = summarize(data)
    dashboard(out, summary, "edition_report.html")
    with (out / "history.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary["history"][0]))
        writer.writeheader()
        writer.writerows(summary["history"])
    with (out / "editions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        records = []
        for edition in summary["editions"]:
            row = dict(edition)
            extra = row.pop("visual")
            records.append({**row, **(extra or {})})
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def local_core(data):
    """Recompute the four native-policy medians from checked per-round samples."""
    check(data["version"] == VERSION and data["workload"] == "local-core",
          "unsupported local measurements")
    check(not data["power_plan_changed"] and not data["affinity_changed"],
          "expected unmodified CPU settings")
    samples = data["samples"]
    check(len(samples) == 16 and len({r["corpus_sha256"] for r in samples}) == 1,
          "expected 16 matched trials")
    metrics = "first_ms dedupe_ms restore_ms disk_query_ms archive_query_ms lineage_ms"
    grouped = []
    for index, (tier, agent) in enumerate(TIERS.items()):
        runs = sorted((s for s in samples if s["tier"] == tier), key=lambda s: s["trial"])
        check([r["trial"] for r in runs] == sorted(r["position"] for r in runs)
              == [1, 2, 3, 4], "incomplete or unbalanced trials")
        workers = 4 - index
        for r in runs:
            check(r["version"] == VERSION and r["agent"] == agent and r["complete"]
                  and r["files"] == r["verified_files"] == r["first_objects"] == 128
                  and r["verified_bytes"] == 128 * r["file_bytes"] == 128 * 4096
                  and r["dedupe_new_objects"] == r["dedupe_added_bytes"] == 0
                  and r["disk_hits"] == r["archive_hits"] == r["lineage_nodes"] == 128
                  and r["lineage_runs"] == 126 and r["lineage_edges"] == 252
                  and r["snapshot_workers"] == workers
                  and r["executor_limits"] == ([workers, workers] if workers > 1 else []),
                  "core integrity or policy mismatch")
            for key in ("disk_query_ms", "archive_query_ms", "lineage_ms"):
                queries = r["samples_ms"][key]
                check(len(queries) == 7 and median(queries) == r[key], "query mismatch")
            check(all(math.isfinite(r[k]) and r[k] >= 0 for k in metrics.split()), "bad timing")
        row = dict(version=VERSION, tier=tier, agent=agent, snapshot_workers=workers,
                   files=128, file_bytes=4096, trials=4)
        row.update({k: round(median(r[k] for r in runs), 4) for k in metrics.split()})
        grouped.append(row)
    check(grouped == data["medians"], "saved medians differ from measured samples")
    return grouped, [keep(r, "trial tier " + metrics) for r in samples]


def local_visual(folder, core):
    """Allow only public fields, including when replaying a saved visual.json."""
    source = read(folder) if folder.is_file() else {
        t: read(folder / t / "edition_visual.json") for t in TIERS
    }
    public = {}
    for tier in TIERS:
        v = source[tier]
        check(v["version"] == core["version"] and v["tier"] == tier
              and v["hardware"] == core["hardware"] and v["complete"]
              and v["blocked"] == (tier == "Locrian") and not v["download_calls"],
              "mismatched visual run")
        entry = keep(v, "version started tier model complete image_count blocked download_calls")
        entry["hardware"] = core["hardware"]
        public[tier] = entry
        if v["blocked"]:
            check(v["download_blocked"] and not v["image_count"], "visual gate")
            entry["download_blocked"] = True
            continue
        check(v["build"]["encoded"] == v["image_count"] == 8 and not v["build"]["skipped"]
              and v["profile"]["mode"] == tier and len(v["queries"]["rows"]) == 1,
              "image or query coverage")
        entry["fixture_sha256"] = v["fixture_sha256"]
        entry["profile"] = keep(v["profile"], "mode device precision batch threads")
        entry["build"] = keep(v["build"], "encoded skipped wall_ms model_load_ms worker_retired")
        keys = "wall_ms ms rank model_load_ms model_held_at_start worker_retired"
        entry["queries"] = {"rows": [keep(v["queries"]["rows"][0], keys)]}
        entry["reference"] = keep(v["reference"], keys)
        for op in (entry["build"], entry["queries"]["rows"][0], entry["reference"]):
            check(math.isfinite(op["wall_ms"]) and op["wall_ms"] > 0, "bad visual timing")
            if tier == "Dorian":
                check(op["worker_retired"] and entry["profile"]["device"] == "cpu",
                      "Dorian worker did not retire")
    check(len({v["fixture_sha256"] for v in public.values() if not v["blocked"]}) == 1
          and len({v["model"] for v in public.values()}) == 1, "different visual fixtures or models")
    return public


def write_local(out, data, visual_dir):
    rows, samples = local_core(data)
    if visual_dir:
        visual = local_visual(visual_dir, data)
        for r in rows:
            v = visual[r["tier"]]
            r["visual_enabled"] = not v["blocked"]
            if r["visual_enabled"]:
                r.update(keep(v["profile"], "device precision batch threads"))
                r.update(build_ms=v["build"]["wall_ms"],
                         text_ms=v["queries"]["rows"][0]["wall_ms"],
                         reference_ms=v["reference"]["wall_ms"])
        (out / "visual.json").write_text(
            json.dumps(visual, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
            encoding="utf8", newline="\n")
    with (out / "editions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = dict(version=data["version"], date=data["env"]["started"][:10],
                   cpu=data["env"]["cpu"], gpu=data["hardware"]["name"],
                   ram_gib=round(data["env"]["ram_bytes"] / 2**30, 2),
                   editions=rows, samples=samples)
    dashboard(out, summary, "edition_local.html")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs",
        type=Path,
        help="Collect new raw measurements instead of rendering saved ones",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--input", type=Path, help="Saved measurements.json")
    parser.add_argument("--visual-dir", type=Path,
                        help="Optional per-tier visual folder or saved visual.json for --input")
    args = parser.parse_args()
    if bool(args.runs) == bool(args.input):
        parser.error("Choose --runs or --input")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.runs and args.visual_dir:
        parser.error("--visual-dir applies only to --input local-core measurements")
    if args.runs:
        data = collect(args.runs.resolve())
        with (out / "measurements.json").open("x", encoding="utf8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
    else:
        data = read(args.input)
    if data.get("workload") == "local-core":
        return write_local(out, data, args.visual_dir)
    if args.visual_dir:
        parser.error("--visual-dir requires local-core measurements")
    write_files(out, data)


if __name__ == "__main__":
    main()
