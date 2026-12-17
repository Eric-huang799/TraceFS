"""Snapshot management and whole-drive scanning, using temporary libraries."""
import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tracefs import catalog, collect, record, store
from tracefs.maintenance import maintenance
from tracefs.search import search
from tracefs.workbench import Session


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class SnapshotCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / "repo"
        self.src = self.base / "src"
        self.src.mkdir()

    def snap(self, root=None, label="S1", **options):
        return catalog.snapshot(self.repo, root or self.src, label, "local", **options)

    def object(self, data):
        digest = hashlib.sha256(data).hexdigest()
        return store.object_path(self.repo, digest)


class ScopeTests(SnapshotCase):
    def test_archive_inside_source_is_excluded(self):
        self.repo = self.src / ".tracefs"
        write(self.src / "a.txt", b"A")
        write(self.src / "sub" / "b.txt", b"B")
        write(self.repo / "marker.txt", b"keep out")
        result = catalog.snapshot(self.repo, self.src, "S1")
        self.assertEqual(result["files"], 2)
        with catalog.catalog(self.repo) as db:
            paths = {row["path"] for row in db.execute("SELECT path FROM versions")}
        self.assertEqual(paths, {"a.txt", "sub/b.txt"})

    def test_strict_rejects_junction_but_best_effort_skips_it(self):
        if os.name != "nt":
            self.skipTest("Windows junction")
        outside = self.base / "outside"
        outside.mkdir()
        write(outside / "secret.txt", b"S")
        link = self.src / "linked"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                              capture_output=True, text=True)
        if made.returncode:
            self.skipTest("cannot create junction: " + made.stderr)
        self.addCleanup(lambda: subprocess.run(["cmd", "/c", "rmdir", str(link)],
                                               capture_output=True))
        write(self.src / "ok.txt", b"O")
        with self.assertRaisesRegex(ValueError, "链接或联接点"):
            self.snap(label="Strict")
        result = self.snap(label="Best", best_effort=True)
        self.assertEqual((result["files"], result["skipped"]), (1, 1))
        with catalog.catalog(self.repo) as db:
            info = catalog.snapshot_info(db, "Best")
        self.assertEqual((info["skipped"], info["skipped_sample"][0]["path"]), (1, "linked"))
        self.assertIn("链接", info["skipped_sample"][0]["reason"])
        self.assertEqual((outside / "secret.txt").read_bytes(), b"S")

    def test_best_effort_skips_unreadable_directory(self):
        write(self.src / "ok.txt", b"O")
        write(self.src / "blocked" / "x.txt", b"X")
        real = os.scandir
        blocked = self.src / "blocked"

        def fake(path):
            if os.path.normcase(str(path)) == os.path.normcase(str(blocked)):
                raise PermissionError(13, "denied", str(path))
            return real(path)

        with patch("tracefs.collect.os.scandir", side_effect=fake):
            with self.assertRaises(PermissionError):
                self.snap(label="Strict")
        with patch("tracefs.collect.os.scandir", side_effect=fake):
            result = self.snap(label="Best", best_effort=True)
        self.assertEqual((result["files"], result["skipped"]), (1, 1))
        with catalog.catalog(self.repo) as db:
            info = catalog.snapshot_info(db, "Best")
        self.assertEqual(info["skipped_sample"][0]["path"], "blocked")
        self.assertIn("无法读取目录", info["skipped_sample"][0]["reason"])

    def test_best_effort_skips_capture_failure(self):
        write(self.src / "good.txt", b"G")
        write(self.src / "busy.txt", b"B")
        original = store.capture

        def fake(repo, path, limit, *, timed=False, cancel=None, created=None):
            if path.name == "busy.txt":
                raise ValueError("采集时文件已变化，请重试")
            return original(repo, path, limit, timed=timed, cancel=cancel, created=created)

        with patch("tracefs.catalog.store.capture", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "已变化"):
                self.snap(label="Strict")
        with patch("tracefs.catalog.store.capture", side_effect=fake):
            result = self.snap(label="Best", best_effort=True)
        self.assertEqual((result["files"], result["skipped"]), (1, 1))
        with catalog.catalog(self.repo) as db:
            info = catalog.snapshot_info(db, "Best")
        self.assertEqual(info["skipped_sample"][0]["path"], "busy.txt")
        self.assertIn("无法归档", info["skipped_sample"][0]["reason"])

    def test_restoring_to_target_inside_source_is_still_rejected(self):
        write(self.src / "a.txt", b"A")
        self.snap()
        with catalog.catalog(self.repo) as db:
            with self.assertRaisesRegex(ValueError, "源目录之外"):
                from tracefs.restore import restore
                restore(db, self.repo, "S1", self.src / "restored", True)


class InfoAndDeleteTests(SnapshotCase):
    def test_snapshot_info_counts_shared_and_index_only(self):
        write(self.src / "a.txt", b"A")
        write(self.src / "copy.txt", b"A")
        write(self.src / "big.txt", b"12345")
        self.snap(label="S1", limit=2)
        with catalog.catalog(self.repo) as db:
            info = catalog.snapshot_info(db, "S1")
        self.assertEqual((info["files"], info["unique"]), (3, 2))
        self.assertEqual((info["archived"], info["index_only"]), (2, 1))
        self.assertEqual((info["bytes"], info["reclaimable"], info["shared"]), (1, 1, 0))

    def test_delete_keeps_shared_objects_and_removes_run_rows(self):
        one = self.base / "one"
        two = self.base / "two"
        write(one / "a.txt", b"A")
        write(one / "common.txt", b"B")
        write(two / "b.txt", b"B")
        write(two / "c.txt", b"C")
        catalog.snapshot(self.repo, one, "S1")
        catalog.snapshot(self.repo, two, "S2")
        with catalog.catalog(self.repo) as db:
            record.record(db, "S1", "R1", "a.txt", [], [], ["common.txt"])
            info = catalog.snapshot_info(db, "S1")
        self.assertEqual((info["bytes"], info["reclaimable"], info["shared"]), (2, 1, 1))
        preview = catalog.delete_snapshot(self.repo, "S1", dry_run=True)
        self.assertEqual((preview["planned"], preview["objects"]), (1, 1))
        self.assertTrue((self.repo / "objects").is_dir())
        self.assertTrue(self.object(b"A").is_file())
        removed = catalog.delete_snapshot(self.repo, "S1")
        self.assertTrue(removed["deleted"])
        self.assertEqual((removed["freed"], removed["objects"]), (1, 1))
        self.assertFalse(self.object(b"A").exists())
        self.assertTrue(self.object(b"B").exists())
        self.assertTrue(self.object(b"C").exists())
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM run_files").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM contents WHERE sha256=?",
                                        (hashlib.sha256(b"A").hexdigest(),)).fetchone()[0], 0)
            self.assertEqual(len(search(db, "snap:S1")["candidates"]), 0)
            self.assertEqual(len(search(db, "snap:S2")["candidates"]), 2)
        final = catalog.delete_snapshot(self.repo, "S2", vacuum=True)
        self.assertEqual(final["freed"], 2)
        self.assertFalse(self.object(b"B").exists())
        self.assertFalse(self.object(b"C").exists())
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 0)

    def test_delete_can_keep_objects_for_later_gc(self):
        write(self.src / "d.txt", b"D")
        self.snap(label="S1")
        removed = catalog.delete_snapshot(self.repo, "S1", keep_objects=True)
        self.assertEqual(removed["freed"], 0)
        self.assertTrue(self.object(b"D").is_file())
        preview = catalog.gc(self.repo, dry_run=True)
        self.assertEqual((preview["contents"], preview["objects"]), (1, 1))
        result = catalog.gc(self.repo)
        self.assertEqual((result["removed"], result["contents"]), (1, 1))
        self.assertFalse(self.object(b"D").exists())

    def test_gc_removes_orphan_object_and_orphan_content(self):
        write(self.src / "x.txt", b"X")
        self.snap(label="S1")
        orphan = hashlib.sha256(b"orphan").hexdigest()
        orphan_row = hashlib.sha256(b"row").hexdigest()
        write(store.object_path(self.repo, orphan), b"orphan")
        with catalog.catalog(self.repo) as db:
            db.execute("INSERT INTO contents VALUES(?,?,1)", (orphan_row, 3))
        write(store.object_path(self.repo, orphan_row), b"row")
        preview = catalog.gc(self.repo, dry_run=True)
        self.assertEqual(preview["objects"], 2)
        self.assertTrue(store.object_path(self.repo, orphan).exists())
        result = catalog.gc(self.repo)
        self.assertEqual((result["removed"], result["contents"]), (2, 1))
        self.assertFalse(store.object_path(self.repo, orphan).exists())
        self.assertFalse(store.object_path(self.repo, orphan_row).exists())

    def test_gc_reports_missing_objects_without_forgetting_versions(self):
        write(self.src / "x.txt", b"X")
        self.snap(label="S1")
        self.object(b"X").unlink()
        report = catalog.gc(self.repo)
        self.assertEqual(report["missing"], 1)
        self.assertEqual(report["missing_sample"], [hashlib.sha256(b"X").hexdigest()])
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM versions").fetchone()[0], 1)

    def test_rename_uses_the_database_repository_lock_by_default(self):
        catalog.snapshot(self.repo, self.src, "S1")
        with catalog.catalog(self.repo) as db, maintenance(self.repo):
            with self.assertRaisesRegex(ValueError, "其它整理操作"):
                catalog.rename_snapshot(db, "S1", "S2")

    def test_rename_snapshot_and_reject_duplicate(self):
        write(self.src / "a.txt", b"A")
        self.snap(label="S1")
        self.snap(label="S2")
        with catalog.catalog(self.repo) as db:
            with self.assertRaisesRegex(ValueError, "已存在"):
                catalog.rename_snapshot(db, "S1", "S2")
            with self.assertRaisesRegex(ValueError, "非空"):
                catalog.rename_snapshot(db, "S1", "  ")
            result = catalog.rename_snapshot(db, "S1", "Renamed")
            self.assertEqual(result["label"], "Renamed")
            labels = [item["label"] for item in catalog.snapshots(db)["snapshots"]]
        self.assertEqual(labels, ["Renamed", "S2"])


class DesktopManagementTests(SnapshotCase):
    def test_session_create_passes_best_effort_and_returns_result(self):
        write(self.src / "a.txt", b"A")
        session = Session(self.base / "profile")
        data = session.create(str(self.repo), str(self.src), "S1", bestEffort=True)
        self.assertEqual(data["created"]["files"], 1)
        self.assertEqual(data["created"]["skipped"], 0)
        self.assertTrue(any(s["label"] == "S1" for s in data["snaps"]))

    def test_session_restores_whole_snapshot_by_label(self):
        write(self.src / "a.txt", b"A")
        write(self.src / "sub" / "b.txt", b"B")
        self.snap(label="S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        target = self.base / "restored"
        plan = session.plan(None, str(target), True, label="S1")
        self.assertTrue(plan["token"])
        self.assertEqual(plan["count"], 2)
        result = session.apply(plan["token"])
        self.assertEqual(result["verified"], 2)
        self.assertEqual((target / "sub" / "b.txt").read_bytes(), b"B")

    def test_session_delete_and_gc(self):
        write(self.src / "a.txt", b"A")
        self.snap(label="S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        info = session.snapshotInfo("S1")
        self.assertEqual(info["files"], 1)
        renamed = session.renameSnapshot("S1", "T1")
        self.assertEqual(renamed["label"], "T1")
        dry = session.deleteSnapshot("T1", dryRun=True)
        self.assertFalse(dry["deleted"])
        done = session.deleteSnapshot("T1")
        self.assertTrue(done["deleted"])
        gc = session.gc(dryRun=True)
        self.assertEqual(gc["objects"], 0)


if __name__ == "__main__":
    unittest.main()
