"""End-to-end Skill test. Use a temporary profile, a clean Skill copy and no standalone Agent."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from tracefs import bundled
from winbuild.check_assets import generate
from tracefs.version import VERSION

ROOT = Path(__file__).resolve().parents[1]


def check(args, temp):
    args.core = args.core.resolve(strict=True)
    gallery = generate(temp)
    repo = bundled.prepare(temp / "archive", gallery)
    profile = temp / "profile"
    profile.mkdir()
    skill = temp / "独立 Skill" / "tracefs"
    shutil.copytree(args.skill, skill)
    assert not list(skill.rglob("*.exe"))
    env = dict(os.environ, LOCALAPPDATA=str(profile), USERPROFILE=str(temp), HOME=str(temp),
               TRACEFS_VISUAL_PYTHON=sys.executable)
    runner = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(skill / "scripts/run.py")]

    def run(*cmd, ok=True):
        r = subprocess.run([*runner, *cmd], cwd=temp, env=env, encoding="utf8",
                           capture_output=True, timeout=230)
        assert (r.returncode == 0) == ok, (cmd, r.returncode, r.stderr[:250])
        data = json.loads(r.stdout)
        assert ("error" not in data) == ok, data
        if ok:
            assert str(temp) not in r.stdout and "data:image/" not in r.stdout
        return data

    run("files", "ext:png", ok=False)
    bad = temp / "modified.zip"
    bad.write_bytes(b"wrong download")
    run("setup", "--core", bad, "--folder", gallery, ok=False)
    run("setup", "--core", args.core, ok=False)
    first = run("setup", "--core", args.core, "--folder", gallery)
    assert first["tools"] == ["files"]
    assert run("setup", "--folder", gallery) == first
    run("archive", "loss", ok=False)
    run("images", "blue", ok=False)
    run("setup", "--folder", temp, ok=False)
    before = run("files", "loss ext:png", "--limit", "1")
    after = run("files", "loss ext:png", "--offset", str(before["next_offset"]))
    assert before["total"] == 2 and before["items"][0]["path"] != after["items"][0]["path"]
    assert run("files", "ext:webp")["items"][0]["path"] == "formats/curve.WEBP"
    assert run("files", "ext:gif")["total"] == 0
    assert run("files", 'path:formats !ext:webp')["total"] == 1
    (temp / "outside.webp").touch()
    assert run("files", "outside")["total"] == 0
    run("files", "snap:A", ok=False)
    many = gallery / "batch"
    many.mkdir()
    for i in range(520):
        (many / f"{i:03d}.csv").touch()
    tail = run("files", "path:batch ext:csv", "--offset", "518")
    assert tail["total"] == 520 and tail["items"][0]["path"] == "batch/518.csv"
    assert tail["next_offset"] is None
    checkpoints = ["setup", "--replace", "--repo", repo, "--folder", gallery]
    if args.visual:
        from tracefs.visual import VisualSession
        index = VisualSession(profile / "TraceFS")
        try:
            index.dispatch("select", path=str(gallery))
            end = time.monotonic() + 180
            while True:
                state = index.status()
                if state["available"]:
                    break
                if state["verify_error"] and not state["verifying"]:
                    raise AssertionError(state["verify_error"])
                if time.monotonic() >= end:
                    raise AssertionError("visual verification timeout")
                time.sleep(.1)
            index.dispatch("build")
            end = time.monotonic() + 240
            while (state := index.status())["busy"] and time.monotonic() < end:
                time.sleep(.1)
            assert not state["error"] and state["info"]["total"] == 4, state["error"]
        finally:
            index.close()
        checkpoints.extend(["--gallery", gallery])
    run(*checkpoints)
    assert run("status")["version"] == VERSION
    catalog = repo / "catalog.sqlite3"
    sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    snapshot = sha(catalog)
    match = run("archive", "loss ext:png")
    assert match["total"] == 3
    original = next(item for item in match["items"] if item["label"] == "V1")
    trace = run("trace", original["sha256"])
    assert (trace["successful_runs"], trace["versions"]) == (2, 2)
    assert (trace["total"], trace["offset"], trace["next_offset"]) == (4, 0, None)
    assert [r["kind"] for r in trace["items"]] == ["version", "version", "run", "run"]
    assert [r["label"] for r in trace["items"][:2]] == ["V1", "W1"]
    assert [r["run"] for r in trace["items"][2:]] == ["L07", "W02"]
    first = run("trace", original["sha256"], "--limit", "3")
    assert first["offset"] == 0 and first["next_offset"] == 3
    tail = run("trace", original["sha256"], "--offset", "3", "--limit", "2")
    assert tail["offset"] == 3 and tail["next_offset"] is None
    assert first["items"] + tail["items"] == trace["items"]
    end = run("trace", original["sha256"], "--offset", "4", "--limit", "1")
    assert end["total"] == 4 and not end["items"] and end["next_offset"] is None
    run("trace", "bad", ok=False)
    if args.visual:
        run("images", "--reference", "../outside.png", ok=False)
        hit = run("images", "蓝色曲线 ext:webp")
        assert hit["total"] == 1 and hit["items"][0]["path"] == "formats/curve.WEBP"
        ref = run("images", "--reference", "V1/loss.png")
        assert ref["items"][0]["sha256"] == original["sha256"]
        assert run("trace", ref["items"][0]["sha256"]) == trace
    assert sha(catalog) == snapshot
    run("setup", "--repo", repo, "--replace")
    run("files", "ext:webp", ok=False)
    assert run("status")["tools"] == ["archive", "trace"]
    package = next(profile.glob("TraceFS/skills/*/core-*/tracefs"))
    assert not list(package.parent.rglob("*.exe"))
    (package / "search.py").write_text("# modified", encoding="utf8")
    run("archive", "ext:png", ok=False)
    run("disconnect")
    run("files", "loss", ok=False)
    assert catalog.exists() and (gallery / "V1/loss.png").exists()
    print(json.dumps(dict(passed=True, visual=args.visual, core=args.core.name,
                          single_skill=True, archive_unchanged=True, disconnected=True)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", type=Path, default=ROOT)
    parser.add_argument("--skill", type=Path, default=ROOT / "skills/tracefs")
    parser.add_argument("--visual", action="store_true")
    with tempfile.TemporaryDirectory() as sandbox:
        check(parser.parse_args(), Path(sandbox))
