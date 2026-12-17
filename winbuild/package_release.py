"""Assemble the portable ZIP, source ZIP and SHA256.txt for a release.

Run from a clean checkout after both executables have been built into the
same directory (normally ``work/studio``).  The script refuses to build a
release when one executable is missing, and verifies the finished archives
before printing their hashes.
"""
import argparse
import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tracefs.version import VERSION  # noqa: E402

EXCLUDED_PREFIXES = ("skills/",)
EXCLUDED_FILES = {
    "tests/test_skill_files.py",
    "tests/skill_live.py",
    "benchmarks/skill_files.py",
}
EXECUTABLES = ("TraceFS.exe", "TraceFS-Agent.exe")


def sha256_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tracked_files():
    done = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"],
                          capture_output=True, check=True)
    names = done.stdout.decode("utf8").split("\0")
    files = []
    for name in names:
        name = name.strip("/")
        if not name:
            continue
        if name in EXCLUDED_FILES or any(name.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
            continue
        if (ROOT / name).is_file():
            files.append(name)
    return sorted(files)


def build_source(version, target):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in tracked_files():
            archive.write(ROOT / name, f"TraceFS-{version}/{name}")
    return len(tracked_files())


def build_portable(version, dist, target):
    templates = ROOT / "winbuild" / "package_docs"
    docs = ROOT / "docs"
    with tempfile.TemporaryDirectory(prefix="tracefs-release-") as temporary:
        package = Path(temporary) / "TraceFS"
        package.mkdir()
        for name in EXECUTABLES:
            source = Path(dist) / name
            if not source.is_file():
                raise SystemExit(f"missing executable: {source}")
            (package / name).write_bytes(source.read_bytes())
        for name in ("README.md", "使用说明.md"):
            text = (templates / name).read_text(encoding="utf8")
            (package / name).write_text(text.replace("{version}", version), encoding="utf8")
        local_ai = (docs / "local-ai.md").read_text(encoding="utf8")
        local_ai = local_ai.replace("(agent.md)", "(Agent接入.md)")
        (package / "本地推理说明.md").write_text(local_ai, encoding="utf8")
        agent = (docs / "agent.md").read_text(encoding="utf8")
        agent = agent.replace("(local-ai.md)", "(本地推理说明.md)")
        agent = agent.replace("(../disk-rs/README.md)", "(使用说明.md)")
        agent = agent.replace("(verification.md)",
                              f"(https://github.com/Eric-huang799/TraceFS/blob/v{version}/docs/verification.md)")
        (package / "Agent接入.md").write_text(agent, encoding="utf8")
        for source, name in (
            (docs / "agent.example.json", "agent.example.json"),
            (docs / "reliability.md", "一致性、断电与垃圾回收.md"),
            (ROOT / "winbuild" / "EUPL-1.2.txt", "EUPL-1.2.txt"),
            (ROOT / "disk-rs" / "MIT.txt", "MIT-everything-rs.txt"),
            (ROOT / "winbuild" / "THIRD_PARTY.txt", "THIRD_PARTY.txt"),
        ):
            (package / name).write_bytes(source.read_bytes())
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    archive.write(path, "TraceFS/" + path.relative_to(package).as_posix())


def verify_portable(target):
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        for name in EXECUTABLES:
            if f"TraceFS/{name}" not in names:
                raise SystemExit(f"portable archive missing {name}")
        for name in ("使用说明.md", "本地推理说明.md", "Agent接入.md", "README.md",
                     "一致性、断电与垃圾回收.md"):
            if f"TraceFS/{name}" not in names:
                raise SystemExit(f"portable archive missing {name}")


def main():
    parser = argparse.ArgumentParser(description="Build TraceFS release assets")
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--dist", default=str(ROOT / "work" / "studio"))
    parser.add_argument("--out", default=str(ROOT / "work" / "release"))
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args()
    if args.version != VERSION:
        raise SystemExit(f"--version {args.version} does not match tracefs/version.py ({VERSION})")
    for name in EXECUTABLES:
        path = Path(args.dist) / name
        if not path.is_file():
            raise SystemExit(f"missing executable: {path}")
    if not args.allow_dirty:
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                               capture_output=True, text=True, check=True).stdout.strip()
        if dirty:
            raise SystemExit("working tree is not clean; commit first or pass --allow-dirty")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    source = out / f"TraceFS-{VERSION}-source.zip"
    portable = out / f"TraceFS-{VERSION}-win-x64.zip"
    count = build_source(VERSION, source)
    build_portable(VERSION, args.dist, portable)
    verify_portable(portable)
    exe_hashes = {name: sha256_file(Path(args.dist) / name) for name in EXECUTABLES}
    hashes = {
        portable.name: sha256_file(portable),
        source.name: sha256_file(source),
    }
    hashes.update(exe_hashes)
    lines = "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
    (out / "SHA256.txt").write_text(lines, encoding="ascii")
    print(f"source files: {count}")
    print(lines, end="")
    print(f"assets: {out}")


if __name__ == "__main__":
    main()
