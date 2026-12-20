"""Maintenance lock, cancellation and background task tests."""
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tracefs import catalog, store
from tracefs.maintenance import maintenance
from tracefs.ops import OperationCancelled
from tracefs.restore import restore
from tracefs.workbench import Session

PROJECT = Path(__file__).resolve().parents[1]


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TaskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / "repo"
        self.src = self.base / "src"
        self.src.mkdir()
        write(self.src / "a.txt", b"A")
        write(self.src / "b.txt", b"B")

    def wait(self, condition, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def test_in_process_lock_blocks_other_maintenance(self):
        with maintenance(self.repo):
            with self.assertRaisesRegex(ValueError, "整理操作"):
                catalog.snapshot(self.repo, self.src, "S1")
            with self.assertRaisesRegex(ValueError, "整理操作"):
                catalog.gc(self.repo)
            with self.assertRaisesRegex(ValueError, "整理操作"):
                catalog.delete_snapshot(self.repo, "S1")
        self.assertEqual(catalog.snapshot(self.repo, self.src, "S1")["files"], 2)

    def test_cross_process_lock_is_rejected(self):
        marker = self.base / "locked"
        script = (
            "import time, pathlib\n"
            "from tracefs.maintenance import maintenance\n"
            f"with maintenance({str(self.repo)!r}):\n"
            f"    pathlib.Path({str(marker)!r}).write_text('1')\n"
            "    time.sleep(8)\n"
        )
        process = subprocess.Popen([sys.executable, "-B", "-c", script], cwd=PROJECT,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertTrue(self.wait(marker.exists, 6), "lock holder did not start")
            with self.assertRaisesRegex(ValueError, "整理操作"):
                catalog.snapshot(self.repo, self.src, "S1")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            for stream in (process.stdout, process.stderr):
                if stream:
                    stream.close()
        released = False
        for _ in range(60):
            try:
                catalog.snapshot(self.repo, self.src, "S1")
                released = True
                break
            except ValueError:
                time.sleep(0.05)
        self.assertTrue(released, "the file lock was not released")

    def test_snapshot_cancel_rolls_back_and_releases_lock(self):
        cancel = threading.Event()
        messages = []

        def progress(stage, message, done=0, total=0):
            messages.append((stage, done))
            if stage == "scan" and done >= 1:
                cancel.set()

        with self.assertRaises(OperationCancelled):
            catalog.snapshot(self.repo, self.src, "S1", progress=progress, cancel=cancel)
        self.assertTrue(any(done >= 1 for _, done in messages))
        with catalog.catalog(self.repo, create=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 0)
        self.assertFalse(store.object_path(self.repo, hashlib.sha256(b"A").hexdigest()).exists())
        self.assertEqual(catalog.snapshot(self.repo, self.src, "S1")["files"], 2)

    def test_async_create_completes_with_result(self):
        session = Session(self.base / "profile")
        session.createAsync(str(self.repo), str(self.src), "S1")
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual((state["kind"], state["error"]), ("create", ""))
        self.assertEqual(state["result"]["files"], 2)
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots WHERE label='S1'")
                             .fetchone()[0], 1)

    def test_async_task_can_be_cancelled_and_blocks_another(self):
        session = Session(self.base / "profile")

        def slow(repo, source, label, distro="", only_index=False, best_effort=False,
                 progress=None, cancel=None, max_mib=64):
            progress("scan", "已处理 1 个文件", 1, 0)
            if cancel.wait(5):
                raise OperationCancelled()
            return {"files": 1}

        with patch("tracefs.workbench.ui_model.snapshot", side_effect=slow):
            state = session.createAsync(str(self.repo), str(self.src), "S1")
            self.assertTrue(state["busy"])
            self.assertTrue(self.wait(lambda: "已处理" in session.taskStatus()["message"], 3))
            with self.assertRaisesRegex(ValueError, "已有整理任务"):
                session.createAsync(str(self.repo), str(self.src), "S2")
            session.cancelTask()
            self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"], 3))
            state = session.taskStatus()
        self.assertTrue(state["cancelled"])
        self.assertEqual(state["message"], "已取消")
        self.assertIsNone(state["result"])

    def test_delete_rejects_reassigned_label_after_preview(self):
        catalog.snapshot(self.repo, self.src, "S1")
        write(self.src / "a.txt", b"Z")
        catalog.snapshot(self.repo, self.src, "S2")
        session = Session(self.base / "profile")
        session.open(self.repo)
        token = session.snapshotInfo("S1", forDelete=True)["confirmation"]
        session.renameSnapshot("S1", "first")
        session.renameSnapshot("S2", "S1")
        session.deleteSnapshotAsync("S1", confirmation=token)
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        self.assertIn("重新确认", session.taskStatus()["error"])
        with catalog.catalog(self.repo) as db:
            self.assertEqual(catalog.by_label(db, "S1")["id"], 2)
            self.assertEqual(catalog.by_label(db, "first")["id"], 1)
        self.assertTrue(store.object_path(self.repo, hashlib.sha256(b"Z").hexdigest()).is_file())

    def test_delete_rejects_copied_library_and_missing_confirmation(self):
        import shutil
        catalog.snapshot(self.repo, self.src, "S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        token = session.snapshotInfo("S1", forDelete=True)["confirmation"]
        other = self.base / "copy"
        shutil.copytree(self.repo, other)
        session.open(other)
        for op in ("deleteSnapshot", "deleteSnapshotAsync"):
            request = dict(id=1, op=op, args={"label":"S1"})
            self.assertIn("确认", session.respond(json.dumps(request))["error"])
        with self.assertRaisesRegex(ValueError, "重新确认"):
            session.deleteSnapshot("S1", confirmation=token)
        self.assertEqual(session.snapshotInfo("S1")["files"], 2)

    def test_delete_rejects_reused_id_and_timestamp_with_different_content(self):
        catalog.snapshot(self.repo, self.src, "S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        preview = session.snapshotInfo("S1", forDelete=True)
        catalog.delete_snapshot(self.repo, "S1")
        write(self.src / "a.txt", b"Z")
        catalog.snapshot(self.repo, self.src, "S1")
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE snapshots SET created=?", (preview["created"],))
        with self.assertRaisesRegex(ValueError, "重新确认"):
            session.deleteSnapshot("S1", confirmation=preview["confirmation"])
        self.assertEqual(session.snapshotInfo("S1")["files"], 2)

    def test_async_delete_and_gc_tasks(self):
        catalog.snapshot(self.repo, self.src, "S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        token = session.snapshotInfo("S1", forDelete=True)["confirmation"]
        session.deleteSnapshotAsync("S1", confirmation=token)
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual(state["kind"], "delete")
        self.assertTrue(state["result"]["deleted"])
        self.assertEqual(state["result"]["freed"], 2)
        self.assertFalse(store.object_path(self.repo, hashlib.sha256(b"A").hexdigest()).exists())
        catalog.snapshot(self.repo, self.src, "S2")
        session.deleteSnapshotAsync("S2", keepObjects=True)
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        self.assertTrue(session.taskStatus()["result"]["deleted"])
        session.gcAsync()
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual(state["kind"], "gc")
        self.assertEqual(state["result"]["removed"], 2)

    def test_delete_cancel_during_object_removal_raises_partial(self):
        catalog.snapshot(self.repo, self.src, "S1")
        cancel = threading.Event()

        def progress(stage, message, done=0, total=0):
            if stage == "objects" and done >= 1:
                cancel.set()

        with self.assertRaises(OperationCancelled) as caught:
            catalog.delete_snapshot(self.repo, "S1", progress=progress, cancel=cancel)
        partial = caught.exception.partial
        self.assertFalse(partial["deleted"])
        self.assertTrue(partial["snapshot_removed"])
        self.assertTrue(partial["needs_gc"])
        self.assertTrue(partial["cancelled"])
        self.assertEqual(partial["objects"], 1)
        with catalog.catalog(self.repo) as db:
            self.assertFalse(db.execute("SELECT 1 FROM snapshots WHERE label='S1'").fetchone())

    def test_gc_cancel_during_object_removal_raises_partial(self):
        catalog.snapshot(self.repo, self.src, "S1")
        catalog.delete_snapshot(self.repo, "S1", keep_objects=True)
        cancel = threading.Event()

        def progress(stage, message, done=0, total=0):
            if stage == "objects" and done >= 1:
                cancel.set()

        with self.assertRaises(OperationCancelled) as caught:
            catalog.gc(self.repo, progress=progress, cancel=cancel)
        partial = caught.exception.partial
        self.assertTrue(partial["cancelled"])
        self.assertEqual(partial["removed"], 1)

    def test_async_restore_plan_and_apply(self):
        catalog.snapshot(self.repo, self.src, "S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        target = self.base / "restored"
        session.restorePlanAsync(None, str(target), True, "S1")
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual((state["kind"], state["error"]), ("restorePlan", ""))
        plan = state["result"]
        self.assertTrue(plan["token"])
        self.assertEqual(plan["count"], 2)
        session.restoreApplyAsync(plan["token"])
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual((state["kind"], state["error"]), ("restore", ""))
        self.assertEqual(state["result"]["verified"], 2)
        self.assertEqual((target / "a.txt").read_bytes(), b"A")

    def test_restore_cancel_during_verify_and_copy(self):
        catalog.snapshot(self.repo, self.src, "S1")
        target = self.base / "cancelled"

        def cancel_when(stage):
            cancel = threading.Event()
            seen = []

            def progress(phase, message, done=0, total=0):
                seen.append(phase)
                if phase == stage and done >= 1:
                    cancel.set()

            return cancel, seen, progress

        cancel, seen, progress = cancel_when("verify")
        with catalog.catalog(self.repo) as db:
            with self.assertRaises(OperationCancelled):
                restore(db, self.repo, "S1", target, progress=progress, cancel=cancel)
        self.assertFalse(target.exists())
        self.assertIn("verify", seen)

        cancel, seen, progress = cancel_when("restore")
        with catalog.catalog(self.repo) as db:
            with self.assertRaises(OperationCancelled):
                restore(db, self.repo, "S1", target, progress=progress, cancel=cancel)
        self.assertFalse(target.exists())
        self.assertIn("restore", seen)

    def test_drive_root_snapshot_can_restore_under_the_same_root(self):
        catalog.snapshot(self.repo, self.src, "S1")
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE snapshots SET root=? WHERE label='S1'",
                       (str(Path(self.base.anchor)),))
        target = self.base / "drive-restored"
        with catalog.catalog(self.repo) as db:
            result = restore(db, self.repo, "S1", target)
        self.assertEqual(result["verified"], 2)
        self.assertEqual((target / "a.txt").read_bytes(), b"A")

    def test_async_gc_preview(self):
        catalog.snapshot(self.repo, self.src, "S1")
        session = Session(self.base / "profile")
        session.open(self.repo)
        session.deleteSnapshotAsync("S1", keepObjects=True)
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        session.gcPreviewAsync()
        self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
        state = session.taskStatus()
        self.assertEqual((state["kind"], state["error"]), ("gcPreview", ""))
        self.assertEqual(state["result"]["objects"], 2)
        self.assertEqual(state["result"]["removed"], 0)

    def test_writer_does_not_block_readers(self):
        with catalog.catalog(self.repo, create=True) as writer:
            writer.execute("INSERT INTO snapshots(label,environment,root,created) "
                           "VALUES('W1','local','/tmp','2026-01-01T00:00:00+00:00')")
            with catalog.catalog(self.repo) as reader:
                self.assertEqual(reader.execute("SELECT count(*) FROM snapshots").fetchone()[0], 0)
        with catalog.catalog(self.repo) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM snapshots").fetchone()[0], 1)

    def test_wsl_snapshot_task_accepts_distro(self):
        session = Session(self.base / "profile")
        calls = []

        def fake(repo, source, label, distro="", only_index=False, best_effort=False,
                 progress=None, cancel=None, max_mib=64):
            calls.append((source, distro))
            return {"files": 1}

        with patch("tracefs.workbench.ui_model.snapshot", side_effect=fake):
            session.createAsync(str(self.repo), "/home/me/work", "W1", "Ubuntu")
            self.assertTrue(self.wait(lambda: not session.taskStatus()["busy"]))
            state = session.taskStatus()
        self.assertEqual(state["error"], "")
        self.assertEqual(calls, [("/home/me/work", "Ubuntu")])


if __name__ == "__main__":
    unittest.main()
