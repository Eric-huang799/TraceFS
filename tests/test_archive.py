"""Each command is a fresh process. All source files belong to the test."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "库"
        self.src = self.base / "demo"
        self.src.mkdir()
        self.v1 = {"plot.py": b"print(1)\n", "scores.csv": b"42\n", "loss.png": b"old"}
        for name, data in self.v1.items():
            (self.src / name).write_bytes(data)

    def cli(self, *args, code=0):
        p = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", "-m", "tracefs",
             "--repo", self.repo, "--json", *args],
            cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(p.returncode, code, (p.args, p.stdout, p.stderr))
        self.assertTrue(p.stdout, "No JSON result")
        return json.loads(p.stdout)

    def snap(self, label="V1", *args):
        return self.cli("snapshot", self.src, "--label", label, *args)

    def objects(self):
        return [p for p in (self.repo / "objects").rglob("*") if p.is_file()]


class ArchiveCase(Workspace):
    def test_deduplicate_bytes_without_collapsing_versions(self):
        one = self.snap()
        self.assertEqual((one["files"], one["objects"]), (3, 3))
        (self.src / "plot.py").write_bytes(b"print(2)\n")
        (self.src / "loss.png").write_bytes(b"new")
        two = self.snap("V2")
        self.assertEqual((two["versions"], two["objects"]), (6, 5))
        self.assertEqual(len(self.objects()), 5)
        self.assertEqual({p.read_bytes() for p in self.objects()},
                         {*self.v1.values(), b"new", b"print(2)\n"})
        self.assertEqual([s["label"] for s in self.cli("list")["snapshots"]], ["V1", "V2"])

    def test_renamed_copy_then_restore_after_overwrite_and_restart(self):
        self.snap()
        copy = self.base / "inbox" / "report.png"
        copy.parent.mkdir()
        loss = self.src / "loss.png"
        shutil.copyfile(loss, copy)
        loss.write_bytes(b"new")
        (self.src / "plot.py").write_bytes(b"print(2)\n")
        self.snap("V2")
        old = self.cli("trace", copy)
        copy.unlink()
        self.assertEqual(self.cli("trace", digest(b"old").upper()), old)
        self.assertEqual([(m["label"], m["path"], m["state"]) for m in old["matches"]],
                         [("V1", "loss.png", "history")])
        now = self.cli("trace", loss)["matches"]
        self.assertEqual([(m["label"], m["state"]) for m in now], [("V2", "current")])
        out = self.base / "restored"
        report = self.cli("restore", "V1", "--to", out)
        self.assertEqual(report["verified"], 3)
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, self.v1)
        self.assertEqual(loss.read_bytes(), b"new")
        self.assertEqual((self.src / "plot.py").read_bytes(), b"print(2)\n")

    def test_missing_and_corrupt_together_block_restore(self):
        self.snap()
        blobs = {p.read_bytes(): p for p in self.objects()}
        blobs[b"old"].unlink()
        blobs[b"42\n"].write_bytes(b"99\n")
        target = self.base / "result"
        report = self.cli("restore", "V1", "--to", target, code=1)
        self.assertEqual({i["path"]: i["problem"] for i in report["issues"]},
                         {"loss.png": "missing", "scores.csv": "corrupt"})
        self.assertFalse(target.exists())
        self.assertEqual(self.cli("trace", digest(b"old"))["archive"], "missing")

    def test_summary_only_cannot_supply_bytes_until_later_archive(self):
        self.snap("hashes", "--index-only")
        self.assertFalse(self.objects())
        sha = digest(b"old")
        self.assertEqual(self.cli("trace", sha)["archive"], "index_only")
        out = self.base / "out"
        report = self.cli("restore", "hashes", "--to", out, code=1)
        self.assertEqual([i["problem"] for i in report["issues"]], ["index_only"] * 3)
        self.assertFalse(out.exists())
        self.snap("bytes")
        shutil.rmtree(self.src)
        self.assertEqual(self.cli("trace", sha)["archive"], "verified")
        self.cli("restore", "hashes", "--to", out)
        self.assertEqual((out / "loss.png").read_bytes(), b"old")

    def test_duplicate_label_does_not_change_published_manifest(self):
        self.snap()
        (self.src / "loss.png").write_bytes(b"new")
        self.cli("snapshot", self.src, "--label", "V1", code=1)
        self.assertEqual(self.cli("trace", digest(b"new"))["matches"], [])
        self.assertEqual(self.cli("trace", digest(b"old"))["matches"][0]["state"], "changed")
        self.src.rename(self.base / "away")
        self.assertEqual(self.cli("trace", digest(b"old"))["matches"][0]["state"], "unavailable")

    def test_nested_files_preview_and_no_overwrite(self):
        nested = self.src / "数据"
        nested.mkdir()
        (nested / "empty.csv").touch()
        self.snap()
        target = self.base / "result"
        plan = self.cli("restore", "V1", "--to", target, "--dry-run")
        self.assertIn("数据/empty.csv", plan["paths"])
        self.assertFalse(target.exists())
        self.cli("restore", "V1", "--to", target)
        self.assertEqual((target / "数据" / "empty.csv").read_bytes(), b"")
        (target / "loss.png").write_bytes(b"keep me")
        self.cli("restore", "V1", "--to", target, code=1)
        self.assertEqual((target / "loss.png").read_bytes(), b"keep me")

    def test_archive_inside_source_is_excluded_from_snapshot(self):
        self.repo = self.src / ".tracefs"
        (self.src / ".tracefs").mkdir()
        (self.src / ".tracefs" / "marker.txt").write_bytes(b"do not archive")
        result = self.cli("snapshot", self.src, "--label", "V1")
        self.assertEqual(result["files"], 3)
        self.assertTrue((self.repo / "catalog.sqlite3").is_file())
        db = sqlite3.connect(self.repo / "catalog.sqlite3")
        try:
            rows = db.execute(
                "SELECT count(*) FROM versions WHERE path LIKE '.tracefs/%'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(rows, 0)

    def test_restored_copy_cannot_be_written_back_into_source(self):
        self.snap()
        out = self.src / "old"
        self.cli("restore", "V1", "--to", out, code=1)
        self.assertFalse(out.exists())

    def test_unsafe_catalog_path_is_not_checked_as_a_live_file(self):
        self.snap()
        (self.base / "elsewhere").write_bytes(b"old")
        db = sqlite3.connect(self.repo / "catalog.sqlite3")
        try:
            with db:
                db.execute("UPDATE versions SET path='../elsewhere' WHERE path='loss.png'")
        finally:
            db.close()
        hits = self.cli("trace", digest(b"old"))
        self.assertEqual(hits["matches"][0]["state"], "unavailable")

    def test_size_limit_is_per_file(self):
        (self.src / "large").write_bytes(b"x" * (1024**2 + 1))
        info = self.snap("small", "--max-mib", "1")
        self.assertEqual((info["objects"], info["index_only"]), (3, 1))
        self.assertEqual(self.cli("trace", self.src / "large")["archive"], "index_only")

    def test_name_lists_candidates_without_attributing_a_run(self):
        self.snap()
        (self.src / "loss.png").write_bytes(b"new")
        self.snap("V2")
        by_name = self.cli("trace", "--name", "loss.png")
        self.assertEqual({r["sha256"] for r in by_name["candidates"]},
                         {digest(b"new"), digest(b"old")})
        self.assertNotIn("runs", by_name)

    def test_bad_manifest_cannot_write_outside_or_merge_case(self):
        self.snap()
        out = self.base / "out"
        for unsafe in ("../escaped", "sub\\..\\escaped", "C:/bad", "CON.txt", "LOSS.png",
                       "loss.png/sub", "scores.csv:stream", "dir./a", "Any/a"):
            with self.subTest(unsafe=unsafe):
                db = sqlite3.connect(self.repo / "catalog.sqlite3")
                try:
                    with db:
                        db.execute("UPDATE versions SET path=? WHERE sha256=?",
                                   (unsafe, digest(b"print(1)\n")))
                        if unsafe == "Any/a":
                            db.execute("INSERT INTO versions VALUES(1,'any/b',?,'b','')",
                                       (digest(b"old"),))
                finally:
                    db.close()
                self.cli("restore", "V1", "--to", out, code=1)
                self.assertFalse(out.exists())
                self.assertFalse((self.base / "escaped").exists())

    def test_bad_object_aborts_new_snapshot_preserving_last_scan(self):
        self.snap()
        broken = next(p for p in self.objects() if p.read_bytes() == b"42\n")
        broken.write_bytes(b"bad")
        (self.src / "aaa").write_bytes(b"first")
        self.cli("snapshot", self.src, "--label", "V2", code=1)
        self.assertEqual([s["label"] for s in self.cli("list")["snapshots"]], ["V1"])
        self.assertFalse(self.cli("trace", digest(b"first"))["matches"])
