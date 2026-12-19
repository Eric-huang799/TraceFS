"""Real-model stress test for the visual index and query path.

The model is loaded once.  A deterministic fixture set (the same eight labelled
targets as benchmarks.visual, plus additional synthetic images) is indexed with
the encoder's automatic batch/precision profile.  The script also measures a
forced larger batch without assuming it fits; Qwen's OOM fallback is part of
the measured behaviour.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import tempfile
import time

import psutil

os.environ.update(
    HF_HUB_OFFLINE="1",
    TRANSFORMERS_OFFLINE="1",
    HF_HUB_DISABLE_TELEMETRY="1",
    TOKENIZERS_PARALLELISM="false",
    OPENBLAS_NUM_THREADS="2",
    MKL_NUM_THREADS="2",
    OMP_NUM_THREADS="4",
)

from PIL import Image, ImageDraw

from .snapshot_scale import environment, PeakSampler
from .visual import QUESTIONS, fixtures
from tracefs.visual import runtime
from tracefs.visual_qwen import Qwen
from tracefs.visual_worker import Gallery, tick


def extra_images(root, count, seed=9817):
    rng = random.Random(seed)
    paths = []
    for i in range(count):
        image = Image.new("RGB", (480, 352), "white")
        draw = ImageDraw.Draw(image)
        color = rng.choice(["#1988d3", "#6633ba", "#149056", "#de5b23", "#bd263e", "#222534"])
        kind = i % 4
        if kind == 0:
            points = [(rng.randint(30, 449), rng.randint(30, 321)) for _ in range(rng.randint(3, 16))]
            draw.line(sorted(points), fill=color, width=6)
        elif kind == 1:
            for j in range(7):
                draw.rectangle((32 + j * 59, rng.randint(30, 292), 76 + j * 59, 310), fill=color)
        elif kind == 2:
            for _ in range(rng.randint(3, 16)):
                x, y = rng.randint(30, 449), rng.randint(30, 321)
                draw.rectangle((x - 24, y - 24, x + 24, y + 24), fill=color)
        else:
            for _ in range(rng.randint(3, 16)):
                x, y = rng.randint(30, 449), rng.randint(30, 321)
                draw.ellipse((x - 24, y - 24, x + 24, y + 24), fill=color)
        ext = ("webp", "png", "jpg", "png")[i % 4]
        path = root / f"extra-{seed}-{i:06d}.{ext}"
        image.save(path)
        when = 1700500000 + i * 37
        os.utime(path, (when, when))
        paths.append(path)
    return paths


def query_report(gallery, targets, device=None):
    rows = []
    started = time.perf_counter()
    for index, question in enumerate(QUESTIONS):
        t = time.perf_counter()
        result = gallery.search(text=question)
        elapsed = tick(t)
        rank = next(j + 1 for j, (_, row) in enumerate(gallery.ranked)
                    if row[1] == str(targets[index]))
        rows.append(dict(question=question, target=targets[index].name, rank=rank,
                         ms=result["ms"], query_ms=result["query_ms"],
                         rank_ms=result["rank_ms"], with_thumbnails_ms=elapsed))
    reference_src = targets[0]
    reference = reference_src.parent / "reference.png"
    with Image.open(reference_src) as image:
        image.resize((282, 208)).save(reference)
    t = time.perf_counter()
    reference_result = gallery.search(reference=str(reference))
    reference_ms = tick(t)
    reference_rank = next(j + 1 for j, (_, row) in enumerate(gallery.ranked)
                          if row[1] == str(reference_src))
    t = time.perf_counter()
    webp_result = gallery.search(text=QUESTIONS[0], extensions=["webp"])
    webp_ms = tick(t)
    paths = [row[1] for _, row in gallery.ranked]
    return dict(
        queries=rows,
        top1=sum(row["rank"] == 1 for row in rows),
        top3=sum(row["rank"] <= 3 for row in rows),
        median_ms=statistics.median(row["ms"] for row in rows),
        median_with_thumbnails_ms=statistics.median(row["with_thumbnails_ms"] for row in rows),
        reference_rank=reference_rank,
        reference_ms=reference_ms,
        webp_count=webp_result["count"],
        webp_only=all(Path(p).suffix == ".webp" for p in paths),
        webp_ms=webp_ms,
        reference_total_ms=round((time.perf_counter() - started) * 1000, 3),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--images", type=int, default=1024)
    parser.add_argument("--oom-batch", type=int, default=96)
    parser.add_argument("--oom-images", type=int, default=96)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.smoke:
        args.images = min(160, args.images)
        args.oom_images = 32
    with tempfile.TemporaryDirectory(prefix="tracefs-visual-stress-") as temp:
        root = Path(temp) / "images"
        root.mkdir()
        targets = fixtures(root)
        extras = extra_images(root, max(0, args.images - len(targets)))
        images = targets + extras
        encoder = Qwen(runtime()[1])
        report = environment()
        report.update(
            model="Qwen3-VL-Embedding-2B",
            model_root=str(runtime()[1]),
            device=encoder.label,
            dtype=str(encoder.dtype),
            load_ms=encoder.load_ms,
            automatic_profile=dict(encoder.profile),
            image_count=len(images),
            image_sizes=sorted({Image.open(p).size for p in images[:8]}),
            formats=sorted({p.suffix for p in images}),
        )
        gallery = Gallery(Path(temp) / "visual.sqlite3", root, encoder)
        try:
            sampler = PeakSampler()
            if encoder.device == "cuda":
                encoder.torch.cuda.reset_peak_memory_stats()
            t = time.perf_counter()
            stats = list(gallery.build(encoder.batch))[-1]
            build_wall = tick(t)
            report["build"] = dict(
                stats,
                wall_ms=build_wall,
                peak_rss=sampler.finish(),
                images_per_s=round(len(images) * 1000 / build_wall, 3),
                peak_cuda_mib=round(encoder.torch.cuda.max_memory_allocated() / 2 ** 20, 3)
                if encoder.device == "cuda" else None,
                profile=dict(encoder.profile),
            )
            assert stats["encoded"] == len(images)
            sampler = PeakSampler()
            t = time.perf_counter()
            again = list(gallery.build(encoder.batch))[-1]
            report["repeat"] = dict(again, wall_ms=tick(t), peak_rss=sampler.finish())
            report["queries"] = query_report(gallery, targets)
            report["query_peak_rss"] = psutil_peak()
        finally:
            gallery.close()
        # A forced batch is a stress probe, not the production default.
        if args.oom_batch and args.oom_images:
            probe_root = Path(temp) / "probe"
            probe_root.mkdir()
            for path in extras[: args.oom_images]:
                shutil.copy2(path, probe_root / path.name)
            probe = Gallery(Path(temp) / "probe.sqlite3", probe_root, encoder)
            try:
                if encoder.device == "cuda":
                    encoder.torch.cuda.reset_peak_memory_stats()
                before = dict(encoder.profile)
                t = time.perf_counter()
                stats = list(probe.build(args.oom_batch))[-1]
                report["forced_batch"] = dict(
                    requested_batch=args.oom_batch,
                    images=len(list(probe_root.iterdir())),
                    wall_ms=tick(t),
                    stats=stats,
                    profile_before=before,
                    profile_after=dict(encoder.profile),
                    oom_fallback=bool(encoder.profile.get("oom_fallback")),
                    peak_cuda_mib=round(
                        encoder.torch.cuda.max_memory_allocated() / 2 ** 20, 3
                    ) if encoder.device == "cuda" else None,
                )
            finally:
                probe.close()
    report.update(complete=True, finished=datetime.now(timezone.utc).isoformat())
    (out / "visual_stress.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: report[k] for k in (
        "image_count", "load_ms", "automatic_profile", "build", "repeat",
        "queries", "forced_batch") if k in report}, ensure_ascii=False, indent=2))


def psutil_peak():
    return psutil.Process().memory_info().peak_wset


if __name__ == "__main__":
    main()
