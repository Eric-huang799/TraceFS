"""Rehearse all six handoff steps with real PNG files and fresh processes."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from tracefs.cli import display
from tracefs.collect import absolute

PROJECT = Path(__file__).resolve().parent
EXAMPLES = PROJECT / "examples"
PYTHON = [sys.executable, "-B", "-S", "-X", "utf8"]


def draw(folder, window):
    folder.mkdir(exist_ok=True)
    template = (EXAMPLES / "plot.py").read_text(encoding="utf-8")
    script = folder / "plot.py"
    script.write_text(template.replace("WINDOW = 1", f"WINDOW = {window}"), encoding="utf-8")
    shutil.copyfile(EXAMPLES / "scores.csv", folder / "scores.csv")
    subprocess.run([*PYTHON, "-I", str(script)], cwd=folder, check=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def demo(base):
    repo = base / ".tracefs"
    source, peer = base / "demo", base / "peer"
    copy = base / "inbox" / "report.png"
    restored = base / "restored"
    print(f"演示目录  {base}", flush=True)

    def cli(*args):
        cmd = [*PYTHON, "-m", "tracefs", "--repo", repo, "--json", *args]
        proc = subprocess.run(cmd, cwd=PROJECT, capture_output=True, encoding="utf-8")
        if proc.returncode:
            raise RuntimeError(proc.stdout or proc.stderr)
        return json.loads(proc.stdout)

    def record(label, run):
        cli("record", label, "--run", run, "--script", "plot.py",
            "--input", "scores.csv", "--output", "loss.png")

    draw(source, 1)
    v1 = {p.name: p.read_bytes() for p in source.iterdir()}
    first = cli("snapshot", source, "--label", "V1", "--env", "local-A")
    require(first["objects"] == 3, "首版应有三个对象")
    print("\n1  归档原始曲线", flush=True)
    display("snapshot", first)

    copy.parent.mkdir()
    shutil.copyfile(source / "loss.png", copy)
    draw(source, 3)
    v2 = {p.name: p.read_bytes() for p in source.iterdir()}
    second = cli("snapshot", source, "--label", "V2", "--env", "local-A")
    require((second["versions"], second["objects"]) == (6, 5), "去重计数异常")
    print("\n2  复制旧图并改名，原目录改用三点滑动平均", flush=True)
    display("snapshot", second)

    hit = cli("trace", copy)
    digest = hashlib.sha256(v1["loss.png"]).hexdigest()
    require(hit == cli("trace", digest), "摘要与副本结果不一致")
    require([x["label"] for x in hit["matches"]] == ["V1"], "旧图应命中 V1")
    current = cli("trace", source / "loss.png")
    require(current["matches"][0]["label"] == "V2", "新图应命中 V2")
    print("\n3  先按文件名找出两版，再按内容区分", flush=True)
    display("search", cli("search", "loss ext:png"))
    print("\n查询改名副本 inbox/report.png，直接查摘要得到相同结果")
    display("trace", hit)
    print("\n查询原位置 demo/loss.png")
    display("trace", current)

    copy.unlink()
    restore = cli("restore", "V1", "--to", restored)
    require({p.name: p.read_bytes() for p in restored.iterdir()} == v1, "恢复内容不符")
    require({p.name: p.read_bytes() for p in source.iterdir()} == v2, "原目录发生变化")
    print("\n4  已移除查询副本，新进程只从归档恢复", flush=True)
    display("restore", restore)

    # A disposable copy keeps the user-facing archive intact.
    with tempfile.TemporaryDirectory(dir=base) as isolated:
        damaged = Path(isolated) / "isolated"
        shutil.copytree(repo, damaged)
        objects = {p.read_bytes(): p for p in (damaged / "objects").rglob("*") if p.is_file()}
        objects[v1["loss.png"]].unlink()
        objects[v1["scores.csv"]].write_bytes(b"corrupt")
        out = Path(isolated) / "out"
        cmd = [*PYTHON, "-m", "tracefs", "--repo", damaged, "--json", "restore", "V1", "--to", out]
        proc = subprocess.run(cmd, cwd=PROJECT, capture_output=True, encoding="utf-8")
        report = json.loads(proc.stdout)
        problems = {i["path"]: i["problem"] for i in report["issues"]}
        require(proc.returncode == 1 and not out.exists() and
                problems == {"loss.png": "missing", "scores.csv": "corrupt"}, "异常验收失败")
        print("\n5  在隔离库中模拟损坏，以下是预期的失败报告", flush=True)
        display("restore", report)

    record("V1", "L07")
    record("V2", "L08")
    require([r["run"] for r in cli("trace", digest)["runs"]] == ["L07"], "补录异常")
    draw(peer, 1)
    cli("snapshot", peer, "--label", "W1", "--env", "local-B")
    record("W1", "W02")
    final = cli("trace", restored / "loss.png")
    require([r["run"] for r in final["runs"]] == ["L07", "W02"], "遗漏来源候选")
    print("\n6  补录三次运行，在另一个本地目录独立生成相同的图", flush=True)
    display("trace", final)
    print(f'\n演示通过。可继续在项目根目录运行\npython -m tracefs --repo "{repo}" search "run:L07"')


def main():
    parser = argparse.ArgumentParser(description="用新建的本地目录演示 TraceFS")
    parser.add_argument("--dir", type=Path, help="指定一个尚不存在的演示目录")
    args = parser.parse_args()
    try:
        if args.dir:
            base = absolute(args.dir)
            base.mkdir(parents=True)
        else:
            work = absolute(PROJECT / "work")
            work.mkdir(exist_ok=True)
            base = Path(tempfile.mkdtemp(prefix="demo-", dir=work))
        demo(base)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"演示未完成  {exc}\n")


if __name__ == "__main__":
    main()
