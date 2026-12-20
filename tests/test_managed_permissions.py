"""Managed and explicit scopes use independent, temporary test profiles."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tracefs import catalog, mcp_setup
from tracefs.agent import AgentScope


class ManagedPermissionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "TraceFS"
        self.src = root / "source"
        self.src.mkdir()
        (self.src / "file.txt").write_text("test", encoding="utf8")
        self.repo = root / "repo"
        catalog.snapshot(self.repo, self.src, "initial")
        self.exe = root / "TraceFS-Agent.exe"
        self.exe.write_bytes(b"test marker")
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.object(mcp_setup, "agent_exe", return_value=self.exe))

    def grant(self, **kwargs):
        self.state = mcp_setup.save(self.home, enabled=True, folder=str(self.src),
                                    repo=str(self.repo), **kwargs)
        self.path = self.state["skill_state"]
        self.grant_id = json.loads(self.state["config"])["mcpServers"]["tracefs"]["args"][1]
        scope = AgentScope(home=self.home, managed=self.grant_id)
        self.addCleanup(scope.close)
        return scope

    def revoke(self, target):
        return mcp_setup.handle(self.home, "revoke", skill_state=self.path, target=target)

    def test_revoke_snapshot_keeps_existing_queries_and_denies_restart_write(self):
        scope = self.grant(snapshot=True)
        scope.snapshot("allowed")
        state = self.revoke("snapshot")
        self.assertTrue(state["enabled"])
        self.assertFalse(state["scopes"]["snapshot"])
        self.assertNotIn("tracefs_snapshot_create", state["prompt"])
        with self.assertRaisesRegex(ValueError, "撤销"):
            scope.snapshot("blocked")
        self.assertEqual(scope.archive("file.txt", False, 0, 10)["total"], 2)
        reopened = AgentScope(home=self.home, managed=self.grant_id)
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.allow_snapshot)

    def test_clear_revokes_all_methods_and_regrant_never_resurrects_old_id(self):
        scope = self.grant(snapshot=True)
        original = self.grant_id
        self.assertEqual(scope.archive("file.txt", False, 0, 10)["total"], 1)
        state = self.revoke("all")
        self.assertFalse(state["enabled"])
        self.assertFalse(state["has_scopes"])
        self.assertFalse(Path(state["config_path"]).exists())
        for fn, args in ((scope.files, ("file.txt", 0, 1)), (scope.images, ("blue", "", 0)),
                         (scope.snapshot, ("no",)), (scope.archive, ("file.txt", False, 0, 10)),
                         (scope.get_lineage, ("0"*64,)), (scope.file_history, ("initial", "file.txt")),
                         (scope.compare_snapshots, ("initial", "initial"))):
            with self.assertRaisesRegex(ValueError, "撤销"):
                fn(*args)
        self.grant()
        self.assertNotEqual(original, self.grant_id)
        with self.assertRaisesRegex(ValueError, "撤销"):
            AgentScope(home=self.home, managed=original)

    def test_disabling_only_mcp_preserves_skill_and_explicit_path_access(self):
        scope = self.grant(duration_minutes=60)
        state = self.revoke("managed")
        self.assertEqual(state["expires_at"], self.state["expires_at"])
        self.assertFalse(state["enabled"])
        self.assertEqual(state["scopes"]["folder"], str(self.src.resolve()))
        with self.assertRaises(ValueError):
            scope.archive("file.txt", False, 0, 1)
        explicit = AgentScope(home=self.home, repo=self.repo)
        self.addCleanup(explicit.close)
        self.assertEqual(explicit.archive("file.txt", False, 0, 1)["total"], 1)

    def test_expiry_persists_across_restart_and_requires_explicit_renewal(self):
        scope = self.grant(duration_minutes=60)
        expiration = datetime.fromisoformat(self.state["expires_at"])
        with patch.object(mcp_setup, "datetime", wraps=datetime) as clock:
            clock.now.return_value = expiration + timedelta(seconds=1)
            status = mcp_setup.status(self.home)
            self.assertTrue(status["expired"])
            self.assertFalse(status["enabled"])
            self.assertEqual(status["config"], "")
            with self.assertRaises(ValueError):
                scope.archive("file.txt", False, 0, 1)
            with self.assertRaises(ValueError):
                AgentScope(home=self.home, managed=self.grant_id)
            with self.assertRaisesRegex(ValueError, "过期"):
                self.grant()

    def test_tampered_expiry_and_replaced_scopes_fail_closed(self):
        scope = self.grant(duration_minutes=480)
        path = Path(self.state["scopes_file"])
        original = mcp_setup.read_scopes(self.path)
        for update in ({"expires_at": "invalid"}, {"expires_at": ""},
                       {"folder": str(self.repo)}, {"grant_id": "0"*32}):
            mcp_setup._atomic_json(path, dict(original, **update))
            with self.assertRaises(ValueError):
                AgentScope(home=self.home, managed=self.grant_id)
        with self.assertRaises(ValueError):
            scope.snapshot()
        path.write_text("{", encoding="utf8")
        with self.assertRaises(ValueError):
            AgentScope(home=self.home, managed=self.grant_id)

    def test_scope_replacement_cannot_grant_writes_to_read_only_client(self):
        scope = self.grant()
        path = Path(self.state["scopes_file"])
        mcp_setup._atomic_json(path, dict(mcp_setup.read_scopes(self.path), snapshot=True))
        with self.assertRaises(ValueError):
            scope.snapshot("blocked")
        reopened = AgentScope(home=self.home, managed=self.grant_id)
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.allow_snapshot)
        for kwargs in (dict(folder=self.src), dict(repo=self.repo), dict(allow_snapshot=True)):
            with self.assertRaisesRegex(ValueError, "受管模式"):
                AgentScope(home=self.home, managed=self.grant_id, **kwargs)
        with self.assertRaises(ValueError):
            AgentScope(home=self.home, managed="", folder=self.src)

    def test_during_read_revocation_discards_pending_results(self):
        scope = self.grant()
        def queued():
            self.revoke("all")
            return {"items": ["must not be returned"]}
        with self.assertRaisesRegex(ValueError, "撤销"):
            scope.invoke(queued)

    def test_revoke_is_scoped_and_independent_of_exe_and_folder(self):
        self.grant(snapshot=True)
        second = self.home / "skills" / "other"
        mcp_setup.write_scopes(second, {"folder": str(self.src)})
        selected = mcp_setup.status(self.home, str(second))
        self.assertFalse(selected["enabled"])
        self.assertEqual(selected["config"], "")
        self.exe.unlink()
        self.src.rename(self.src.with_name("offline"))
        self.revoke("all")
        self.assertEqual(mcp_setup.read_scopes(second)["folder"], str(self.src))
        with self.assertRaises(ValueError):
            mcp_setup.revoke(self.home, str(self.home.parent), "all")
