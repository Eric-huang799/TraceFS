"""Cross-process file search with an isolated Skill profile and filesystem audit."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "skills/tracefs/scripts/run.py"
AUDITED = r"""
import os, runpy, sys
script, root = sys.argv[1:3]
sys.argv = [script, *sys.argv[3:]]
def audit(event, args):
    if event == "os.scandir" and str(args[0]).startswith(root):
        print("scan", os.path.relpath(args[0], root), file=sys.stderr)
sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""


@unittest.skipUnless(sys.platform == "win32" and sys.version_info >= (3, 12), "Windows Skill")
class FileSkillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "授权 目录"
        self.root.mkdir()
        self.call("setup", "--core", REPO, "--folder", self.root)
        self.state = next((self.home / "TraceFS/skills").iterdir())

    def call(self, *args, ok=True):
        env = dict(os.environ, LOCALAPPDATA=str(self.home))
        cmd = [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c",
               AUDITED, SCRIPT, self.root, *args]
        run = subprocess.run(cmd, cwd=self.home, env=env, capture_output=True,
                             encoding="utf8", timeout=30)
        self.assertEqual(run.returncode == 0, ok, (run.stdout[:200], run.stderr[:250]))
        self.scans = [s[5:] for s in run.stderr.splitlines() if s.startswith("scan ")]
        if ok:
            self.assertNotIn(str(self.home).replace("\\", "\\\\"), run.stdout)
        return json.loads(run.stdout)

    def test_twenty_matches_fit_in_default_page(self):
        for i in range(20):
            (self.root / f"测试{i:02}.WEBP").touch()
        page = self.call("files", "测试 ext:webp")
        self.assertEqual(len(page["items"]), 20)
        self.assertIsNone(page["next_offset"])

    def test_trace_default_includes_the_only_archived_version(self):
        from tracefs.bundled import prepare
        from winbuild.check_assets import generate
        repo = prepare(self.home / "archive", generate(self.home))
        self.call("setup", "--replace", "--repo", repo)
        matches = self.call("archive", "file:plot.py snap:V2")
        self.assertEqual(matches["total"], 1)
        digest = matches["items"][0]["sha256"]
        trace = self.call("trace", digest)
        self.assertEqual((trace["total"], trace["versions"], trace["successful_runs"]), (1, 1, 0))
        self.assertEqual(trace["offset"], 0)
        self.assertIsNone(trace["next_offset"])
        self.assertEqual(trace["items"], [
            {"kind": "version", "label": "V2", "environment": "local-A", "path": "plot.py"}
        ])

    def test_snapshot_requires_explicit_skill_permission(self):
        from tracefs.bundled import prepare
        from winbuild.check_assets import generate
        repo = prepare(self.home / "archive", generate(self.home))
        (self.root / "one.txt").write_text("one", encoding="utf8")
        self.call("setup", "--replace", "--folder", str(self.root), "--repo", str(repo))
        denied = self.call("snapshot", "--label", "Denied", ok=False)
        self.assertIn("尚未授权", denied["error"])
        self.call("setup", "--replace", "--folder", str(self.root), "--repo", str(repo),
                  "--snapshot")
        created = self.call("snapshot", "--label", "SkillSnap")
        self.assertEqual(created["label"], "SkillSnap")
        self.assertEqual(created["files"], 1)

    def test_managed_skill_expiry_and_selected_revocation(self):
        from unittest.mock import patch
        from tracefs import catalog, mcp_setup
        repo = self.home / "archive"
        (self.root / "report.csv").write_text("test", encoding="utf8")
        catalog.snapshot(repo, self.root, "initial")
        profile = self.home / "TraceFS"
        with patch.object(Path, "home", return_value=self.home), \
             patch.object(mcp_setup, "agent_exe", return_value=Path(sys.executable)):
            mcp_setup.save(profile, skill_state=str(self.state), enabled=True,
                           folder=str(self.root), repo=str(repo), snapshot=True,
                           duration_minutes=60)
            self.assertEqual(self.call("snapshot", "--label", "A")["label"], "A")
            mcp_setup.revoke(profile, str(self.state), "snapshot")
            self.call("snapshot", "--label", "denied", ok=False)
            self.assertEqual(self.call("files", "report")["total"], 1)
            mcp_setup.revoke(profile, str(self.state), "managed")
            self.assertEqual(self.call("archive", "report")["total"], 2)
            cfg = mcp_setup.read_scopes(self.state)
            mcp_setup.write_scopes(self.state, cfg, expires_at="2000-01-01T00:00:00+00:00")
            self.assertIn("过期", self.call("files", "report", ok=False)["error"])
            mcp_setup.revoke(profile, str(self.state), "all")
            self.assertIn("撤销", self.call("archive", "report", ok=False)["error"])
            self.assertFalse(list(self.state.glob("files-v1.sqlite3*")))

    def test_next_page_and_different_query_do_not_rewalk(self):
        for i in range(80):
            (self.root / f"item{i:02}.csv").touch()
        a = self.call("files", "item", "--limit", "40")
        self.assertEqual(a["next_offset"], 40)
        b = self.call("files", "item", "--offset", "40", "--limit", "40")
        self.assertEqual(self.scans, [])
        self.assertEqual(len({r["path"] for r in a["items"]+b["items"]}), 80)
        self.assertIsNone(b["next_offset"])
        self.assertEqual(self.call("files", "item0 !item09 ext:csv")["total"], 9)
        self.assertEqual(self.scans, [])

    def test_nested_updates_refresh_and_dropped_authorization(self):
        folder = self.root / "实验 1"
        folder.mkdir()
        (self.root / "untouched").mkdir()
        (self.root / ".tracefs").mkdir()
        (self.root / ".tracefs/private.csv").touch()
        old = folder / "旧.csv"
        old.touch()
        self.assertEqual(self.call("files", "ext:csv")["total"], 1)
        new = old.rename(folder / "新.csv")
        self.assertEqual(self.call("files", 'path:"实验 1" 新')["total"], 1)
        self.assertEqual(self.scans, ["实验 1"])
        new.write_bytes(b"hello")
        self.assertEqual(self.call("files", "新")["items"][0]["size"], 5)
        new.unlink()
        self.assertEqual(self.call("files", "ext:csv")["total"], 0)
        (folder / "new.csv").touch()
        self.assertEqual(self.call("files", "ext:csv", "--refresh")["total"], 1)
        self.assertIn("untouched", self.scans)
        other = self.home / "other"
        other.mkdir()
        self.call("setup", "--replace", "--folder", other)
        self.assertEqual(self.call("files", "ext:csv")["total"], 0)
        self.assertTrue(list(self.state.glob("*.sqlite3")))
        self.call("disconnect")
        self.assertFalse(list(self.state.glob("*.sqlite3*")))
        self.call("files", "ext:csv", ok=False)

    def test_damage_recovery_and_syntax(self):
        (self.root / "A_5%.txt").touch()
        (self.root / "x.WEBP").touch()
        (self.root / "x.jpg").touch()
        q = "file:A_?%.txt | ext:webp !ext:jpg"
        self.assertEqual(self.call("files", q)["total"], 2)
        self.assertEqual(len(list(self.state.glob("*.sqlite3"))), 1)
        next(self.state.glob("*.sqlite3")).write_bytes(b"broken cache")
        self.assertEqual(self.call("files", q)["total"], 2)
        self.call("files", "snap:A", ok=False)
        self.call("files", "x", "--limit", "51", ok=False)

    def test_cached_page_rechecks_files_and_escaped_paths(self):
        import sqlite3
        (self.root / "untouched").mkdir()
        for i in range(55):
            (self.root / f"{i:02}.txt").touch()
        self.call("files", "ext:txt")
        (self.root / "50.txt").unlink()
        result = self.call("files", "ext:txt", "--offset", "50")
        self.assertNotIn("untouched", self.scans)
        self.assertEqual(result["total"], 54)
        self.assertEqual([r["path"] for r in result["items"]], [f"{i}.txt" for i in range(51,55)])
        (self.home / "outside.txt").touch()
        db = sqlite3.connect(next(self.state.glob("*.sqlite3")))
        with db:
            db.execute("UPDATE entries SET name='../outside.txt' WHERE name='51.txt'")
        db.close()
        checked = self.call("files", "ext:txt", "--offset", "50")
        self.assertEqual(result, checked)
        # An explicit fresh query sees changes even when a matching page was cached.
        (self.root / "51.txt").rename(self.root / "renamed.webp")
        self.assertEqual(self.call("files", "ext:txt")["total"], 53)

    def test_index_never_indexes_its_own_grants(self):
        self.call("setup", "--replace", "--folder", self.home)
        self.assertEqual(self.call("files", "scopes.json | files-v1.sqlite3")["total"], 0)

    @unittest.skipUnless((REPO / "runtime/tracefs-disk.exe").is_file(), "build disk-rs first")
    def test_read_actual_desktop_snapshot(self):
        from tracefs.disk import DiskIndex
        sub = self.root / "Rust 实测"
        sub.mkdir()
        (sub / "export.webp").write_bytes(b"abc")
        os.utime(sub, (1700000000, 1700000000))
        rust = DiskIndex(self.home / "TraceFS", [self.root])
        try:
            deadline = time.monotonic() + 8
            while not rust.status()["ready"] and time.monotonic() < deadline:
                time.sleep(.03)
            self.assertEqual(rust.query("ext:webp")["total"], 1)
        finally:
            rust.close()
        before = rust.cache.read_bytes()
        result = self.call("files", "ext:webp")
        self.assertEqual(result["items"][0]["path"], "Rust 实测/export.webp")
        self.assertEqual(result["items"][0]["size"], 3)
        self.assertEqual(self.scans, ["."])
        self.assertEqual(rust.cache.read_bytes(), before)

    def test_desktop_volume_snapshot_only_seeds_unchanged_authorized_directories(self):
        from tracefs.disk import DiskIndex
        sub = self.root / "indexed"
        sub.mkdir()
        (sub / "keep.txt").touch()
        other = self.root / "changed"
        other.mkdir()
        (other / "live.txt").touch()
        stamp = 1700000000
        os.utime(sub, (stamp, stamp))
        index = DiskIndex(self.home / "TraceFS")
        index.cache.parent.mkdir()
        blob = bytearray(b"TFDI02")
        for root in index.roots:
            records = []
            if self.root.is_relative_to(root):
                for component in self.root.relative_to(root).parts:
                    records.append((len(records), 16, component, 0))
                scope = len(records)
                records += [(scope, 16, "indexed", stamp), (scope, 16, "changed", 0),
                            (scope+1, 0, "keep.txt", 0), (scope+2, 0, "gone.txt", 0),
                            (0, 0, "outside.txt", 0)]
            blob.extend(struct.pack("<I", len(records)+1))
            for parent, attr, name, modified in records:
                data = name.encode()
                blob.extend(struct.pack("<IIQqqI", parent, attr, 0, modified, 0, len(data)))
                blob.extend(data)
        index.cache.write_bytes(blob)
        result = self.call("files", "ext:txt")
        self.assertEqual({i["path"] for i in result["items"]}, {"indexed/keep.txt", "changed/live.txt"})
        self.assertNotIn("indexed", self.scans)
        self.assertIn("changed", self.scans)
        self.assertEqual(index.cache.read_bytes(), blob)
        self.call("disconnect")
        index.cache.write_bytes(blob[:-8])
        self.call("setup", "--folder", self.root)
        self.assertEqual(self.call("files", "ext:txt")["total"], 2)
        self.assertIn("indexed", self.scans)
