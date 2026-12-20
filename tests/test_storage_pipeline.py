"""Local snapshot concurrency, durability and rollback boundaries."""
import errno
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import catalog, store
from tracefs.ops import OperationCancelled
from tracefs.restore import restore


class SnapshotPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows runners can supply an 8.3 alias for TEMP. Match the
        # canonical path passed to workers by catalog.local_root().
        base = Path(tmp.name).resolve()
        self.repo = base / "repo"
        self.src = base / "source"
        self.src.mkdir()

    def fill(self, n, unique):
        for i in range(n):
            (self.src / f"{i:03}.bin").write_bytes(bytes([i % unique]) * 4096)

    def assert_rolled_back(self):
        with catalog.catalog(self.repo) as db:
            self.assertEqual(catalog.snapshots(db)["snapshots"], [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(list(self.repo.glob(store.TEMP_PREFIX + "*")), [])
        self.assertEqual(list((self.repo / "objects").glob("*/*")), [])

    def test_directory_barrier_covers_each_bucket_once_before_commit(self):
        self.fill(40, 40)
        objects = self.repo / "objects"
        buckets = {objects / hashlib.sha256(bytes([i]) * 4096).hexdigest()[:2]
                   for i in range(40)}
        events = []
        sync = store.sync_directory

        def record(path):
            events.append(path)
            return sync(path)

        def check(db, sid, result):
            self.assertEqual(result["new_objects"], 40)
            self.assertCountEqual(events, [*buckets, objects, self.repo])
            self.assertEqual(events[-2:], [objects, self.repo])

        with patch.object(store, "sync_directory", record):
            catalog.snapshot(self.repo, self.src, "a", _before_commit=check)
            events.clear()
            catalog.snapshot(self.repo, self.src, "b")
            self.assertFalse(events)

    def test_index_only_upgrade_and_repair_require_directory_sync(self):
        self.fill(1, 1)
        digest = hashlib.sha256(bytes(4096)).hexdigest()
        obj = store.object_path(self.repo, digest)
        catalog.snapshot(self.repo, self.src, "index", limit=0)
        obj.parent.mkdir(parents=True)
        obj.write_bytes(bytes(4096))
        for label in ("upgrade", "repair"):
            if label == "repair":
                obj.unlink()
            with patch.object(store, "sync_directory", wraps=store.sync_directory) as sync:
                result = catalog.snapshot(self.repo, self.src, label)
                self.assertEqual(result["index_only"], 0)
                sync.assert_any_call(obj.parent)
                self.assertEqual(obj.read_bytes(), bytes(4096))

    def test_single_file_does_not_spawn_a_thread_or_probe_the_gpu(self):
        self.fill(1, 1)
        with patch.object(catalog, "_snapshot_workers", side_effect=AssertionError("extra probe")):
            result = catalog.snapshot(self.repo, self.src, "a")
        self.assertEqual(result["files"], 1)

    def test_orphan_from_interrupted_batch_must_be_synced_on_first_reference(self):
        self.fill(1, 1)
        data = bytes(4096)
        digest = hashlib.sha256(data).hexdigest()
        orphan = store.object_path(self.repo, digest)
        orphan.parent.mkdir(parents=True)
        orphan.write_bytes(data)

        def fail_if_bucket(path):
            if path == orphan.parent:
                raise OSError(errno.EIO, "disk")

        with patch.object(store, "sync_directory", side_effect=fail_if_bucket):
            with self.assertRaises(OSError):
                catalog.snapshot(self.repo, self.src, "a")
        self.assertEqual(orphan.read_bytes(), data)
        with catalog.catalog(self.repo) as db:
            self.assertFalse(catalog.snapshots(db)["snapshots"])
        self.assertEqual(catalog.snapshot(self.repo, self.src, "a")["new_objects"], 1)

    def test_best_effort_does_not_hide_target_disk_full(self):
        self.fill(3, 3)
        with patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaisesRegex((ValueError, OSError), "disk full"):
                catalog.snapshot(self.repo, self.src, "a", best_effort=True)
        self.assert_rolled_back()

    def test_best_effort_rejects_corrupt_existing_object(self):
        self.fill(2, 2)
        catalog.snapshot(self.repo, self.src, "a")
        digest = hashlib.sha256(bytes(4096)).hexdigest()
        dest = store.object_path(self.repo, digest)
        dest.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "已有对象损坏"):
            catalog.snapshot(self.repo, self.src, "b", best_effort=True)
        self.assertEqual(dest.read_bytes(), b"bad")
        with catalog.catalog(self.repo) as db:
            self.assertEqual([s["label"] for s in catalog.snapshots(db)["snapshots"]], ["a"])

    def test_worker_rechecks_parent_before_opening_queued_source(self):
        external = self.src.parent / "external"
        external.mkdir()
        (external / "data").write_bytes(b"private")
        linked = self.src / "replaced"
        if os.name == "nt":
            import subprocess
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(external)],
                                    capture_output=True)
            if result.returncode:
                self.skipTest("cannot create junction")
            self.addCleanup(linked.rmdir)
        else:
            linked.symlink_to(external, target_is_directory=True)
        # Model a directory exchanged after scanning but before worker dispatch.
        with patch.object(catalog.collect, "scan", return_value=iter([linked / "data"])):
            with self.assertRaisesRegex(ValueError, "链接或联接点"):
                catalog.snapshot(self.repo, self.src, "a")
        self.assert_rolled_back()

    def test_directory_io_error_prevents_commit_even_in_best_effort_mode(self):
        self.fill(3, 3)
        with patch.object(store, "sync_directory", side_effect=OSError(errno.EIO, "disk")):
            with self.assertRaises(OSError):
                catalog.snapshot(self.repo, self.src, "a", best_effort=True)
        self.assert_rolled_back()

    def test_cancel_during_final_sync_prevents_commit(self):
        self.fill(1, 1)
        cancel = threading.Event()
        with patch.object(store, "sync_directory", side_effect=lambda path: cancel.set()):
            with self.assertRaises(OperationCancelled):
                catalog.snapshot(self.repo, self.src, "a", cancel=cancel)
        self.assert_rolled_back()

    def test_parallel_duplicates_publish_once_with_ordered_progress(self):
        self.fill(40, 3)
        main = threading.get_ident()
        workers, calls = set(), []
        pair = threading.Barrier(2, timeout=5)
        original = store.capture

        def capture(repo, path, *args, **kwargs):
            workers.add(threading.get_ident())
            if path.stem in {"000", "001"}:
                pair.wait()
            return original(repo, path, *args, **kwargs)

        def progress(stage, text, count, total):
            self.assertEqual(threading.get_ident(), main)
            calls.append(count)

        with patch.object(catalog, "_snapshot_workers", return_value=2), \
                patch.object(store, "capture", capture):
            result = catalog.snapshot(self.repo, self.src, "one", progress=progress)
        self.assertEqual(len(workers), 2)
        self.assertEqual(calls, sorted(calls))
        self.assertEqual((result["files"], result["new_objects"]), (40, 3))
        self.assertEqual(len(list((self.repo / "objects").glob("*/*"))), 3)
        with catalog.catalog(self.repo) as db:
            rows = db.execute("SELECT path,sha256 FROM versions ORDER BY rowid").fetchall()
        self.assertEqual([p for p, _ in rows], [f"{i:03}.bin" for i in range(40)])
        for name, digest in rows:
            data = (self.src / name).read_bytes()
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertEqual(store.object_path(self.repo, digest).read_bytes(), data)

    def test_sql_failure_waits_for_inflight_writers_before_rollback(self):
        self.fill(32, 32)
        with catalog.catalog(self.repo, create=True) as db:
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON versions
                          BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with patch.object(catalog, "_snapshot_workers", return_value=4):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "stop"):
                catalog.snapshot(self.repo, self.src, "a")
        self.assert_rolled_back()

    def test_cancel_after_first_row_leaves_no_pending_writes(self):
        self.fill(48, 32)
        cancel = threading.Event()
        def stop(stage, text, count, total):
            if count:
                cancel.set()
        with patch.object(catalog, "_snapshot_workers", return_value=4):
            with self.assertRaises(OperationCancelled):
                catalog.snapshot(self.repo, self.src, "a", progress=stop, cancel=cancel)
        self.assert_rolled_back()
        self.assertEqual(catalog.snapshot(self.repo, self.src, "a")["files"], 48)

    def test_tier_and_cpu_bound_parallelism(self):
        from tracefs import edition
        for tier, want in zip(edition.DESKTOP, (1, 2, 3, 4)):
            with self.subTest(tier=tier), patch.object(edition, "current", return_value={"tier": tier}):
                with patch.object(os, "cpu_count", return_value=24):
                    self.assertEqual(catalog._snapshot_workers(), want)
                with patch.object(os, "cpu_count", return_value=1):
                    self.assertEqual(catalog._snapshot_workers(), 1)

    @unittest.skipUnless(os.name == "nt", "Windows native staging")
    def test_native_corruption_never_publishes(self):
        from tracefs import native_copy
        src = self.src / "large.bin"
        src.write_bytes(b"x" * (16 * store.BLOCK + 3))

        def damaged(source, target, cancel=None, *, src, hasher):
            data = src.read()
            hasher.update(data)
            target.write_bytes(data[:-1] + b"z")
            return True

        with patch.object(native_copy, "try_copy", damaged):
            with self.assertRaisesRegex(ValueError, "临时对象校验失败"):
                catalog.snapshot(self.repo, self.src, "one", best_effort=True)
        self.assert_rolled_back()

    @unittest.skipUnless(os.name == "nt", "Windows native staging")
    def test_source_change_during_native_transfer_aborts(self):
        from tracefs import native_copy
        src = self.src / "large.bin"
        src.write_bytes(b"x" * (16 * store.BLOCK + 3))

        def changed(source, target, cancel=None, *, src, hasher):
            data = src.read()
            hasher.update(data)
            target.write_bytes(data)
            with source.open("ab") as f:
                f.write(b"!")
            return True

        with patch.object(native_copy, "try_copy", changed):
            with self.assertRaisesRegex(ValueError, "文件已变化"):
                catalog.snapshot(self.repo, self.src, "one")
        self.assert_rolled_back()

    @unittest.skipUnless(os.name == "nt", "Windows native staging")
    def test_unsupported_io_restarts_stream_and_hash_only_skips_copy(self):
        from tracefs import native_copy
        data = b"y" * (16 * store.BLOCK + 11)
        (self.src / "file.bin").write_bytes(data)
        calls = []

        def unsupported(source, target, cancel=None, *, src, hasher):
            calls.append(source)
            hasher.update(src.read(17))
            return False

        with patch.object(native_copy, "try_copy", unsupported):
            self.assertEqual(catalog.snapshot(self.repo, self.src, "a", limit=0)["index_only"], 1)
            self.assertFalse(calls)
            catalog.snapshot(self.repo, self.src, "b")
        self.assertEqual(calls, [self.src / "file.bin"])
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(store.object_path(self.repo, digest).read_bytes(), data)
        self.assertFalse(list(self.repo.glob(store.TEMP_PREFIX + "*")))

    @unittest.skipUnless(os.name == "nt", "Windows native staging")
    def test_native_restore_checks_the_copy_and_can_restart(self):
        from tracefs import native_copy
        data = b"z" * (16 * store.BLOCK + 27)
        (self.src / "file.bin").write_bytes(data)
        catalog.snapshot(self.repo, self.src, "a")
        out = self.src.parent / "out"

        def damage(source, target, cancel=None, *, src, hasher=None):
            target.write_bytes(b"corrupt")
            return True

        def fallback(source, target, cancel=None, *, src, hasher=None):
            src.read(31)
            return False

        with catalog.catalog(self.repo) as db:
            with patch.object(native_copy, "try_copy", damage):
                with self.assertRaisesRegex(ValueError, "恢复后校验失败"):
                    restore(db, self.repo, "a", out)
            self.assertFalse(out.exists())
            with patch.object(native_copy, "try_copy", fallback):
                self.assertEqual(restore(db, self.repo, "a", out)["verified"], 1)
        self.assertEqual((out / "file.bin").read_bytes(), data)

    def test_cancel_after_restore_sync_never_publishes_target(self):
        self.fill(1, 1)
        catalog.snapshot(self.repo, self.src, "a")
        out = self.src.parent / "out"
        cancel = threading.Event()
        with patch.object(store, "sync_directory", side_effect=lambda path: cancel.set()):
            with catalog.catalog(self.repo) as db, self.assertRaises(OperationCancelled):
                restore(db, self.repo, "a", out, cancel=cancel)
        self.assertFalse(out.exists())

    def test_restore_directory_io_failure_never_publishes_target(self):
        self.fill(1, 1)
        catalog.snapshot(self.repo, self.src, "a")
        out = self.src.parent / "out"
        with patch.object(store, "sync_directory", side_effect=OSError(errno.EIO, "disk")):
            with catalog.catalog(self.repo) as db, self.assertRaises(OSError):
                restore(db, self.repo, "a", out)
        self.assertFalse(out.exists())

    def test_cancellation_in_last_precommit_hook_rolls_back(self):
        self.fill(2, 2)
        cancel = threading.Event()
        with self.assertRaises(OperationCancelled):
            catalog.snapshot(self.repo, self.src, "a", cancel=cancel,
                             _before_commit=lambda *args: cancel.set())
        self.assert_rolled_back()

    def test_unsupported_directory_sync_keeps_file_sync_and_verification(self):
        self.fill(4, 4)
        with patch.object(store, "sync_directory", side_effect=OSError(errno.ENOTSUP, "directory")), \
                patch.object(os, "fsync", wraps=os.fsync) as sync:
            result = catalog.snapshot(self.repo, self.src, "a")
            self.assertEqual(result["files"], 4)
            self.assertGreaterEqual(sync.call_count, 4)
            with catalog.catalog(self.repo) as db:
                report = restore(db, self.repo, "a", self.src.parent / "out")
            self.assertEqual(report["verified"], 4)
            self.assertGreaterEqual(sync.call_count, 8)


if __name__ == "__main__":
    unittest.main()
