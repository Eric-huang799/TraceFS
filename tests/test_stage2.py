import subprocess
import sys

from .test_archive import Workspace, PROJECT, digest


class ReviewCase(Workspace):
    def test_verified_object_only_supports_selected_recovery_in_mixed_snapshot(self):
        (self.src / "large").write_bytes(b"x" * (1024**2 + 1))
        docs = self.src / "docs"
        docs.mkdir()
        notes = docs / "notes.txt"
        notes.write_bytes(b"keep")
        self.snap("M", "--max-mib", "1")
        notes.unlink()
        p = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8", "-m", "tracefs",
                            "--repo", self.repo, "trace", digest(b"keep")],
                           capture_output=True, encoding="utf-8", cwd=PROJECT, check=True)
        self.assertIn("整份快照", p.stdout)
        self.assertIn("预检", p.stdout)
        out = self.base / "out"
        cmd = ("restore", "M", "--to", out)
        self.assertEqual(self.cli(*cmd, code=1)["issues"][0]["problem"], "index_only")
        for bad in ("large", "../notes.txt", "notes.txt", ""):
            self.cli(*cmd, "--file", bad, code=1)
        plan = self.cli(*cmd, "--file", "docs/notes.txt", "--dry-run")
        self.assertEqual(plan["paths"], ["docs/notes.txt"])
        self.assertFalse(out.exists())
        self.assertEqual(self.cli(*cmd, "--file", "docs/notes.txt")["verified"], 1)
        self.assertEqual([p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()],
                         ["docs/notes.txt"])
        self.assertEqual((out / "docs/notes.txt").read_bytes(), b"keep")
