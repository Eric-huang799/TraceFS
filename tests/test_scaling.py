"""Validate content reuse against a same-size change with unchanged timestamps."""
import os
from .test_archive import Workspace, digest


class ReuseCase(Workspace):
    def test_small_objects_reuse_and_preserved_modification_time(self):
        path = self.src / "loss.png"
        old = path.stat()
        (self.src / "copy").write_bytes(b"old")
        first = self.snap("A")
        self.assertEqual((first.get("new_objects"), first.get("added_bytes")), (3, 15))
        second = self.snap("B")
        self.assertEqual((second["new_objects"], second["added_bytes"]), (0, 0))
        path.write_bytes(b"new")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        third = self.snap("C")
        self.assertEqual((third["new_objects"], third["added_bytes"]), (1, 3))
        self.assertEqual(self.cli("trace", digest(b"new"))["matches"][0]["label"], "C")

    def test_hashes_only_then_archive_and_large_block(self):
        (self.src / "big.dat").write_bytes(b"b" * (1024**2 + 7))
        self.assertEqual(self.snap("A", "--index-only").get("added_bytes"), 0)
        saved = self.snap("B")
        self.assertEqual(saved["new_objects"], 4)
        self.assertEqual(saved["added_bytes"], sum(map(len, self.v1.values())) + 1024**2 + 7)
        self.assertEqual(self.snap("C")["new_objects"], 0)
