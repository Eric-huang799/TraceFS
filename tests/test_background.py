"""Isolation of session-independent background tasks and retention."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from tracefs import catalog, background
from tracefs.protection import protect_once


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)/"profile"
        self.repo=Path(tmp.name)/"archive"
        self.src=Path(tmp.name)/"source"
        self.src.mkdir()
        (self.src/"file.txt").write_text("zero")
        catalog.snapshot(self.repo,self.src,"manual")

    def wait(self, condition):
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            state=background.status(self.home)
            if condition(state):
                return state
            time.sleep(.08)
        self.fail(str(state))

    def test_status_retries_transient_read_during_replace(self):
        path = self.home / "protection-v1" / "state.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"active": false}', encoding="utf8")
        with patch.object(Path, "read_text", side_effect=[
                PermissionError("sharing violation"), '{"active": false, "cycles": 2}'
        ]) as read, patch.object(background.time, "sleep") as delay:
            self.assertEqual(background.status(self.home)["cycles"], 2)
            self.assertEqual(read.call_count, 2)
            delay.assert_called_once()

    def test_status_keeps_permanent_read_errors_visible(self):
        path = self.home / "protection-v1" / "state.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"active": false}', encoding="utf8")
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")) as read, \
                patch.object(background.time, "sleep") as delay:
            with self.assertRaises(PermissionError):
                background.status(self.home)
            self.assertEqual(read.call_count, 6)
            self.assertEqual(delay.call_count, 5)
        path.write_text("[]", encoding="utf8")
        with patch.object(background.time, "sleep") as delay:
            with self.assertRaises(ValueError):
                background.status(self.home)
            delay.assert_not_called()

    def test_separate_worker_and_stale_stop(self):
        (self.src/"file.txt").write_text("modified")
        job=background.start(self.home,self.repo,self.src,120)
        try:
            state=self.wait(lambda s:s.get("cycles",0)>=1)
            self.assertTrue(state["background"] and state["changed"] and state["active"])
            self.assertIn(state["label"],self.labels())
            with self.assertRaises(ValueError):
                background.start(self.home,self.repo,self.src,1)
            with self.assertRaises(ValueError):
                background.stop(self.home,"stale")
            self.assertTrue(background.status(self.home)["active"])
        finally:
            background.stop(self.home,job["worker"])
            self.wait(lambda s:not s["active"])
        self.assertFalse(background.status(self.home)["error"])

    def change(self, value, keep=2, **options):
        (self.src/"file.txt").write_text(value)
        return protect_once(self.repo,self.src,keep=keep,**options)

    def labels(self):
        with catalog.catalog(self.repo) as db:
            return [r["label"] for r in catalog.snapshots(db)["snapshots"]]

    def test_only_enrolled_versions_expire(self):
        permanent=self.change("never",0)["label"]
        pinned=self.change("one")["label"]
        with catalog.catalog(self.repo) as db:
            catalog.rename_snapshot(db,pinned,"pin")
        old=self.change("two")["label"]
        a=self.change("three")
        b=self.change("four")
        self.assertEqual(b["pruned"],1)
        self.assertNotIn(old,self.labels())
        self.assertEqual(self.labels(),["manual",permanent,"pin",a["label"],b["label"]])
        self.assertFalse(self.change("four",1)["pruned"])
        self.assertFalse(self.change("only digest",1,max_mib=0)["pruned"])
        self.assertIn(b["label"],self.labels())

    def test_hash_only_shared_bytes_empty_and_replaced_source_cannot_expire_history(self):
        other=self.src/"unique.txt"
        other.write_text("preserve")
        original=self.change("same",keep=1)
        other.unlink()
        self.assertFalse(self.change("same",keep=1,max_mib=0)["pruned"])
        (self.src/"file.txt").unlink()
        self.assertFalse(protect_once(self.repo,self.src,keep=1)["pruned"])
        self.src.rename(self.src.with_name("retired"))
        self.src.mkdir()
        self.assertFalse(self.change("different source",keep=1)["pruned"])
        self.assertIn(original["label"], self.labels())

    def test_delete_preview_does_not_touch_staging_files(self):
        reserved=self.repo/".tracefs-object-test"
        reserved.write_text("test")
        catalog.delete_snapshot(self.repo,"manual",dry_run=True)
        self.assertTrue(reserved.is_file())

    def test_reregistration_and_failed_capture_preserve_history(self):
        registered=self.change("one",1)
        with catalog.catalog(self.repo) as db:
            sid=catalog.by_label(db,registered["label"])["id"]
            db.execute("INSERT INTO runs(snapshot,environment,run,status) VALUES(?,'local','trial','success')",(sid,))
        self.change("two",1)
        original=self.labels()
        with patch("tracefs.store.capture",side_effect=OSError("unreadable")):
            with self.assertRaises(OSError):
                self.change("three",1)
        self.assertEqual(original,self.labels())
        self.assertIn(registered["label"],original)
        for bad in (False, -1, 10001, 3.5):
            with self.assertRaises(ValueError):
                self.change("three",bad)

    def test_refuse_profile_inside_source(self):
        with self.assertRaises(ValueError):
            background.start(self.src,self.repo,self.src,1)
        self.assertFalse((self.src/"protection-v1").exists())

    def test_no_stale_cleanup_when_label_changes(self):
        old=self.change("one",1)
        delete=catalog.delete_snapshot
        def replace(repo,label,**kwargs):
            with catalog.catalog(repo) as db:
                catalog.rename_snapshot(db,label,"pinned")
                db.commit()
                catalog.rename_snapshot(db,"manual",label)
            return delete(repo,label,**kwargs)
        with patch("tracefs.catalog.delete_snapshot",side_effect=replace):
            with self.assertRaisesRegex(ValueError,"变化"):
                self.change("two",1)
        self.assertIn(old["label"],self.labels())
        self.assertIn("pinned",self.labels())
