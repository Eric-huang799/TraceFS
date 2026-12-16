"""Paired small-tree probe. Optional parent lookups exist only in this experiment."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep

from PIL import Image
from tracefs.disk import DiskIndex
from tracefs.semantic import project, ranking

DATES = dict(start="2026-01-01", end="2026-07-01")
TOPICS = ("数值积分", "聚类分析", "时域采样", "蚁群搜索", "温度拟合", "矩阵分解", "图像去噪", "路径规划")


def fixture(root):
    labels, targets, excluded = {}, {}, set()

    def add(folder, sub, topic, declaration, code, stamp, relevant=True):
        path = root / folder / sub / "panel.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        if declaration:
            (root / folder / "draw.m").write_text(f"%% {topic}\n{declaration}\n", encoding="utf-8")
        buf = BytesIO()
        Image.new("RGB", (25, 18), (code, 60, 170)).save(buf, format="PNG")
        path.write_bytes(buf.getvalue())
        when = datetime.fromisoformat(stamp).timestamp()
        os.utime(path, (when, when))
        if not DATES["start"] <= stamp[:10] <= DATES["end"]:
            excluded.add(path)
        else:
            labels[path] = topic if relevant else None
            if relevant:
                targets[topic] = sha256(buf.getvalue()).hexdigest()

    for i, topic in enumerate(TOPICS):
        sub = ("", "", "", "results", "figures", "Results", "figures", "results")[i]
        ref = f"{sub}/panel.png" if sub else "panel.png"
        if i == 4:
            ref = ref.replace("/", "\\")
        if i == 5:
            ref = "./results/PANEL.png"
        line = f"saveas(gcf,'{ref}');" if i != 7 else "saveas(gcf,fullfile('results','panel.png'));"
        stamp = {3:"2026-01-01T00:00:00", 4:"2026-07-01T23:59:59"}.get(i, f"2026-04-0{i+1}")
        add(f"p{i}", sub, topic, line, i, stamp)
    for i in (1, 2):
        add(f"备份{i}", "results", TOPICS[3], "saveas(gcf,'results/panel.png');", 3, f"2026-03-0{i}")
    add("相邻", "results", TOPICS[3], "saveas(gcf,'figures/panel.png');", 22, "2026-06-06", False)
    add("无脚本", "figures", "", "", 23, "2026-06-07", False)
    add("多层", "trial/results", TOPICS[6], "saveas(gcf,'results/panel.png');", 24, "2026-06-08", False)
    for i, stamp in enumerate(("2025-12-31T23:59:59", "2026-07-02T00:00:00")):
        add(f"界外{i}", "results", TOPICS[3], "saveas(gcf,'results/panel.png');", 30+i, stamp)
    return labels, targets, excluded


def run_query(index, topic, extend):
    query = topic + " MATLAB"
    if not extend:
        return index.pictures(query, **DATES)["rows"]
    # Use all in-window PNGs only in this generated tree. Fail if any cap would bias the comparison.
    result = index.query("file: ext:png", limit=4096, **DATES)
    if result["total"] > 32:
        raise AssertionError("fixture exceeds the digest window")
    scripts = {}

    def scan(folder):
        if folder not in scripts:
            entries = scripts[folder] = []
            for script in index._path(folder).glob("*.m"):
                with index._path(script).open("rb") as stream:
                    data = stream.read(262145)
                if len(data) <= 262144:
                    entries.append((PurePosixPath(script.name), *project.parse_script(data)))
        return scripts[folder]

    hits = []
    for row in result["rows"]:
        path = Path(row["path"])
        local = scan(path.parent)
        if local:
            clue = project.match({(0, "."):local}, {"snapshot":0, "path":path.name})
        elif path.parent.name.casefold() in {"figures", "results"} and path.parent.parent.is_relative_to(index.roots[0]):
            ref = path.relative_to(path.parent.parent).as_posix().casefold()
            clues = [f"MATLAB · 输出路径 · {source} · {title}"
                     for source, title, names in scan(path.parent.parent)
                     if any(PurePosixPath(n.replace("\\", "/")).as_posix().casefold()==ref for n in names)]
            if not clues:
                continue
            clue = max(clues)
        else:
            continue
        row.update(clue=clue, copies=[])
        hits.append(dict(rank_score=0.0, versions=[row]))
    project.rerank(query, ranking.query_terms(query), hits)
    grouped = {}
    for hit in sorted(hits, key=lambda h: -round(h["rank_score"], 6)):
        row = hit["versions"][0]
        digest = sha256(index._image(index._path(row["path"]))[0]).hexdigest()
        if digest in grouped:
            grouped[digest]["copies"].append(row)
        else:
            grouped[digest] = row
    return list(grouped.values())


def measure(index, labels, targets, excluded):
    stats = {}
    for variant in ("same", "parent"):
        stats[variant] = dict(ranks={}, wrong=set(), ms=[], paths=set())
    for repeat in range(8):
        for i, topic in enumerate(TOPICS):
            for variant in (("same","parent") if (i+repeat)%2 else ("parent","same")):
                start = perf_counter_ns()
                rows = run_query(index, topic, variant=="parent")
                elapsed = (perf_counter_ns()-start)/1e6
                st = stats[variant]
                if repeat:
                    st["ms"].append(round(elapsed, 4))
                digests = []
                for row in rows:
                    d = sha256(Path(row["path"]).read_bytes()).hexdigest()
                    digests.append(d)
                    for item in [row, *row["copies"]]:
                        path = Path(item["path"])
                        assert path not in excluded and sha256(path.read_bytes()).hexdigest() == d
                        st["paths"].add(path)
                        truth = labels[path]
                        if item["clue"] and (not truth or truth not in item["clue"]):
                            st["wrong"].add(path.relative_to(index.roots[0]).as_posix())
                assert len(digests) == len(set(digests))
                rank = digests.index(targets[topic])+1 if targets[topic] in digests else None
                assert st["ranks"].setdefault(topic, rank) == rank
    for st in stats.values():
        st.update(median_ms=round(median(st["ms"]), 3), paths=len(st["paths"]),
                  hits3=sum(bool(r and r<=3) for r in st["ranks"].values()), wrong=sorted(st["wrong"]))
    return dict(queries=len(TOPICS), negative_paths=sum(v is None for v in labels.values()),
                out_of_range=len(excluded), trials_per_query=7, results=stats)


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)/"projects"
        truth = fixture(root)
        idx = DiskIndex(Path(tmp)/"cache", [root])
        try:
            end = monotonic()+15
            while not idx.status()["ready"]:
                if monotonic() > end:
                    raise TimeoutError("index startup")
                sleep(.03)
            print(json.dumps(measure(idx, *truth), ensure_ascii=False, indent=2))
        finally:
            idx.close()


if __name__ == "__main__":
    main()
