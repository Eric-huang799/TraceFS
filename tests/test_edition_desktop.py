import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tracefs import edition
from tracefs.workbench import Session
from winbuild import release_editions


class DesktopEditionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.app = Session(root.name, assets=Path(root.name) / "samples")
        self.app.visual_test = True

    def machine(self, name):
        caps = edition.policy(name, dict(ram_mib=32768, cpu_count=24, vram_mib=16384, cuda_mib=16384))
        return patch.object(edition, "current", return_value=caps)

    def test_basic_skips_visual_workers(self):
        with self.machine("Locrian"):
            self.assertFalse(self.app.edition()["visual"])
            self.assertEqual(self.app.visual("testRoot"), "")
            for action in ("status", "search", "setup"):
                with self.assertRaises(ValueError):
                    self.app.visual(action)
            with self.assertRaisesRegex(ValueError, "文字识别"):
                self.app.documentsAsync("V1", "example", ocr=True)
            with self.assertRaisesRegex(ValueError, "关闭"):
                self.app.ai("index")
            self.assertEqual(self.app.ai("release"), {"status": "released"})
            self.assertIsNone(self.app.visual_session)
            self.assertIsNone(self.app.provider)
            self.assertIsNone(self.app.task)

    def test_cpu_cannot_start_a_download(self):
        with self.machine("Dorian"):
            self.assertTrue(self.app.edition()["visual"])
            with self.assertRaisesRegex(ValueError, "关闭模型下载"):
                self.app.visual("setup")
            self.assertIsNone(self.app.visual_session)
            self.assertFalse(list(self.app.home.iterdir()))

    def test_installer_names(self):
        names = release_editions.NAMES
        self.assertEqual(set(names), {"Auto", *edition.DESKTOP, *edition.AGENT})
        self.assertEqual(len({release_editions.filename(n).lower() for n in names}), 9)
        with self.assertRaises(ValueError):
            release_editions.filename("Unlisted")
