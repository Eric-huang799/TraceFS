"""Crash/durability checks for the archive store."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tracefs import catalog, restore, store

ROOT = Path(__file__).resolve().parents[1]


class CrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / "archive"
        self.src = self.base / "source"
        self.src.mkdir()
        (self.src / "one.txt").write_text("one", encoding="utf8")
        (self.src / "two.txt").write_text("two", encoding="utf8")

    def test_install_syncs_before_publishing(self):
        digest = __import__("hashlib").sha256(b"payload").hexdigest()
        events = []
        original = store._replace_durable
        real_fsync = os.fsync

        def fsync(fd):
            events.append("fsync")
            real_fsync(fd)

        def replace(source, target):
            events.append("replace")
            return original(source, target)

        with patch("tracefs.store.os.fsync", side_effect=fsync), \
                patch("tracefs.store._replace_durable", side_effect=replace):
            store.install(self.repo, None, digest, b"payload")
        self.assertEqual(events[:2], ["fsync", "replace"])
        self.assertTrue(store.object_path(self.repo, digest).is_file())

    def test_clean_temporary_removes_new_and_legacy_staging_only(self):
        self.repo.mkdir()
        current = self.repo / (store.TEMP_PREFIX + "abc")
        legacy = self.repo / "tmpabcd1234"
        catalog_file = self.repo / "catalog.sqlite3"
        object_file = store.object_path(self.repo, "a" * 64)
        for path in (current, legacy, catalog_file):
            path.write_bytes(b"x")
        object_file.parent.mkdir(parents=True)
        object_file.write_bytes(b"y")
        store.clean_temporary(self.repo)
        self.assertFalse(current.exists())
        self.assertFalse(legacy.exists())
        self.assertTrue(catalog_file.exists())
        self.assertTrue(object_file.exists())

    def test_catalog_uses_full_sync(self):
        with catalog.catalog(self.repo, create=True) as db:
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)

    def test_restore_fsyncs_written_files(self):
        catalog.snapshot(self.repo, self.src, "S1")
        target = self.base / "restored"
        real_fsync = os.fsync
        with patch("tracefs.restore.os.fsync", side_effect=real_fsync) as fsync:
            with catalog.catalog(self.repo) as db:
                report = restore.restore(db, self.repo, "S1", target)
        self.assertEqual(report["verified"], 2)
        self.assertGreaterEqual(fsync.call_count, 2)
        self.assertEqual((target / "one.txt").read_text(encoding="utf8"), "one")

    def test_hard_kill_rolls_back_snapshot_and_gc_reclaims_objects(self):
        (self.src / "a-large.bin").write_bytes(b"x" * (2 * 1024 * 1024))
        marker = self.base / "marker"
        script = """
import os, time
from pathlib import Path
from tracefs import catalog, store
repo = Path(os.environ["TRACEFS_TEST_REPO"])
src = Path(os.environ["TRACEFS_TEST_SRC"])
marker = Path(os.environ["TRACEFS_TEST_MARKER"])
original = store.install
def install(*args, **kwargs):
    result = original(*args, **kwargs)
    marker.write_text("installed", encoding="utf8")
    time.sleep(60)
    return result
store.install = install
catalog.snapshot(repo, src, "S1")
"""
        env = os.environ.copy()
        env.update(TRACEFS_TEST_REPO=str(self.repo), TRACEFS_TEST_SRC=str(self.src),
                   TRACEFS_TEST_MARKER=str(marker))
        process = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", script],
                                   cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        deadline = time.monotonic() + 20
        try:
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists(), "child did not reach the mid-snapshot point")
        finally:
            if process.poll() is None:
                process.kill()
            output, error = process.communicate(timeout=10)
        self.assertIsNotNone(process.returncode)
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 0)
        objects = list((self.repo / "objects").glob("*/*"))
        self.assertTrue(objects)
        result = catalog.gc(self.repo)
        self.assertGreaterEqual(result["objects"], len(objects))
        self.assertEqual(list((self.repo / "objects").glob("*/*")), [])
        created = catalog.snapshot(self.repo, self.src, "S1")
        self.assertEqual(created["files"], 3)


if __name__ == "__main__":
    unittest.main()
