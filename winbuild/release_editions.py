"""Assemble and verify the nine Windows x64 installers. No Git or network writes."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from . import package_release as release
from .edition_installer import AGENT, DESKTOP, EDITIONS, build_installer, verify_installations

VERSION = release.VERSION
NAMES = ("Auto", *EDITIONS)


def filename(edition, version=VERSION):
    if edition not in NAMES:
        raise ValueError("unknown edition")
    return f"TraceFS-{version}-{edition}-win-x64.exe"


def _write(z, name, data):
    info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = 0x20
    z.writestr(info, data)


def payloads(dist, temp):
    """Re-use the existing license/document assembly. No ambient build files."""
    desktop = temp / "desktop.zip"
    agent = temp / "agent.zip"
    portable = temp / "combined.zip"
    release.build_portable(VERSION, dist, portable)
    release.verify_portable(portable)
    with zipfile.ZipFile(portable) as src, zipfile.ZipFile(desktop, "w") as ui, \
            zipfile.ZipFile(agent, "w") as cli:
        for key in sorted(src.namelist()):
            name = key.removeprefix("TraceFS/")
            if name != Path(name).name or name == key:
                raise ValueError("unexpected package layout")
            data = src.read(key)
            _write(ui, name, data)
            if name in release.EXECUTABLES and name != "TraceFS-Agent.exe":
                continue
            if name in ("PDF与图片文字.md", "实验材料与环境.md"):
                continue
            if name == "README.md":
                data = (release.ROOT / "winbuild/package_docs/Agent-README.md").read_text(
                    encoding="utf8").replace("{version}", VERSION).encode("utf8")
            if name == "使用说明.md":
                data = "这是纯 Agent 内核。命令行和 MCP 用法见 [Agent 接入](Agent接入.md)。\n".encode()
            _write(cli, name, data)
        editions = (release.ROOT / "docs/editions.md").read_bytes()
        _write(ui, "版本选择.md", editions)
        _write(cli, "版本选择.md", editions)
    return desktop, agent


def verify_installer(path, name, hashes):
    proc = subprocess.run([str(path), "--check"], capture_output=True, check=True, timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    report = json.loads(proc.stdout)
    expected = set(EDITIONS if name == "Auto" else [name])
    if (report["edition"] != name or report["version"] != VERSION or not report["ok"]
            or report["fixed"] != (name != "Auto") or set(report["editions"]) != expected):
        raise ValueError(f"{name}: invalid installer manifest")
    wanted = {"agent", "desktop"} if name == "Auto" else {"agent" if name in AGENT else "desktop"}
    if wanted != set(report["payloads"]):
        raise ValueError(f"{name}: incorrect installer payload")
    for kind, content in report["payloads"].items():
        if content["sha256"] != hashes[kind]:
            raise ValueError(f"{name}: wrong embedded archive")
    choices = report["selections"]
    if {item["edition"] for item in choices} != expected:
        raise ValueError(f"{name}: invalid list of editions")
    for item in choices:
        kind = "desktop" if item["edition"] in DESKTOP else "agent"
        mismatch = item["edition"] != report["recommended_" + kind]
        if item["payload"] != kind or item["confirmation"] != mismatch:
            raise ValueError(f"{name}: invalid confirmation for {item['edition']}")
    return report


def assemble(dist, out, *, work=None):
    dist, out = Path(dist).resolve(), Path(out).resolve()
    hashes = release.check_executables(dist, VERSION)
    _, record, state = release.self_test_state(VERSION, hashes)
    if state != "match" or not (record.get("desktop") or {}).get("ok"):
        raise ValueError("Run the packaged desktop tests and record matching EXE hashes first")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="edition-", dir=work) as tmp:
        stage = Path(tmp)
        desktop, agent = payloads(dist, stage)
        digests = {"desktop": release.sha256_file(desktop), "agent": release.sha256_file(agent)}
        checks = verify_installations(VERSION, desktop, agent, test_root=stage)
        if set(checks) != set(EDITIONS) or not all(x["ok"] for x in checks.values()):
            raise ValueError("install verification did not cover all editions")
        results = {}
        for name in NAMES:
            target = build_installer(out/filename(name), VERSION, name, desktop, agent)
            report = verify_installer(target, name, digests)
            results[target.name] = release.sha256_file(target)
            print(name, target.stat().st_size, report["recommended_desktop"],
                  report["recommended_agent"], results[target.name], flush=True)
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=release.ROOT/"work/studio")
    parser.add_argument("--out", type=Path, default=release.ROOT/"work/editions")
    parser.add_argument("--source", type=Path, help="Already-verified matching source zip to include in SHA256.txt")
    args = parser.parse_args()
    digests = assemble(args.dist, args.out)
    if args.source:
        if args.source.resolve() != (args.out/f"TraceFS-{VERSION}-source.zip").resolve():
            parser.error("--source must be the matching source ZIP in --out")
        digests[args.source.name] = release.sha256_file(args.source)
    (args.out/"SHA256.txt").write_text("".join(f"{h}  {n}\n" for n, h in digests.items()),
                                      encoding="ascii", newline="\n")


if __name__ == "__main__":
    main()
