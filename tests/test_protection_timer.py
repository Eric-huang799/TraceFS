"""The desktop timer runs only while requested and pins its source and library."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tracefs import catalog
from tracefs.ops import OperationCancelled
from tracefs.protection_timer import ProtectionTimer


class TimerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo, self.source = self.root / "archive", self.root / "source"
        self.source.mkdir()
        self.file = self.source / "a.txt"
        self.file.write_text("a")
        with catalog.catalog(self.repo, create=True):
            pass

    def timer(self, minutes=2, max_mib=64):
        timer = ProtectionTimer(self.repo, self.source, minutes, max_mib)
        self.addCleanup(timer.close)
        return timer

    def wait(self, timer, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = timer.status()
            if condition(state):
                return state
            time.sleep(0.01)
        self.fail(f"Unexpected timer state: {timer.status()}")

    def labels(self):
        with catalog.catalog(self.repo) as db:
            return [s["label"] for s in catalog.snapshots(db)["snapshots"]]

    def test_only_runs_after_explicit_start_and_wakes_on_close(self):
        timer = self.timer(1440, 0)
        self.assertFalse(timer.status()["active"])
        self.assertEqual(self.labels(), [])
        self.assertTrue(timer.start()["active"])
        with self.assertRaises(ValueError):
            timer.start()
        first = self.wait(timer, lambda s: s["cycles"] == 1)
        self.assertTrue(first["active"] and first["changed"])
        self.assertFalse(first["busy"])
        self.assertEqual(first["index_only"], 1)
        self.assertEqual(self.labels(), [first["label"]])
        timer.close()
        self.assertFalse(timer.status()["active"])
        self.assertFalse(timer.status()["error"])
        with self.assertRaises(ValueError):
            timer.start()

    def test_interval_starts_after_success_no_overlap_no_unchanged_snapshot(self):
        timer = self.timer(3)
        waits = []

        def wait(seconds):
            waits.append((seconds, timer.status()["cycles"], timer.status()["busy"]))
            if len(waits) == 2:
                self.file.write_text("b")
            return len(waits) == 3

        with patch.object(timer._cancel, "wait", side_effect=wait):
            timer.start()
            result = self.wait(timer, lambda s: not s["active"])
        self.assertFalse(result["error"])
        self.assertEqual(waits, [(180, 1, False), (180, 2, False), (180, 3, False)])
        self.assertEqual(len(self.labels()), 2)

    def test_stop_requests_cancel_and_close_waits_for_exit(self):
        entered = threading.Event()
        released = threading.Event()

        def slow(*args, cancel, **kwargs):
            entered.set()
            if cancel.wait(3):
                released.set()
            raise OperationCancelled()

        timer = self.timer()
        with patch("tracefs.protection_timer.protect_once", side_effect=slow):
            timer.start()
            self.assertTrue(entered.wait(3))
            timer.stop()
            timer.close()
        self.assertTrue(released.is_set())
        self.assertFalse(timer.status()["active"])
        self.assertFalse(timer.status()["error"])
        self.assertEqual(self.labels(), [])

    def test_invalid_options_and_uninitialized_library(self):
        for minutes in (0, 1441, 2.5, True, "2"):
            with self.assertRaises(ValueError):
                self.timer(minutes)
        for size in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                self.timer(1, size)
        other = self.root / "other"
        with self.assertRaises(ValueError):
            ProtectionTimer(other, self.source, 1)
        self.assertFalse(other.exists())

    def test_replaced_directory_between_passes_stops_without_archiving_it(self):
        timer = self.timer()

        def replace(_):
            self.source.rename(self.root / "previous")
            self.source.mkdir()
            self.file.write_bytes(b"private")
            return False

        with patch.object(timer._cancel, "wait", side_effect=replace):
            timer.start()
            result = self.wait(timer, lambda s: not s["active"])
        self.assertIn("替换", result["error"])
        self.assertEqual(result["cycles"], 1)
        self.assertEqual(len(self.labels()), 1)

    def test_new_database_or_changed_library_id_does_not_receive_snapshots(self):
        timer = self.timer()
        (self.repo / "catalog.sqlite3").rename(self.repo / "old.db")
        with catalog.catalog(self.repo, create=True):
            pass
        timer.start()
        result = self.wait(timer, lambda s: not s["active"])
        self.assertIn("替换", result["error"])
        self.assertEqual(self.labels(), [])
        timer = self.timer()
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE library_info SET identity='other'")
        timer.start()
        result = self.wait(timer, lambda s: not s["active"])
        self.assertIn("标识", result["error"])
        self.assertEqual(self.labels(), [])

    def test_error_stops_and_is_reported(self):
        timer = self.timer()
        with patch("tracefs.protection_timer.protect_once", side_effect=PermissionError("denied")):
            timer.start()
            state = self.wait(timer, lambda s: not s["active"])
        self.assertEqual(state["error"], "denied")
        self.assertFalse(state["busy"])
        self.assertEqual(self.labels(), [])
