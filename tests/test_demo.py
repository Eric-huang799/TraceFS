"""Run the demonstration without relying on an existing machine or archive."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from .test_archive import PROJECT


class DemoCase(unittest.TestCase):
    def test_demo_leaves_a_reusable_archive_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "课堂 演示"
            cmd = [sys.executable, "-B", "-S", "-X", "utf8", "demo.py", "--dir", dest]
            def run():
                return subprocess.run(cmd, cwd=PROJECT, capture_output=True,
                                      encoding="utf-8", timeout=45)
            p = run()
            self.assertEqual(p.returncode, 0, p.stderr)
            segment = p.stdout.split("\n3  ")[1].split("\n4  ")[0]
            old = (dest / "restored" / "loss.png").read_bytes()
            new = (dest / "demo" / "loss.png").read_bytes()
            self.assertRegex(segment, "SHA-256 +"+hashlib.sha256(old).hexdigest()+r"\s+归档[^\n]*\s+V1 ")
            self.assertRegex(segment, "SHA-256 +"+hashlib.sha256(new).hexdigest()+r"\s+归档[^\n]*\s+V2 ")
            self.assertTrue(old.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertNotEqual(old, (dest / "demo" / "loss.png").read_bytes())
            self.assertEqual(old, (dest / "peer" / "loss.png").read_bytes())
            self.assertFalse((dest / "inbox" / "report.png").exists())
            self.assertTrue((dest / ".tracefs" / "catalog.sqlite3").is_file())
            sentinel = dest / "restored" / "scores.csv"
            sentinel.write_bytes(b"mine")
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual(sentinel.read_bytes(), b"mine")
