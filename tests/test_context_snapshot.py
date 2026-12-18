"""Shared quick-snapshot naming, service and explicit Agent write permission."""
from datetime import datetime
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from tracefs import catalog, snapshot_service, store
from tracefs.agent import AgentScope
from tracefs.snapshot_naming import auto_label, unique_label


class ContextSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / "loss-curves"
        self.source.mkdir()
        (self.source / "a.txt").write_text("a", encoding="utf8")
        (self.source / "b.txt").write_text("b", encoding="utf8")
        self.repo = self.base / "library"

    def test_auto_label_is_readable_and_sanitized(self):
        self.assertEqual(auto_label("loss:curves", datetime(2026, 12, 18, 8, 15, 30)),
                         "loss-curves-20261218-081530")
        self.assertEqual(auto_label("  ", datetime(2026, 1, 2, 3, 4, 5)),
                         "snapshot-20260102-030405")
        self.assertEqual(auto_label("a" * 200, datetime(2026, 1, 2, 3, 4, 5))[:44],
                         "a" * 44)

    def test_unique_label_adds_suffix(self):
        with catalog.catalog(self.repo, create=True):
            pass
        catalog.publish(self.repo, str(self.source), "base", "local",
                        ((name, *store.capture(self.repo, self.source / name, 64 * 1024 * 1024),)
                         for name in ("a.txt", "b.txt")))
        with catalog.catalog(self.repo) as db:
            self.assertEqual(unique_label(db, "base"), "base-2")

    def test_saved_library_requires_a_catalog(self):
        home = self.base / "profile"
        home.mkdir()
        saved = self.base / "moved-library"
        saved.mkdir()
        (home / "desktop-library.txt").write_text(str(saved), encoding="utf8")
        with patch.dict(os.environ, {"TRACEFS_REPO": ""}):
            self.assertEqual(snapshot_service.resolve_library(home), home / ".tracefs")
            with catalog.catalog(saved, create=True):
                pass
            self.assertEqual(snapshot_service.resolve_library(home), saved)

    def test_service_creates_snapshot_and_skipped_sample(self):
        result = snapshot_service.create_snapshot(self.source, self.repo, "S1")
        self.assertEqual(result["label"], "S1")
        self.assertEqual(result["files"], 2)
        self.assertEqual(result["repo"], str(self.repo.resolve()))
        self.assertEqual(result["source"], str(self.source.resolve()))
        self.assertEqual(result["skipped_sample"], [])

    def test_service_rejects_library_inside_source(self):
        repo = self.source / ".tracefs"
        with self.assertRaisesRegex(ValueError, "相互包含"):
            snapshot_service.create_snapshot(self.source, repo, "S1")

    def test_agent_snapshot_requires_explicit_permission(self):
        with catalog.catalog(self.repo, create=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 0)
        scope = AgentScope(folder=self.source, repo=self.repo)
        self.addCleanup(scope.close)
        with self.assertRaisesRegex(ValueError, "未授权建立快照"):
            scope.snapshot()
        allowed = AgentScope(folder=self.source, repo=self.repo, allow_snapshot=True)
        self.addCleanup(allowed.close)
        result = allowed.snapshot("S1")
        self.assertEqual(result["files"], 2)
        self.assertNotIn("root", result)
