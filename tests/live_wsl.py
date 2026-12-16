"""Opt-in integration test. It launches the selected distribution."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from .test_archive import PROJECT


class UbuntuCase(unittest.TestCase):
    def test_real_cross_environment_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "联调"
            cmd = [sys.executable, "-B", "-S", "-X", "utf8", "demo_wsl.py",
                   "--distro", os.environ.get("TRACEFS_DISTRO", "Ubuntu-24.04"), "--dir", folder]
            p = subprocess.run(cmd, cwd=PROJECT, capture_output=True, timeout=180)
            self.assertEqual(p.returncode, 0, (p.stdout + p.stderr).decode("utf-8", "replace"))
            self.assertIn("联调通过", p.stdout.decode("utf-8"))
            self.assertEqual(p.stderr.decode("utf-8"), "")
            summary = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["candidates"], ["L07", "W02"])
            self.assertTrue(summary["verified_after_cleanup"])
            self.assertEqual(summary["restored"], 4)
            self.assertEqual((folder / "restored" / "loss.png").read_bytes(),
                             (folder / "windows" / "loss.png").read_bytes())
            self.assertFalse((folder / "inbox" / "report.png").exists())
