"""Windows distribution contracts, also runnable without PyInstaller."""
from pathlib import Path
from unittest.mock import patch

from .test_archive import Workspace


class BundledCase(Workspace):
    def test_demo_retries_only_transient_access_errors(self):
        from tracefs import bundled
        staged, target = self.base/"staged", self.base/"new-demo"
        staged.mkdir()
        with patch.object(Path, "rename", side_effect=[PermissionError(), target]) as move, \
                patch("time.sleep") as delay:
            bundled._publish_sample(staged, target)
            self.assertEqual(move.call_count, 2)
            delay.assert_called_once()
        with patch.object(Path, "rename", side_effect=PermissionError()) as move, \
                patch("time.sleep"):
            with self.assertRaises(PermissionError):
                bundled._publish_sample(staged, target)
            self.assertEqual(move.call_count, 6)

    def test_demo_retry_preserves_a_new_destination(self):
        from tracefs import bundled
        staged, target = self.base/"staged", self.base/"new-demo"
        staged.mkdir()
        with patch.object(Path, "rename", side_effect=PermissionError()) as move, \
                patch("time.sleep", side_effect=lambda _: target.mkdir()):
            with self.assertRaises(FileExistsError):
                bundled._publish_sample(staged, target)
            move.assert_called_once()
        self.assertTrue(staged.is_dir() and target.is_dir())

    def test_default_library_is_durable_and_separate_from_samples(self):
        from tracefs.bundled import profile, default_library
        with patch.dict("os.environ", LOCALAPPDATA=str(self.base)):
            home = profile()
        self.assertEqual(home, self.base / "TraceFS")
        sample = home / "work" / "desktop-demo" / ".tracefs"
        self.assertEqual(default_library(home, sample), home/".tracefs")
        self.assertEqual(default_library(home, self.repo), self.repo)
        self.assertEqual(default_library(home, None), home/".tracefs")

    def test_embedded_demo_no_interpreter_retains_two_origins(self):
        from tracefs import bundled, ui_model
        resources=self.base/"samples"
        for label, png in (("V1",b"one"),("V2",b"two")):
            src = resources/label
            src.mkdir(parents=True)
            for name, data in self.v1.items():
                (src/name).write_bytes(png if name=="loss.png" else data)
        home=self.base/"用户 数据"
        with patch("subprocess.run",side_effect=AssertionError("spawned interpreter")):
            repo=bundled.prepare(home, resources)
            self.assertEqual(bundled.prepare(home, resources), repo)
        self.assertEqual(repo,home/".tracefs")
        restored = home/"restored"/"loss.png"
        self.assertEqual(restored.read_bytes(),b"one")
        rows=ui_model.lookup(repo,"loss ext:png")["rows"]
        self.assertEqual({r["label"] for r in rows},{"V1","V2","W1"})
        hit=ui_model.lookup(repo,str(restored))["hit"]
        self.assertEqual([r["run"] for r in hit["runs"]],["L07","W02"])

    def test_missing_assets_do_not_publish_or_overwrite(self):
        from tracefs.bundled import prepare
        folder=self.base/"sample"
        (folder/"restored").mkdir(parents=True)
        keep=folder/"restored"/"loss.png"
        keep.write_bytes(b"custom")
        with self.assertRaises((OSError,ValueError)):
            prepare(folder,self.base/"missing")
        self.assertFalse((folder/".tracefs"/"catalog.sqlite3").exists())
        self.assertEqual(keep.read_bytes(),b"custom")
