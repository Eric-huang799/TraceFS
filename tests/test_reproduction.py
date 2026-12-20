"""A run check reads only the declared upstream objects of its snapshot."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import catalog, experiment, record, store
from tracefs.ops import OperationCancelled
from tracefs.reproduction import check_run


class RunCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.repo = self.tmp / "library"
        self.src = self.tmp / "work"
        self.src.mkdir()
        self.files = {
            "job.py": b"raise RuntimeError('never run me')",
            "data": b"input",
            "config": b"settings",
            "other": b"not needed",
            "output": b"result",
        }
        for name, content in self.files.items():
            (self.src / name).write_bytes(content)

    def archive(self, limit=1024, status="success"):
        catalog.snapshot(self.repo, self.src, "v1", limit=limit)
        with catalog.catalog(self.repo) as db:
            record.record(db, "v1", "trial", "job.py", ["data"], ["config"], ["output"],
                          status=status)

    def obj(self, name):
        return store.object_path(self.repo, hashlib.sha256(self.files[name]).hexdigest())

    def test_offline_check_reads_only_distinct_declared_dependencies(self):
        (self.src / "config").write_bytes(self.files["data"])
        self.archive()
        shutil.rmtree(self.src)
        # Neither unrelated files nor outputs are required for input readiness.
        self.obj("other").unlink()
        self.obj("output").unlink()
        listing = {path: path.stat().st_mtime_ns for path in self.repo.rglob("*")}
        with patch("tracefs.store.sha256", wraps=store.sha256) as hash_file, \
             patch("subprocess.run", side_effect=AssertionError("executed a command")):
            info = check_run(self.repo, "v1", "trial")
        self.assertEqual(hash_file.call_count, 2)
        self.assertEqual({call.args[0] for call in hash_file.call_args_list},
                         {self.obj("job.py"), self.obj("data")})
        self.assertEqual(listing, {path: path.stat().st_mtime_ns for path in self.repo.rglob("*")})
        self.assertTrue(info["inputs_ready"])
        self.assertEqual(info["summary"]["verified"], 3)
        self.assertEqual(info["evidence"], "manual")
        self.assertTrue(any("人工" in message for message in info["warnings"]))
        self.assertNotIn(self.tmp.name, json.dumps(info))
        self.assertEqual({f["state"] for f in info["files"] if f["role"] == "output"},
                         {"not_checked"})

    def test_observed_run_includes_recorded_times(self):
        with experiment("trial", repo=self.repo, root=self.src, label="v1", script="job.py",
                        inputs=["data"], configs=["config"], outputs=["output"]):
            (self.src / "output").write_bytes(b"new")
        info = check_run(self.repo, "v1", "trial")
        self.assertEqual(info["evidence"], "observed")
        self.assertTrue(info["started"])
        self.assertLessEqual(info["started"], info["finished"])
        self.assertTrue(info["inputs_ready"])
        self.assertEqual({f["role"] for f in info["files"]},
                         {"input", "output", "script", "config"})

    def test_missing_corrupt_and_index_only_are_distinguished(self):
        self.archive(limit=8)
        self.obj("data").unlink()
        self.obj("config").write_bytes(b"tampered")
        info = check_run(self.repo, "v1", "trial")
        self.assertFalse(info["inputs_ready"])
        self.assertEqual(info["summary"], dict(verified=0, index_only=1, corrupt=1,
                                               missing=1, unavailable=0))
        self.assertEqual({f["path"]: f["state"] for f in info["files"]},
                         {"job.py": "index_only", "data": "missing",
                          "config": "corrupt", "output": "not_checked"})

    def test_broken_manifest_never_reports_ready(self):
        self.archive()
        with sqlite3.connect(self.repo / "catalog.sqlite3") as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("DELETE FROM versions WHERE path='data'")
        db.close()
        info = check_run(self.repo, "v1", "trial")
        self.assertFalse(info["inputs_ready"])
        self.assertEqual(info["summary"]["corrupt"], 1)

    def test_case_collisions_prevent_windows_reconstruction(self):
        self.archive()
        with catalog.catalog(self.repo) as db:
            db.execute("INSERT INTO versions SELECT snapshot,'DATA',sha256,name_key,extension "
                       "FROM versions WHERE path='data'")
            db.execute("INSERT INTO run_files SELECT run_id,snapshot,'DATA','input' "
                       "FROM run_files WHERE path='data'")
        info = check_run(self.repo, "v1", "trial")
        self.assertEqual(info["summary"]["verified"], 4)
        self.assertFalse(info["inputs_ready"])
        self.assertTrue(any("冲突" in msg for msg in info["warnings"]))

    def test_wrong_label_failed_or_unknown_run_is_rejected(self):
        self.archive(status="failed")
        for label, run in (("other", "trial"), ("v1", "missing"), ("v1", "trial")):
            with self.assertRaises(ValueError):
                check_run(self.repo, label, run)

    def test_cancel_releases_reader_and_lock(self):
        self.archive()
        cancel = threading.Event()
        with self.assertRaises(OperationCancelled):
            check_run(self.repo, "v1", "trial", progress=lambda *args: cancel.set(),
                      cancel=cancel)
        self.assertTrue(check_run(self.repo, "v1", "trial")["inputs_ready"])
