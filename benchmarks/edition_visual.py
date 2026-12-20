"""End-to-end, offline edition benchmark for Windows VisualSession.

Run each tier in its own process with TRACEFS_MODELS (or TRACEFS_VL_DIR)
and TRACEFS_VISUAL_PYTHON pointing at an existing local installation.

    python -B -m benchmarks.edition_visual --tier Dorian --out work/dorian
    python -B -m benchmarks.edition_visual --tier Lydian --images 1024 --out work/stress

A cold run starts a new worker and empty index. It does not flush the OS
file cache, change power settings or preload any model. The default compares
one matched text query and one resized, uncached reference in all three visual
tiers. Only the 1024-image run uses the eight-question stress workload.
"""
import argparse
import hashlib
import json
import os
import statistics
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from tracefs import collect, edition, visual_install
from tracefs.version import VERSION
from tracefs.visual import VisualSession
from winbuild.hardware_build import build as build_probe


def _ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def _fixtures(tmp, count):
    from PIL import Image

    from .visual import QUESTIONS, fixtures

    root = tmp / "images"
    root.mkdir()
    if count == 8:
        # Keep the original generator, extensions, opaque names and timestamps.
        source = tmp / "source"
        source.mkdir()
        paths = [file.rename(root / file.name) for file in fixtures(source)[:8]]
    else:
        from .visual_stress import extra_images

        paths = fixtures(root)
        paths.extend(extra_images(root, count - len(paths)))
    if len(paths) != count or len(list(root.iterdir())) != count:
        raise RuntimeError("生成的图片数不符合预期")
    checksum = hashlib.sha256()
    hashes = set()
    for path in paths:
        with Image.open(path) as image:
            if image.size != (480, 352):
                raise RuntimeError("图片尺寸不符合基准要求")
        digest = hashlib.sha256(path.read_bytes()).digest()
        hashes.add(digest)
        checksum.update(path.name.encode("ascii") + b"\0" + digest)
    reference = tmp / "reference.png"
    with Image.open(paths[0]) as image:
        image.resize((282, 208)).save(reference)
    if len(hashes) != count or hashlib.sha256(reference.read_bytes()).digest() in hashes:
        raise RuntimeError("基准图片重复或参考图意外命中索引缓存")
    questions = QUESTIONS if count == 1024 else QUESTIONS[:1]
    return root, paths, reference, questions, checksum.hexdigest()


class _ObservedState(dict):
    """Pass through real worker state and retain transient loads before CPU retirement."""

    def __init__(self, state):
        super().__init__(state)
        self.ready = threading.Event()
        self.reset()

    def reset(self):
        self.profile = dict(self.get("profile") or {})
        self.model_ms = 0
        self.load_count = 0
        self.ready_ms = None
        self.index_ms = None
        self.ready.clear()
        self.start = time.perf_counter()

    def update(self, *args, **kwargs):
        message = dict(*args, **kwargs)
        super().update(message)
        if message.get("stage") == "index" and message.get("loaded") is True:
            self.index_ms = _ms(self.start)
        if message.get("profile"):
            self.profile = dict(message["profile"])
            if "load_ms" in message:
                self.model_ms += message["load_ms"]
                self.load_count += 1
                self.ready_ms = _ms(self.start)
        self.ready.set()


def _operation(session, action, *, stress=False, **params):
    observed = session.data
    with session.lock:
        held = bool(observed.get("profile")) and session.proc is not None
        observed.reset()
    session.dispatch(action, **params)
    deadline = observed.start + (3600 if action == "build" else 600)
    while True:
        with session.lock:
            if observed.get("error"):
                raise RuntimeError(observed["error"])
            if stress and observed.profile.get("device") == "cpu":
                raise RuntimeError("压力测试要求 CUDA，运行时已回退 CPU，已停止")
            if not observed["busy"] and not observed["searching"]:
                result = session.dispatch("result") if action == "search" else None
                elapsed = _ms(observed.start)
                retired = session.proc is None
                break
            observed.ready.clear()
        if time.perf_counter() >= deadline:
            raise TimeoutError(f"视觉基准超时，阶段 {action}")
        observed.ready.wait(1)

    if not observed.profile:
        raise RuntimeError("未收到实际编码参数，无法确认视觉档位")
    measured = {
        "wall_ms": elapsed,
        "model_load_ms": observed.model_ms,
        "model_loads": observed.load_count,
        "worker_index_ready_ms": observed.index_ms,
        "model_ready_ms": observed.ready_ms,
        "model_held_at_start": held,
        "worker_retired": retired,
        "profile": observed.profile,
    }
    if session.limits["tier"] == "Dorian" and not retired:
        raise RuntimeError("Dorian 任务完成后工作进程仍然驻留")
    return measured, result


def _query(session, expected, count, **params):
    measured, result = _operation(session, "search", stress=count == 1024, **params)
    if not result or result["count"] != count or not result["rows"]:
        raise RuntimeError("查询未覆盖完整的基准图库")
    # The actual desktop returns one page. Never infer ranks beyond that page.
    names = [row["name"] for row in result["rows"]]
    rank = names.index(expected.name) + 1 if expected.name in names else None
    measured.update(
        expected=expected.name,
        first=names[0],
        rank=rank,
        returned=len(names),
        hit_at_1=rank == 1,
        question=params.get("text"),
        **{key: result[key] for key in ("ms", "query_ms", "rank_ms", "filter_ms", "with_preview_ms")},
    )
    return measured


def _verify_runtime(home):
    start = time.perf_counter()
    runtime = visual_install.runtime_state(home)
    if not visual_install.model_files_present(runtime["models"]):
        raise ValueError("没有本地 Qwen3-VL-Embedding-2B 权重，请指定 TRACEFS_MODELS 或 TRACEFS_VL_DIR")
    python = runtime["python"]
    if not python.is_absolute() or not python.is_file():
        raise ValueError("请设置 TRACEFS_VISUAL_PYTHON 指向已有的本地 Python")
    info = visual_install.probe(python, temp=home / "tmp")
    if not info.get("ok"):
        raise RuntimeError(info.get("error", "视觉运行环境验证失败"))
    visual_install.remember_verification(home, python, info)
    return info, _ms(start)


def _run_visual(tmp, home, report):
    count = report["image_count"]
    root, targets, ref, questions, fingerprint = _fixtures(tmp, count)
    report["fixture_sha256"] = fingerprint
    report["runtime"], report["runtime_verify_ms"] = _verify_runtime(home)
    if count == 1024 and not report["runtime"].get("cuda"):
        raise ValueError("1024 张压力测试需要可用的 PyTorch CUDA 环境")
    session = VisualSession(home)
    try:
        status = session.dispatch("select", path=str(root))
        if not status["available"] or status["loaded"] or status["info"] or session.proc:
            raise RuntimeError("需要已验证的运行环境、空索引和未启动的工作进程")
        session.data = _ObservedState(session.data)
        build, _ = _operation(session, "build", stress=count == 1024)
        stats = session.data["progress"]
        if not (stats["finished"] and stats["unique"] == stats["encoded"] == stats["total"] == count):
            raise RuntimeError("未完整编码基准样本")
        profile = build["profile"]
        if profile["mode"] != report["tier"]:
            raise RuntimeError("实际编码策略与选定档位不一致")
        build.update(
            encoded=stats["encoded"],
            skipped=stats["skipped"],
            reused=stats["reused"],
            worker_elapsed_ms=stats["elapsed"],
            worker_images_per_s=round(count * 1000 / stats["elapsed"], 3),
            images_per_s=round(count * 1000 / build["wall_ms"], 3),
        )
        report.update(build=build, profile=profile, device=profile["name"])
        rows = [_query(session, targets[i], count, text=q) for i, q in enumerate(questions)]
        report["queries"] = {
            "count": len(rows),
            "top1": sum(row["hit_at_1"] for row in rows),
            "top3": sum(row["rank"] is not None and row["rank"] <= 3 for row in rows),
            "median_ms": statistics.median(row["ms"] for row in rows),
            "median_wall_ms": statistics.median(row["wall_ms"] for row in rows),
            "rows": rows,
        }
        report["reference"] = _query(session, targets[0], count, reference=str(ref))
    finally:
        session.close()


def _check_blocked(home):
    try:
        VisualSession(home)
    except ValueError as exc:
        visual_reason = str(exc)
    else:
        raise RuntimeError("Locrian 未拒绝打开视觉会话")
    try:
        edition.require_download()
    except ValueError:
        return {"blocked": True, "download_blocked": True, "reason": visual_reason}
    raise RuntimeError("Locrian 未拒绝下载")


def _run(tmp, tier, count):
    # Compile the same x64 helper used in the installer. Both it and the
    # selection marker live inside the benchmark's private directory.
    build_probe(tmp)
    (tmp / edition.MARKER).write_text(
        json.dumps({"edition": tier, "version": VERSION}), encoding="utf-8"
    )
    limits = edition.resolve(tmp, frozen=True)
    if not limits["hardware"] or limits["tier"] != tier:
        raise ValueError(f"本机无法运行指定档位 {tier}。{limits['reason']}")
    report = {
        "version": VERSION,
        "started": datetime.now(UTC).isoformat(),
        "tier": tier,
        "hardware": limits["hardware"],
        "policy": limits,
        "model": visual_install.MODEL_NAME,
        "image_count": count if limits["visual"] else 0,
        "workload": "blocked" if not limits["visual"] else "stress" if count == 1024 else "matched",
        "blocked": False,
        "preload_requested": False,
        "measurement": {
            "build": "New VisualSession worker and empty index. Wall includes worker and model load.",
            "worker": "Gallery.build elapsed. Includes lazy CPU load, excludes eager GPU load.",
            "query": "ms excludes previews. wall_ms includes IPC, previews and CPU worker retirement.",
            "cache": "No explicit preload or OS cache flush. Retained GPU weights may service queries.",
            "accuracy": "First result page only. Null rank means outside the page. Reference resized to 282x208.",
            "legacy": "Shares visual_stress fixtures at 1024. Legacy build started after loading Qwen.",
        },
    }
    home = tmp / "profile"
    # Inject only the chosen marker's real, hardware-capped policy into this
    # process. Do not change the installation or patch model, worker or timing.
    with (
        patch.object(edition, "_current", return_value=limits),
        patch.object(visual_install, "fetch", side_effect=AssertionError("offline benchmark")) as fetch,
    ):
        if limits["visual"]:
            _run_visual(tmp, home, report)
        else:
            report.update(_check_blocked(home))
        if fetch.called:
            raise RuntimeError("基准不允许下载")
    report.update(complete=True, download_calls=0, finished=datetime.now(UTC).isoformat())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=edition.DESKTOP, required=True)
    parser.add_argument("--images", choices=(8, 1024), type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.images == 1024 and args.tier != "Lydian":
        parser.error("1024 张压力测试仅支持 Lydian")
    out = collect.absolute(args.out)
    out.mkdir(parents=True, exist_ok=True)
    target = collect.absolute(out / "edition_visual.json")
    if target.exists():
        parser.error("结果文件已存在，请为本次基准选择另一输出目录")
    with tempfile.TemporaryDirectory(prefix=".tracefs-edition-", dir=out) as temp:
        tmp = Path(temp)
        env = {
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TEMP": temp,
            "TMP": temp,
        }
        for key in ("HF_HOME", "TORCH_HOME", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR",
                    "NUMBA_CACHE_DIR", "TRITON_CACHE_DIR"):
            env[key] = str(tmp / key)
        with patch.dict(os.environ, env):
            report = _run(tmp, args.tier, args.images)
    with target.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    print(target)


if __name__ == "__main__":
    main()
