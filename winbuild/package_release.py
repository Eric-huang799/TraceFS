"""Assemble the portable ZIP, source ZIP and SHA256.txt for a release.

Run from a clean checkout after both executables have been built into the
same directory (normally ``work/studio``).  The script refuses to build a
release when one executable is missing, and verifies the finished archives
before printing their hashes.
"""
import argparse
import hashlib
import json
import re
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
# The semantic benchmark keeps its generated image gallery and object store
# next to result.json. Keep the measurements and the report's own charts.
SEMANTIC_FIXTURE = re.compile(
    r"performance/(?:[^/]+/)*semantic-(?:charts|trends)/(?:charts|archive)/",
    re.IGNORECASE,
)
EXECUTABLES = ("TraceFS.exe", "TraceFS-Agent.exe", "TraceFS-Snapshot.exe",
               "TraceFS-Snapshot-Worker.exe")
VERSION_PATTERN = r"\d+\.\d+\.\d+(?:[-.]?(?:alpha|beta|rc|pre|preview|dev)[0-9A-Za-z]*)?"


def sha256_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def exe_version(path):
    """Read the embedded Windows ProductVersion without launching the GUI."""
    if sys.platform != "win32":
        raise SystemExit("TraceFS release packaging runs on Windows")
    quoted = str(Path(path)).replace("'", "''")
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               f"(Get-Item -LiteralPath '{quoted}').VersionInfo.ProductVersion"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    return done.stdout.strip()


def git_info():
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
    status = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return commit, status


def check_executables(dist, version):
    dist = Path(dist)
    for name in EXECUTABLES:
        path = dist / name
        if not path.is_file():
            raise SystemExit(f"missing executable: {path}")
        actual = exe_version(path)
        if actual != version:
            raise SystemExit(f"{name} ProductVersion is {actual!r}, expected {version!r}")
    agent = dist / "TraceFS-Agent.exe"
    done = subprocess.run([str(agent), "--version"], capture_output=True, text=True,
                          timeout=30)
    if done.returncode != 0 or done.stdout.strip() != version:
        raise SystemExit(f"TraceFS-Agent.exe --version failed: "
                         f"{done.stdout.strip()!r} {done.stderr.strip()[:160]!r}")
    return {name: sha256_file(dist / name) for name in EXECUTABLES}


def self_test_state(version, hashes):
    record = ROOT / "performance" / f"self-test-{version}.json"
    if not record.is_file():
        return record, None, "missing"
    try:
        data = json.loads(record.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return record, None, "invalid"
    expected = data.get("sha256") or {}
    match = all(str(expected.get(name, "")).lower() == hashes[name].lower()
                for name in EXECUTABLES)
    return record, data, "match" if match else "mismatch"


def include_source(name):
    """Filter a repository-relative Git path for the source archive."""
    return (name not in EXCLUDED_FILES and not name.startswith(EXCLUDED_PREFIXES)
            and not SEMANTIC_FIXTURE.match(name))


def tracked_files():
    done = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"],
                          capture_output=True, check=True)
    names = done.stdout.decode("utf8").split("\0")
    files = []
    for name in names:
        name = name.strip("/")
        if not name:
            continue
        if not include_source(name):
            continue
        if (ROOT / name).is_file():
            files.append(name)
    return sorted(files)


def build_source(version, target, build_info=None):
    files = tracked_files()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in files:
            archive.write(ROOT / name, f"TraceFS-{version}/{name}")
        if build_info is not None:
            archive.writestr(f"TraceFS-{version}/BUILD-INFO.txt", build_info)
    return len(files)


def build_portable(version, dist, target, build_info=None):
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
        record = ROOT / "performance" / f"self-test-{version}.json"
        if record.is_file():
            (package / "self-test.json").write_bytes(record.read_bytes())
            agent = agent.replace("(verification.md)", "(self-test.json)")
        else:
            agent = agent.replace("[验证记录](verification.md)", "配套源码包中的 `docs/verification.md`")
        agent = agent.replace("(context-snapshot.md)", "(右键快照.md)")
        (package / "Agent接入.md").write_text(agent, encoding="utf8")
        if build_info is not None:
            (package / "BUILD-INFO.txt").write_text(build_info, encoding="utf8")
        for source, name in (
            (docs / "agent.example.json", "agent.example.json"),
            (docs / "reliability.md", "一致性、断电与垃圾回收.md"),
            (docs / "context-snapshot.md", "右键快照.md"),
            (docs / "pdf-ocr.md", "PDF与图片文字.md"),
            (docs / "reproduce.md", "实验材料与环境.md"),
            (ROOT / "LICENSE", "LICENSE"),
            (ROOT / "winbuild" / "EUPL-1.2.txt", "EUPL-1.2.txt"),
            (ROOT / "disk-rs" / "MIT.txt", "MIT-everything-rs.txt"),
            (ROOT / "winbuild" / "THIRD_PARTY.txt", "THIRD_PARTY.txt"),
        ):
            (package / name).write_bytes(source.read_bytes())
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    archive.write(path, "TraceFS/" + path.relative_to(package).as_posix())


def update_skill_pin(version, source):
    """Update the Skill's pinned source/core hashes after building the source ZIP."""
    with zipfile.ZipFile(source) as archive:
        files = {name.split("/", 1)[1]: archive.read(name)
                 for name in archive.namelist()
                 if name.startswith(f"TraceFS-{version}/tracefs/")
                 and name.endswith((".py", ".json"))}
    check = hashlib.sha256()
    for name, data in sorted(files.items()):
        check.update(name.encode() + b"\0" +
                     hashlib.sha256(data.replace(b"\r\n", b"\n")).digest())
    connection = ROOT / "skills" / "tracefs" / "scripts" / "connection.py"
    text = connection.read_text(encoding="utf8")
    text = re.sub(r'CORE_SHA = "[0-9a-f]{64}"', f'CORE_SHA = "{check.hexdigest()}"', text)
    text = re.sub(r'ZIP_SHA = "[0-9a-f]{64}"', f'ZIP_SHA = "{sha256_file(source)}"', text)
    text = re.sub(rf"TraceFS-{VERSION_PATTERN}", f"TraceFS-{version}", text)
    text = re.sub(rf"TraceFS {VERSION_PATTERN} 核心", f"TraceFS {version} 核心", text)
    connection.write_text(text, encoding="utf8")
    setup = ROOT / "skills" / "tracefs" / "references" / "setup.md"
    if setup.is_file():
        setup_text = setup.read_text(encoding="utf8")
        setup_text = re.sub(rf"v{VERSION_PATTERN}", f"v{version}", setup_text)
        setup_text = re.sub(rf"TraceFS-{VERSION_PATTERN}-source\.zip",
                            f"TraceFS-{version}-source.zip", setup_text)
        setup.write_text(setup_text, encoding="utf8")
    return check.hexdigest(), sha256_file(source)


def verify_portable(target):
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        for name in EXECUTABLES:
            if f"TraceFS/{name}" not in names:
                raise SystemExit(f"portable archive missing {name}")
        for name in ("使用说明.md", "本地推理说明.md", "Agent接入.md", "README.md",
                     "一致性、断电与垃圾回收.md", "右键快照.md", "PDF与图片文字.md", "实验材料与环境.md"):
            if f"TraceFS/{name}" not in names:
                raise SystemExit(f"portable archive missing {name}")


def main():
    parser = argparse.ArgumentParser(description="Build TraceFS release assets")
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--dist", default=str(ROOT / "work" / "studio"))
    parser.add_argument("--out", default=str(ROOT / "work" / "release"))
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--update-skill-pin", action="store_true",
                        help="update the Skill CORE_SHA/ZIP_SHA and source link after building")
    args = parser.parse_args()
    if args.version != VERSION:
        raise SystemExit(f"--version {args.version} does not match tracefs/version.py ({VERSION})")
    hashes = check_executables(args.dist, VERSION)
    commit, dirty = git_info()
    if dirty and not args.allow_dirty:
        raise SystemExit("working tree is not clean; commit first or pass --allow-dirty")
    record, _, self_test = self_test_state(VERSION, hashes)
    if self_test in ("missing", "invalid", "mismatch") and not args.allow_dirty:
        raise SystemExit(f"{record.name} self-test {self_test}; update or pass --allow-dirty")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    source = out / f"TraceFS-{VERSION}-source.zip"
    portable = out / f"TraceFS-{VERSION}-win-x64.zip"
    build_info = None
    if args.allow_dirty:
        build_info = (
            f"version={VERSION}\ncommit={commit}\ndirty=yes\n"
            f"self_test={self_test} ({record.name})\n"
            f"TraceFS.exe={hashes['TraceFS.exe']}\n"
            f"TraceFS-Agent.exe={hashes['TraceFS-Agent.exe']}\n"
            f"TraceFS-Snapshot.exe={hashes['TraceFS-Snapshot.exe']}\n"
            f"TraceFS-Snapshot-Worker.exe={hashes['TraceFS-Snapshot-Worker.exe']}\n"
            f"--- git status --porcelain ---\n{dirty}\n"
        )
    count = build_source(VERSION, source, build_info)
    build_portable(VERSION, args.dist, portable, build_info)
    verify_portable(portable)
    if args.update_skill_pin:
        core, zip_hash = update_skill_pin(VERSION, source)
        print(f"updated Skill pin: CORE_SHA={core} ZIP_SHA={zip_hash}")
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
