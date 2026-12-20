"""Automatic protection uses strict, atomic, content-based local snapshots."""
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import catalog, store
from tracefs.health import check_health
from tracefs.maintenance import maintenance
from tracefs.ops import OperationCancelled
from tracefs.protection import protect_once


class ProtectCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "实验目录"
        self.src.mkdir()
        self.repo = self.root / "archive"
        self.file = self.src / "a.txt"
        self.file.write_bytes(b"old")

    def labels(self):
        with catalog.catalog(self.repo) as db:
            return [r["label"] for r in catalog.snapshots(db)["snapshots"]]

    def test_unchanged_tree_and_timestamps_do_not_create_history(self):
        first = protect_once(self.repo, self.src)
        self.assertTrue(first["changed"])
        old_time = self.file.stat().st_mtime_ns
        new_time = old_time + 2_000_000_000
        os.utime(self.file, ns=(new_time, new_time))
        same = protect_once(self.repo, self.src)
        self.assertFalse(same["changed"])
        self.assertEqual((same["label"], same["versions"]), (first["label"], 1))
        self.file.write_bytes(b"new")
        os.utime(self.file, ns=(new_time, new_time))
        second = protect_once(self.repo, self.src)
        self.assertTrue(second["changed"])
        self.assertEqual(self.labels(), [first["label"], second["label"]])
        self.assertEqual(check_health(self.repo)["verified"], 2)

    def test_rename_delete_empty_and_reappearance(self):
        protect_once(self.repo, self.src)
        renamed = self.file.rename(self.src / "b.txt")
        self.assertTrue(protect_once(self.repo, self.src)["changed"])
        renamed.unlink()
        empty = protect_once(self.repo, self.src)
        self.assertTrue(empty["changed"])
        self.assertEqual(empty["files"], 0)
        self.assertFalse(protect_once(self.repo, self.src)["changed"])
        self.file.write_bytes(b"old")
        self.assertTrue(protect_once(self.repo, self.src)["changed"])
        self.assertEqual(len(self.labels()), 4)

    def test_same_bytes_in_other_root_or_environment_are_not_same_history(self):
        other = self.root / "other"
        other.mkdir()
        (other / self.file.name).write_bytes(self.file.read_bytes())
        catalog.snapshot(self.repo, self.src, "foreign", env="other")
        self.assertTrue(protect_once(self.repo, self.src)["changed"])
        self.assertTrue(protect_once(self.repo, other)["changed"])
        self.assertFalse(protect_once(self.repo, self.src)["changed"])
        catalog.snapshot(self.repo, self.src, "manual")
        catalog.snapshot(self.repo, self.src, "manual-copy")
        result = protect_once(self.repo, self.src)
        self.assertFalse(result["changed"])
        self.assertEqual(result["label"], "manual-copy")
        self.assertEqual(len(self.labels()), 5)

    def test_replaces_incomplete_baseline_once_and_preserves_skipped_evidence(self):
        catalog.snapshot(self.repo, self.src, "incomplete")
        with catalog.catalog(self.repo) as db:
            db.execute("INSERT INTO skipped VALUES(1,'other','无法读取')")
        self.assertTrue(protect_once(self.repo, self.src)["changed"])
        self.assertFalse(protect_once(self.repo, self.src)["changed"])
        with catalog.catalog(self.repo) as db:
            self.assertEqual(catalog.snapshot_info(db, "incomplete")["skipped"], 1)

    def test_new_budget_upgrades_bytes_in_place_and_never_downgrades(self):
        first = protect_once(self.repo, self.src, max_mib=0)
        self.assertEqual(first["index_only"], 1)
        upgraded = protect_once(self.repo, self.src, max_mib=1)
        self.assertFalse(upgraded["changed"])
        self.assertEqual(upgraded["index_only"], 0)
        self.assertEqual(upgraded["added_bytes"], 3)
        self.assertEqual(protect_once(self.repo, self.src, max_mib=0)["index_only"], 0)
        self.assertEqual(self.labels(), [first["label"]])
        self.assertEqual(check_health(self.repo)["verified"], 1)

    def test_post_capture_cancellation_does_not_publish_or_leave_new_bytes(self):
        first = protect_once(self.repo, self.src)
        self.file.write_bytes(b"changed")
        cancel = threading.Event()

        def stop(stage, *progress):
            if stage == "compare":
                cancel.set()

        with self.assertRaises(OperationCancelled):
            protect_once(self.repo, self.src, cancel=cancel, progress=stop)
        self.assertEqual(self.labels(), [first["label"]])
        digest = hashlib.sha256(b"changed").hexdigest()
        self.assertFalse(store.object_path(self.repo, digest).exists())
        self.assertEqual(check_health(self.repo)["verified"], 1)
        self.assertTrue(protect_once(self.repo, self.src)["changed"])

    def test_unstable_file_aborts_whole_capture(self):
        first = protect_once(self.repo, self.src)
        self.file.write_bytes(b"new")
        (self.src / "z.txt").write_bytes(b"busy")
        capture = store.capture

        def unstable(repo, path, *args, **kwargs):
            if path.name == "z.txt":
                raise ValueError("采集时文件已变化")
            return capture(repo, path, *args, **kwargs)

        with patch.object(store, "capture", side_effect=unstable):
            with self.assertRaisesRegex(ValueError, "已变化"):
                protect_once(self.repo, self.src)
        self.assertEqual(self.labels(), [first["label"]])
        self.assertEqual(catalog.gc(self.repo, dry_run=True)["objects"], 0)
        self.assertEqual(check_health(self.repo)["verified"], 1)

    def test_invalid_overlap_or_non_library_does_not_write(self):
        for repo, src in ((self.src, self.src), (self.root, self.src), (self.src / "repo", self.src),
                          (self.repo, self.file), (self.repo, ""), ("", self.src)):
            with self.assertRaises(ValueError):
                protect_once(repo, src)
        for limit in (-1, False, 1.5):
            with self.assertRaises(ValueError):
                protect_once(self.repo, self.src, max_mib=limit)
        self.assertFalse(self.repo.exists())
        self.repo.mkdir()
        marker = self.repo / ".tracefs-object-user"
        marker.write_bytes(b"important")
        with self.assertRaises(ValueError):
            protect_once(self.repo, self.src)
        self.assertEqual(marker.read_bytes(), b"important")
        self.assertFalse((self.repo / "catalog.sqlite3").exists())

    def test_protection_respects_lock_and_rejects_linked_library_parts(self):
        first = protect_once(self.repo, self.src)
        with maintenance(self.repo):
            with self.assertRaisesRegex(ValueError, "整理操作"):
                protect_once(self.repo, self.src)
        reject = store.reject_links
        for blocked in (self.src, self.repo / "objects", self.repo / "maintenance.lock",
                        self.repo / "catalog.sqlite3-shm"):
            def guard(path):
                if path == blocked:
                    raise ValueError("路径经过链接")
                reject(path)

            with patch.object(store, "reject_links", side_effect=guard):
                with self.assertRaisesRegex(ValueError, "链接"):
                    protect_once(self.repo, self.src)
        self.assertEqual(self.labels(), [first["label"]])
