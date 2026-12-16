"""Opt-in Windows ↔ WSL acceptance demo. All Linux writes go to one mkdtemp tree."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from demo import PROJECT, EXAMPLES, PYTHON, require
from tracefs.cli import display
from tracefs.collect import absolute


def prepare(root, window):
    root.mkdir(exist_ok=True)
    template = (EXAMPLES / "plot.py").read_text(encoding="utf-8")
    source = template.replace("WINDOW = 1",
        "import json\nWINDOW = json.loads(Path('settings.json').read_text())['window']")
    source += f"\n# curve revision {window}\n"
    (root / "plot.py").write_bytes(source.encode("utf-8"))
    (root / "settings.json").write_bytes(json.dumps({"window": window}).encode("ascii"))
    (root / "scores.csv").write_bytes((EXAMPLES / "scores.csv").read_bytes())


def hashes(root):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}


def fixture():
    """Run inside Linux, keeping the temporary project alive between host requests."""
    require(sys.platform == "linux", "仅在 Linux 内运行样例进程")
    with tempfile.TemporaryDirectory(prefix="tracefs-", dir="/tmp") as name:
        root = Path(name) / "实验 project"
        prepare(root, 1)
        edge = Path(name) / "edge"
        edge.mkdir()
        (edge / "A.txt").write_bytes(b"uppercase")
        (edge / "a.txt").write_bytes(b"lowercase")
        (edge / "raw.bin").write_bytes(bytes(range(256))*4096 + b"\x1a")
        print(json.dumps(dict(root=str(root), edge=str(edge), python=sys.version.split()[0])),
              flush=True)
        for action in sys.stdin:
            action = action.strip()
            if action == "next":
                prepare(root, 3)
                print("{}", flush=True)
            elif action == "reset_output":
                (root/"loss.png").unlink(missing_ok=True)
                print("{}",flush=True)
            elif action == "inspect":
                data = (root / "loss.png").read_bytes()
                print(json.dumps(dict(hashes=hashes(root), image=base64.b64encode(data).decode())),
                      flush=True)
            elif action == "close":
                break
    print(json.dumps(dict(removed=not Path(name).exists())), flush=True)


@contextmanager
def linux_sample(distro):
    cmd = ["wsl.exe", "--distribution", distro, "--cd", str(PROJECT), "--exec",
           "python3", "-B", "-S", "-X", "utf8", "demo_wsl.py", "--fixture"]
    # wsl.exe may emit UTF-16LE startup diagnostics before Linux writes UTF-8.
    # Never mix those bytes into the demo's UTF-8 streams.
    with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=diagnostics
    ) as proc:
        def ask(action=None):
            if action:
                proc.stdin.write((action+"\n").encode())
                proc.stdin.flush()
            raw = proc.stdout.readline()
            if not raw.startswith(b"{"):
                diagnostics.seek(0)
                data = diagnostics.read(4096) or raw
                codec = "utf-16le" if b"\x00" in data else "utf-8"
                detail = data.decode(codec, errors="replace").strip()
                raise ValueError(f"无法读取 WSL 测试目录，请检查 {distro} 及 python3。{detail}")
            return json.loads(raw)

        info = ask()
        try:
            yield info, ask
        finally:
            clean = ask("close")
            proc.stdin.close()
            require(proc.wait(timeout=20) == 0 and clean["removed"], "Linux 临时目录清理失败")


def demo(base, distro):
    repo = base / ".tracefs"
    roles = ["--script", "plot.py", "--input", "scores.csv",
             "--config", "settings.json", "--output", "loss.png"]

    def cli(*args, code=0):
        cmd = [*PYTHON, "-m", "tracefs", "--repo", repo, "--json", *args]
        proc = subprocess.run(cmd, cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=90)
        require(proc.returncode == code, f"{args}\n{proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout)

    copy = base / "inbox" / "report.png"
    copy.parent.mkdir()
    with linux_sample(distro) as (info, ask):
        root = info["root"]
        print(f"1  {distro}  Python {info['python']}  {root}", flush=True)
        for label, run in [("V1", "L07"), ("V2", "L08")]:
            if label == "V2":
                ask("next")
            result = cli("run", root, "--wsl", distro, "--label", label, "--run", run, *roles)
            actual = ask("inspect")
            require(result["files"] == 4 and result["evidence"] == "observed", "清单不完整")
            if label == "V1":
                first = actual["hashes"]
                copy.write_bytes(base64.b64decode(actual["image"]))
            else:
                second = actual["hashes"]
            print(f"   {run}  {label}  {actual['hashes']['loss.png']}", flush=True)

        print("2  在 Windows 反查旧副本并在线核对新图", flush=True)
        old = cli("trace", copy)
        current = cli("trace", second["loss.png"], "--live")
        for hit, expected, run, state in [(old, first, "L07", "history"),
                                         (current, second, "L08", "current")]:
            require([m["state"] for m in hit["matches"]] == [state], f"版本状态异常 {hit}")
            require([r["run"] for r in hit["runs"]] == [run], "来源候选异常")
            require({f["path"]: f["sha256"] for f in hit["runs"][0]["files"]} == expected,
                    "Linux 独立计算的各项摘要与运行清单不符")
            display("trace", hit)
        require(old == cli("trace", first["loss.png"]), "副本与摘要反查不一致")

        print("3  核对大小写、只记录摘要及采集失败后的旧清单", flush=True)
        edge = cli("snapshot", info["edge"], "--wsl", distro, "--label", "edge", "--max-mib", "1")
        require((edge["files"], edge["index_only"]) == (3, 1), "大小写或归档上限异常")
        large = hashlib.sha256(bytes(range(256))*4096 + b"\x1a").hexdigest()
        require(cli("trace", large)["archive"] == "index_only", "大文件摘要错误")
        out = base / "case-conflict"
        refused = cli("restore", "edge", "--to", out, code=1)
        require("冲突" in refused["error"] and not out.exists(), "未识别目标大小写冲突")
        cli("restore", "edge", "--to", base / "single", "--file", "a.txt")
        require((base / "single" / "a.txt").read_bytes() == b"lowercase", "大小写精确选择失败")
        cli("snapshot", root+"/missing", "--wsl", distro, "--label", "incomplete", code=1)
        require([s["label"] for s in cli("list")["snapshots"]] == ["V1", "V2", "edge"],
                "错误地发布了不完整快照")

    copy.unlink()
    print("4  Linux 测试源与改名副本均已移除，在 Windows 恢复 V1", flush=True)
    out = base / "restored"
    restored = cli("restore", "V1", "--to", out)
    require(hashes(out) == first, "恢复后与 Linux 端独立摘要不一致")
    display("restore", restored)
    windows = base / "windows"
    prepare(windows, 1)
    cli("run", windows, "--env", "windows", "--label", "W1", "--run", "W02", *roles)
    final = cli("trace", out / "loss.png")
    candidates = [r["run"] for r in final["runs"]]
    require(candidates == ["L07", "W02"], f"跨环境候选与预期不同 {candidates}")
    print("5  Windows 独立运行同一脚本，核对全部候选", flush=True)
    display("trace", final)
    report = dict(distro=distro, linux_python=info["python"], windows_python=sys.version.split()[0],
                  v1=first, v2=second, live=current["matches"][0]["state"],
                  restored=restored["verified"], verified_after_cleanup=True,
                  candidates=candidates, case_conflict_refused=True, index_only=edge["index_only"])
    (base / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n联调通过  {base}")


def main():
    parser = argparse.ArgumentParser(description="在 WSL 临时目录实测两次运行和 Windows 反查恢复")
    parser.add_argument("--distro", default="Ubuntu-24.04")
    parser.add_argument("--dir", type=Path)
    parser.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture:
        fixture()
        return
    try:
        if args.dir:
            base = absolute(args.dir)
            base.mkdir(parents=True)
        else:
            work = absolute(PROJECT / "work")
            work.mkdir(exist_ok=True)
            base = Path(tempfile.mkdtemp(prefix="wsl-", dir=work))
        demo(base, args.distro)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"联调未完成  {exc}\n")


if __name__ == "__main__":
    main()
