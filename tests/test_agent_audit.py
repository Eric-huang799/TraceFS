"""Scoped archive auditing over recorded metadata only."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tracefs import catalog, lineage, record
from tracefs.agent import AgentScope


def digest(value):
    return hashlib.sha256(value).hexdigest()


class AgentAuditTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.repo = self.root / "repo"
        self.src = self.root / "private"
        self.src.mkdir()
        (self.src / "input.csv").write_bytes(b"PRIVATE-FILE-CONTENT")
        (self.src / "script.py").write_bytes(b"pass")
        (self.src / "output.png").write_bytes(b"image")
        catalog.snapshot(self.repo, self.src, "A")
        (self.src / "input.csv").write_bytes(b"changed")
        (self.src / "output.png").rename(self.src / "moved.png")
        catalog.snapshot(self.repo, self.src, "B")
        catalog.snapshot(self.repo, self.src, "C", env="other")
        with catalog.catalog(self.repo) as db:
            record.record(db, "A", "ok", "script.py", ["input.csv"], [], ["output.png"])
            record.record(db, "A", "failure", "script.py", ["input.csv"], [],
                          ["output.png"], status="failed")
        self.scope = AgentScope(repo=self.repo)
        self.addCleanup(self.scope.close)

    def check_private(self, data):
        payload = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("PRIVATE-FILE-CONTENT", payload)
        self.assertNotIn("private", payload)
        self.assertNotIn(self.root.name, payload)
        self.assertNotIn('"root"', payload)

    def test_diff_and_timeline_do_not_consult_live_files(self):
        (self.src / "input.csv").unlink()
        with patch("tracefs.store.sha256", side_effect=AssertionError("unexpected file read")):
            changes = self.scope.compare_snapshots("A", "B", "moved")
            data = self.scope.file_history("A", "input.csv", limit=1)
        self.check_private(changes)
        self.check_private(data)
        self.assertEqual(changes["summary"]["modified"], 1)
        self.assertEqual(changes["total"], 1)
        self.assertEqual(changes["items"][0]["old_path"], "output.png")
        self.assertEqual(changes["items"][0]["path"], "moved.png")
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["items"][0]["label"], "B")
        older = self.scope.file_history("A", "input.csv", offset=data["next_offset"])
        self.assertEqual(older["items"][0]["label"], "A")
        self.assertIsNone(older["next_offset"])

    def test_digests_only_successful_edges_both_directions(self):
        start = digest(b"image")
        first = self.scope.get_lineage(start.upper(), limit=1)
        second = self.scope.get_lineage(start, limit=1, offset=first["next_offset"])
        self.assertEqual(first["total"], 2)
        self.assertIsNone(second["next_offset"])
        edges = first["items"] + second["items"]
        self.assertEqual({r["source_role"] for r in edges}, {"script", "input"})
        self.assertEqual({r["run"] for r in edges}, {"ok"})
        self.assertEqual({r["evidence"] for r in edges}, {"manual"})
        self.check_private(edges)
        child = self.scope.get_lineage(digest(b"PRIVATE-FILE-CONTENT"), "downstream")
        self.assertEqual(child["items"], [r for r in edges if r["source_role"] == "input"])
        self.assertEqual(self.scope.get_lineage(digest(b"unrelated"))["total"], 0)

    def test_clipped_payload_keeps_continuation_offset(self):
        one = self.scope.get_lineage(digest(b"image"), limit=1)
        budget = len(json.dumps(one["items"], ensure_ascii=False))
        with patch("tracefs.agent.CHARACTER_LIMIT", budget):
            clipped = self.scope.get_lineage(digest(b"image"))
        self.assertEqual(one, clipped)
        self.assertEqual(clipped["next_offset"], 1)

    def test_scope_and_invalid_arguments(self):
        folder = AgentScope(folder=self.src)
        self.addCleanup(folder.close)
        for call, args in ((folder.compare_snapshots, ("A", "B")),
                           (folder.file_history, ("A", "input.csv")),
                           (folder.get_lineage, (digest(b"image"),))):
            with self.assertRaisesRegex(ValueError, "未授权"):
                call(*args)
        for path in ("../other", "dir\\..\\file", r"C:\file", "/file", r"\\server\file"):
            with self.assertRaises(ValueError):
                self.scope.file_history("A", path)
        with self.assertRaises(ValueError):
            self.scope.get_lineage(str(self.src / "input.csv"))
        with self.assertRaises(ValueError):
            self.scope.get_lineage(digest(b"image"), direction="invalid")
        with self.assertRaises(ValueError):
            self.scope.compare_snapshots("A", "B", limit=51)
        with self.assertRaises(ValueError):
            self.scope.file_history("A", "input.csv", offset=-1)

    def test_neighbor_pages_match_existing_graph_and_preserve_transaction(self):
        with catalog.catalog(self.repo) as db:
            record.record(db, "B", "second", "script.py", [], ["input.csv"], ["moved.png"])
            expected = lineage.edges(db)
            found = lineage.neighbors(db, digest(b"image"))
            self.assertTrue(db.in_transaction)
            self.assertEqual([{k: v for k, v in row.items() if k != "evidence"}
                              for row in found["items"]], expected)
            self.assertEqual(found["total"], 4)
            db.rollback()
            self.assertEqual(lineage.neighbors(db, digest(b"image"))["total"], 2)
            self.assertFalse(db.in_transaction)

    def test_absolute_record_path_in_catalog_not_returned(self):
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE runs SET run=? WHERE run='ok'", (str(self.src),))
        with self.assertRaises(ValueError) as problem:
            self.scope.get_lineage(digest(b"image"))
        self.assertNotIn(str(self.src), str(problem.exception))

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP SDK not installed")
    def test_tool_registration_tracks_scope(self):
        from tracefs.mcp_server import create_server
        folder = AgentScope(folder=self.src)
        self.addCleanup(folder.close)
        names = {"tracefs_compare_snapshots", "tracefs_file_history", "tracefs_get_lineage"}
        denied = create_server(folder)
        allowed = create_server(self.scope)
        for name in names:
            self.assertIsNone(denied._tool_manager.get_tool(name))
            tool = allowed._tool_manager.get_tool(name)
            self.assertTrue(tool.annotations.readOnlyHint)
            self.assertFalse(tool.annotations.destructiveHint)
        self.assertIsNone(allowed._tool_manager.get_tool("tracefs_snapshot_create"))
