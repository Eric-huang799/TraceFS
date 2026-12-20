"""Read-only file history, snapshot deltas and incomplete manifest handling."""
import json

from tracefs import catalog
from tracefs.history import compare_snapshots, file_history
from .test_archive import Workspace, digest


class HistoryCase(Workspace):
    def publish(self, label, files, *, skipped=(), env="local", root=None):
        rows = [(path, digest(data), len(data), False) for path, data in files.items()]
        catalog.publish(self.repo, root or self.src, label, env, rows,
                        skipped=[(path, "private detail") for path in skipped])

    def test_snapshot_changes_are_ordered_and_pageable(self):
        catalog.snapshot(self.repo, self.src, "V1")
        (self.src / "loss.png").rename(self.src / "曲线.png")
        (self.src / "scores.csv").write_bytes(b"43")
        (self.src / "added.txt").touch()
        catalog.snapshot(self.repo, self.src, "V2")
        with catalog.catalog(self.repo) as db:
            db.execute("PRAGMA query_only=ON")
            first = compare_snapshots(db, "V1", "V2", limit=2)
            last = compare_snapshots(db, "V1", "V2", offset=first["next_offset"], limit=2)
            moved = compare_snapshots(db, "V1", "V2", kind="moved")
            reverse = compare_snapshots(db, "V2", "V1")
            same = compare_snapshots(db, "V1", "V1")
            self.assertFalse(db.in_transaction)
        self.assertEqual(first["summary"], dict(added=1, removed=0, modified=1, moved=1, unchanged=1))
        self.assertEqual(first["total"], 3)
        self.assertTrue(first["same_source"] and first["complete"])
        self.assertIsNone(last["next_offset"])
        self.assertEqual([r["path"] for r in first["rows"]+last["rows"]],
                         ["added.txt", "scores.csv", "曲线.png"])
        self.assertEqual(first["rows"][0]["before_sha256"], "")
        self.assertEqual(first["rows"][1]["after_sha256"], digest(b"43"))
        self.assertEqual(moved["summary"], first["summary"])
        self.assertEqual(moved["total"], 1)
        self.assertEqual(moved["rows"], [dict(kind="moved", path="曲线.png", old_path="loss.png",
                                              before_sha256=digest(b"old"), after_sha256=digest(b"old"))])
        self.assertEqual(reverse["summary"]["removed"], 1)
        self.assertEqual(reverse["rows"][0]["after_sha256"], "")
        self.assertEqual((same["total"], same["summary"]["unchanged"]), (0, 3))
        self.assertNotIn(str(self.src), str(first))

    def test_duplicate_content_in_either_snapshot_never_implies_a_move(self):
        self.publish("A", {"old": b"1", "copy": b"1", "a": b"2", "b": b"2", "c": b"3"})
        self.publish("B", {"new": b"1", "copy": b"1", "d": b"2", "e": b"3", "f": b"3"})
        with catalog.catalog(self.repo) as db:
            data = compare_snapshots(db, "A", "B")
        self.assertEqual(data["summary"], dict(added=4, removed=4, unchanged=1, modified=0, moved=0))

    def test_skipped_files_and_subtrees_cannot_imply_deletion_or_move(self):
        self.publish("A", {"data/1": b"a", "data/sub/2": b"b", "data2/x": b"c",
                           "old": b"d"}, skipped=["unseen"])
        self.publish("B", {"new": b"a", "unseen": b"d"}, skipped=["data"])
        with catalog.catalog(self.repo) as db:
            data = compare_snapshots(db, "A", "B")
        self.assertFalse(data["complete"])
        self.assertEqual((data["before_skipped"], data["after_skipped"], data["uncertain"]), (1, 1, 3))
        self.assertTrue(data["warnings"])
        self.assertNotIn("private detail", json.dumps(data))
        self.assertEqual(data["summary"], dict(added=1, removed=2, modified=0, moved=0, unchanged=0))
        self.assertEqual([(r["kind"], r["path"]) for r in data["rows"]],
                         [("removed", "data2/x"), ("added", "new"), ("removed", "old")])

    def test_failed_root_scan_and_legacy_library(self):
        self.publish("A", {"file": b"content"})
        self.publish("B", {}, skipped=["."])
        with catalog.catalog(self.repo) as db:
            result = compare_snapshots(db, "A", "B")
            self.assertEqual((result["total"], result["uncertain"]), (0, 1))
            db.execute("DROP TABLE skipped")
            legacy = compare_snapshots(db, "A", "B")
            self.assertEqual(legacy["summary"]["removed"], 1)

    def test_cross_source_comparisons_do_not_infer_moves(self):
        self.publish("A", {"old": b"x"})
        self.publish("B", {"new": b"x"}, root=self.base / "other")
        with catalog.catalog(self.repo) as db:
            result = compare_snapshots(db, "A", "B")
        self.assertFalse(result["same_source"])
        self.assertTrue(result["warnings"])
        self.assertEqual([r["kind"] for r in result["rows"]], ["added", "removed"])

    def test_history_exact_source_path_and_latest_first_in_read_transaction(self):
        path = "子目录/test.txt"
        self.publish("A", {path: b"1"})
        self.publish("B", {path: b"2"})
        self.publish("C", {path: b"2"})
        self.publish("D", {path: b"3"}, env="other")
        self.publish("E", {path: b"4"}, root=self.base / "elsewhere")
        self.publish("F", {"sub/test.txt": b"2"})
        with catalog.catalog(self.repo) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            result = file_history(db, "A", "子目录\\test.txt", limit=2)
            last = file_history(db, "C", path, offset=result["next_offset"])
            self.assertTrue(db.in_transaction)
            self.assertEqual(file_history(db, "C", "missing")["total"], 0)
        self.assertEqual((result["path"], result["total"]), (path, 3))
        self.assertEqual([r["label"] for r in result["rows"]+last["rows"]], ["C", "B", "A"])
        self.assertEqual(last["rows"][0]["sha256"], digest(b"1"))
        self.assertFalse(last["rows"][0]["archived"])
        self.assertIsNone(last["next_offset"])
        self.assertNotIn("root", json.dumps(result))

    def test_history_shows_current_archive_availability_and_ignores_live_tree(self):
        catalog.snapshot(self.repo, self.src, "metadata", limit=-1)
        catalog.snapshot(self.repo, self.src, "archived")
        self.src.rename(self.base / "unavailable")
        with catalog.catalog(self.repo) as db:
            result = file_history(db, "metadata", "loss.png")
        self.assertEqual([r["archived"] for r in result["rows"]], [1, 1])

    def test_invalid_parameters_and_labels(self):
        self.publish("A", {})
        with catalog.catalog(self.repo) as db:
            for opts in (dict(limit=0), dict(limit=1001), dict(offset=-1), dict(limit=True),
                         dict(offset=1.2), dict(offset=2**63)):
                with self.assertRaises(ValueError):
                    compare_snapshots(db, "A", "A", **opts)
                with self.assertRaises(ValueError):
                    file_history(db, "A", "file", **opts)
            for path in ("", "../x", "/file", r"C:\temp", r"\\host\share", "x/./y", "x//y"):
                with self.assertRaises(ValueError):
                    file_history(db, "A", path)
            with self.assertRaises(ValueError):
                compare_snapshots(db, "A", "A", kind="typo")
            with self.assertRaises(ValueError):
                compare_snapshots(db, "A", "missing")
            with self.assertRaises(ValueError):
                file_history(db, "missing", "file")
            self.assertFalse(db.in_transaction)
