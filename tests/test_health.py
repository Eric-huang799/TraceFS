"""Read-only archive health checks against disposable catalogs and objects."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import catalog, store
from tracefs.health import check_health
from tracefs.maintenance import maintenance
from tracefs.ops import OperationCancelled


def digest(data):
    return hashlib.sha256(data).hexdigest()


class HealthCase(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.src = Path(base.name) / "source"
        self.repo = Path(base.name) / "归档 #1"
        self.src.mkdir()
        self.db = self.repo / "catalog.sqlite3"

    def publish(self, *contents, label="first", limit=1024):
        for i, body in enumerate(contents):
            (self.src / str(i)).write_bytes(body)
        catalog.snapshot(self.repo, self.src, label, limit=limit)

    def fingerprint(self):
        return {p.relative_to(self.repo): (p.stat().st_mtime_ns, digest(p.read_bytes()))
                for p in self.repo.rglob("*") if p.is_file()}

    def test_referenced_once_no_writes_and_index_only_not_damage(self):
        self.publish(b"same", b"same", b"large", limit=4)
        self.publish(b"same", b"same", b"large", label="second", limit=4)
        before = self.fingerprint()
        progress = []
        with patch.object(store, "sha256", wraps=store.sha256) as compute:
            report = check_health(str(self.repo), progress=lambda *p: progress.append(p))
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(before, self.fingerprint())
        self.assertEqual([report[key] for key in
                          ("snapshots", "versions", "objects", "archived_bytes",
                           "verified", "index_only", "issue_count")], [2, 6, 2, 4, 1, 1, 0])
        self.assertTrue(report["healthy"] and report["sqlite_ok"] and report["complete"])
        self.assertEqual(progress[0][0], "sqlite")
        self.assertEqual(progress[-1][2:], (2, 2))
        self.assertNotIn("source", json.dumps(report))

    def test_corrupt_missing_unavailable_limit_does_not_stop_check(self):
        self.publish(b"one", b"two", b"three", b"four")
        store.object_path(self.repo, digest(b"one")).write_bytes(b"bad")
        store.object_path(self.repo, digest(b"two")).unlink()
        before = self.fingerprint()
        real = store.sha256

        def denied(path, cancel=None):
            if path == store.object_path(self.repo, digest(b"three")):
                raise PermissionError()
            return real(path, cancel=cancel)

        with patch.object(store, "sha256", side_effect=denied):
            report = check_health(self.repo, limit=1)
        self.assertFalse(report["healthy"])
        self.assertTrue(report["complete"] and report["sqlite_ok"] and report["truncated"])
        self.assertEqual(len(report["issues"]), 1)
        self.assertEqual(report["issue_count"], 3)
        for state in ("verified", "missing", "corrupt", "unavailable"):
            self.assertEqual(report[state], 1)
        self.assertEqual(before, self.fingerprint())

    def test_no_gc_and_no_legacy_lock_created(self):
        self.publish(b"retained")
        catalog.delete_snapshot(self.repo, "first", keep_objects=True)
        (self.repo / "maintenance.lock").unlink()
        (self.repo / ".tracefs-object-abandoned").write_bytes(b"temp")
        before = self.fingerprint()
        report = check_health(self.repo)
        self.assertTrue(report["healthy"])
        self.assertEqual(report["objects"], 0)
        self.assertEqual(before, self.fingerprint())

    def test_maintenance_excluded_in_both_directions(self):
        self.publish(b"ok")
        with maintenance(self.repo):
            with self.assertRaisesRegex(ValueError, "整理操作"):
                check_health(self.repo)

        def probe(stage, *args):
            if stage == "verify":
                with self.assertRaisesRegex(ValueError, "整理操作"):
                    catalog.gc(self.repo)

        self.assertTrue(check_health(self.repo, progress=probe)["healthy"])

    def test_cancel_during_check_releases_lock(self):
        self.publish(b"a", b"b", b"c")
        for phase in ("sqlite", "verify"):
            cancel = threading.Event()

            def stop(stage, *args):
                if stage == phase:
                    cancel.set()

            with self.assertRaises(OperationCancelled):
                check_health(self.repo, cancel=cancel, progress=stop)
        self.assertTrue(check_health(self.repo)["healthy"])

    def test_invalid_catalog_and_nonexistent_repository(self):
        with self.assertRaises(ValueError):
            check_health(self.repo)
        self.assertFalse(self.repo.exists())
        self.repo.mkdir()
        self.db.write_bytes(b"broken")
        before = self.fingerprint()
        result = check_health(self.repo)
        self.assertTrue(result["sqlite_error"])
        self.assertFalse(result["sqlite_ok"] or result["healthy"] or result["complete"])
        self.assertEqual(before, self.fingerprint())

    def test_uncheckpointed_wal_is_visible_and_fk_damage_detected(self):
        self.publish(b"example")
        with sqlite3.connect(self.db) as writer:
            self.addCleanup(writer.close)
            writer.execute("PRAGMA foreign_keys=OFF")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("DELETE FROM contents")
            writer.commit()
            result = check_health(self.repo)
        self.assertFalse(result["healthy"] or result["sqlite_ok"] or result["complete"])
        self.assertIn("外键", result["sqlite_error"])

    def test_unsafe_catalog_paths_and_object_links_rejected(self):
        self.publish(b"ok")
        reject = store.reject_links
        for unsafe in (self.db, self.repo / "maintenance.lock",
                       self.repo / "catalog.sqlite3-wal", store.object_path(self.repo, digest(b"ok"))):
            def guard(path):
                if path == unsafe:
                    raise ValueError("路径经过链接")
                reject(path)

            with patch.object(store, "reject_links", side_effect=guard):
                if unsafe.parent == self.repo:
                    with self.assertRaisesRegex(ValueError, "链接"):
                        check_health(self.repo)
                else:
                    result = check_health(self.repo)
                    self.assertEqual(result["unavailable"], 1)
                    self.assertFalse(result["healthy"])

    def test_bad_metadata_and_zero_sample(self):
        self.publish(b"ok")
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE contents SET size=99")
        result = check_health(self.repo, limit=0)
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["corrupt"], 1)
        for limit in (-1, 1001, 1.5, True):
            with self.assertRaises(ValueError):
                check_health(self.repo, limit=limit)
