"""Tests for the desktop Agent/MCP prompt and shared Skill scopes."""
import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tracefs import mcp_setup


class McpSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.folder = self.base / "folder"
        self.folder.mkdir()
        self.program = self.base / "program"
        self.program.mkdir()
        self.agent = self.program / "TraceFS-Agent.exe"
        self.agent.write_bytes(b"agent")

    def test_default_is_disabled_and_uses_shared_skill_state(self):
        state = mcp_setup.status(self.home)
        self.assertFalse(state["enabled"])
        self.assertTrue(state["scopes_file"].endswith("scopes.json"))
        self.assertIn("skills", Path(state["scopes_file"]).parts)

    def test_enable_writes_shared_scopes_prompt_and_config(self):
        with patch.object(mcp_setup, "program_base", lambda: self.program):
            state = mcp_setup.save(self.home, enabled=True, folder=str(self.folder))
        self.assertTrue(state["enabled"])
        scopes = json.loads(Path(state["scopes_file"]).read_text(encoding="utf8"))
        self.assertEqual(scopes["folder"], str(self.folder.resolve()))
        self.assertNotIn("gallery", scopes)
        self.assertIn(str(self.agent.resolve()), state["prompt"])
        self.assertIn(str(self.folder.resolve()), state["prompt"])
        self.assertIn("--managed", state["prompt"])
        self.assertNotIn("--gallery", state["config"])
        self.assertNotIn("--repo", state["config"])
        config = json.loads(state["config"])
        entry = config["mcpServers"]["tracefs"]
        self.assertEqual(entry["command"], str(self.agent.resolve()))
        self.assertEqual(entry["args"], ["--managed", scopes["grant_id"]])
        self.assertNotIn("--folder", entry["args"])
        self.assertEqual(mcp_setup.managed_scopes(self.home, scopes["grant_id"])["folder"],
                         str(self.folder.resolve()))
        self.assertTrue(Path(state["prompt_path"]).is_file())
        self.assertTrue(Path(state["config_path"]).is_file())
        self.assertIn("tracefs_find_files", state["prompt"])

    def test_snapshot_permission_is_written_and_requires_both_scopes(self):
        from tracefs import catalog
        repo = self.base / "repo"
        repo.mkdir()
        with catalog.catalog(repo, create=True):
            pass
        with patch.object(mcp_setup, "program_base", lambda: self.program):
            with self.assertRaisesRegex(ValueError, "同时授权文件夹和归档库"):
                mcp_setup.save(self.home, enabled=True, folder=str(self.folder),
                               snapshot=True)
            state = mcp_setup.save(self.home, enabled=True, folder=str(self.folder),
                                   repo=str(repo), snapshot=True)
            scopes = json.loads(Path(state["scopes_file"]).read_text(encoding="utf8"))
            self.assertTrue(scopes["snapshot"])
            self.assertTrue(mcp_setup.managed_scopes(self.home, scopes["grant_id"])["allow_snapshot"])
            self.assertNotIn("--allow-snapshot", state["config"])
            self.assertIn("tracefs_snapshot_create", state["prompt"])
            state = mcp_setup.save(self.home, enabled=True, folder=str(self.folder),
                                   repo=str(repo), snapshot=False)
            scopes = json.loads(Path(state["scopes_file"]).read_text(encoding="utf8"))
            self.assertNotIn("snapshot", scopes)
            self.assertFalse(mcp_setup.managed_scopes(self.home, scopes["grant_id"])["allow_snapshot"])
            self.assertNotIn("--allow-snapshot", state["config"])

    def test_disable_removes_generated_files_but_keeps_shared_scopes(self):
        with patch.object(mcp_setup, "program_base", lambda: self.program):
            enabled = mcp_setup.save(self.home, enabled=True, folder=str(self.folder))
            state = mcp_setup.save(self.home, enabled=False, folder=str(self.folder))
        self.assertFalse(state["enabled"])
        self.assertEqual(state["prompt"], "")
        self.assertFalse(Path(enabled["prompt_path"]).exists())
        self.assertFalse(Path(enabled["config_path"]).exists())
        scopes = json.loads(Path(state["scopes_file"]).read_text(encoding="utf8"))
        self.assertEqual(scopes["folder"], str(self.folder.resolve()))

    def test_enable_requires_a_scope_and_checks_paths(self):
        with patch.object(mcp_setup, "program_base", lambda: self.program):
            with self.assertRaisesRegex(ValueError, "至少选择一个授权范围"):
                mcp_setup.save(self.home, enabled=True)
            with self.assertRaises(ValueError):
                mcp_setup.save(self.home, enabled=True, folder=str(self.base / "missing"))

    def test_write_scopes_preserves_skill_fields_and_clears_index(self):
        state = self.home / "skills" / "one"
        state.mkdir(parents=True)
        (state / "scopes.json").write_text(json.dumps({"folder": "old", "models": "m"}),
                                           encoding="utf8")
        for suffix in ("", "-wal", "-shm", "-journal"):
            (state / ("files-v1.sqlite3" + suffix)).write_text("x", encoding="utf8")
        payload = mcp_setup.write_scopes(state, {"folder": str(self.folder), "repo": ""})
        self.assertEqual(payload["models"], "m")
        self.assertEqual(payload["folder"], str(self.folder))
        self.assertNotIn("repo", payload)
        self.assertFalse((state / "files-v1.sqlite3").exists())
        self.assertFalse((state / "files-v1.sqlite3-wal").exists())

    def test_snapshot_toggle_keeps_file_index_when_scopes_do_not_change(self):
        state = self.home / "skills" / "one"
        state.mkdir(parents=True)
        mcp_setup.write_scopes(state, {"folder": str(self.folder), "repo": ""})
        (state / "files-v1.sqlite3").write_text("x", encoding="utf8")
        mcp_setup.write_scopes(state, {"folder": str(self.folder), "repo": "",
                                        "snapshot": True})
        self.assertTrue((state / "files-v1.sqlite3").exists())

    def test_disk_engine_hung_reply_times_out(self):
        from tracefs.disk import DiskIndex

        class Stream:
            def write(self, data):
                return len(data)

            def flush(self):
                pass

            def close(self):
                pass

        class Process:
            def __init__(self):
                self.stdin = Stream()
                self.stdout = Stream()
                self.stderr = Stream()

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        index = DiskIndex(self.base / "profile", [self.base])
        index.child = Process()
        index.lines = queue.Queue()
        index.STALL_TIMEOUT = 0.05
        started = time.monotonic()
        with self.assertRaisesRegex(ValueError, "没有处理进度"):
            index._send("s")
        self.assertLess(time.monotonic() - started, 2)

    def test_disk_engine_progress_extends_wait(self):
        from tracefs.disk import DiskIndex

        class Stream:
            def write(self, data):
                return len(data)

            def flush(self):
                pass

            def close(self):
                pass

        class Process:
            def __init__(self):
                self.stdin = Stream()
                self.stdout = Stream()
                self.stderr = Stream()

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        index = DiskIndex(self.base / "profile", [self.base])
        process = Process()
        index.child = process
        index.lines = queue.Queue()
        index.STALL_TIMEOUT = 0.3

        def produce():
            for value in (1, 2, 3, 4):
                time.sleep(0.08)
                index.lines.put(f"P\t{value}\t7\n".encode())
            index.lines.put(b"OK\t1\t0\t1\t1\t0\t0\t0\t1\t3\t0\n")

        producer = threading.Thread(target=produce)
        producer.start()
        started = time.monotonic()
        result = index._send("s")
        producer.join()
        self.assertEqual(result["count"], 1)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_disk_engine_index_progress_does_not_mask_stuck_query(self):
        from tracefs.disk import DiskIndex

        class Stream:
            def write(self, data):
                return len(data)

            def flush(self):
                pass

            def close(self):
                pass

        class Process:
            def __init__(self):
                self.stdin = Stream()
                self.stdout = Stream()
                self.stderr = Stream()

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        index = DiskIndex(self.base / "profile", [self.base])
        index.child = Process()
        index.lines = queue.Queue()
        index.STALL_TIMEOUT = 0.2

        def produce():
            for value in (1, 2, 3, 4):
                time.sleep(0.04)
                index.lines.put(f"P\t0\t{value}\n".encode())
            time.sleep(0.2)
            index.lines.put(b"OK\t1\t0\t1\t1\t0\t0\t0\t1\t3\t0\n")

        producer = threading.Thread(target=produce)
        producer.start()
        with self.assertRaisesRegex(ValueError, "没有处理进度"):
            index._send("s")
        producer.join()

    def test_write_scopes_keeps_index_when_scopes_are_unchanged(self):
        state = self.home / "skills" / "one"
        state.mkdir(parents=True)
        (state / "scopes.json").write_text(json.dumps({"folder": str(self.folder)}),
                                           encoding="utf8")
        index = state / "files-v1.sqlite3"
        index.write_text("index", encoding="utf8")
        mcp_setup.write_scopes(state, {"folder": str(self.folder)})
        self.assertTrue(index.exists())

    def test_multiple_skill_states_are_listed_and_selected_explicitly(self):
        home = self.base / "isolated-home"
        home.mkdir()
        older = home / "skills" / "older"
        newer = home / "skills" / "newer"
        for directory, folder in ((older, self.base / "a"), (newer, self.base / "b")):
            directory.mkdir(parents=True)
            folder.mkdir()
            (directory / "scopes.json").write_text(json.dumps({"folder": str(folder)}),
                                                    encoding="utf8")
        with patch("pathlib.Path.home", return_value=self.base / "nohome"):
            choices = mcp_setup.state_choices(home)
            self.assertEqual({Path(item["path"]).name for item in choices}, {"older", "newer"})
            selected = mcp_setup.status(home, skill_state=str(newer))
            self.assertEqual(selected["skill_state"], str(newer))
            self.assertEqual(selected["scopes"]["folder"], str(self.base / "b"))
            with patch.object(mcp_setup, "program_base", lambda: self.program):
                mcp_setup.save(home, enabled=True, folder=str(self.base / "a"),
                               skill_state=str(older))
            self.assertTrue(Path(json.loads((older / "scopes.json").read_text(encoding="utf8"))["folder"]).samefile(
                self.base / "a"))
            self.assertTrue(Path(json.loads((newer / "scopes.json").read_text(encoding="utf8"))["folder"]).samefile(
                self.base / "b"))
            self.assertTrue(mcp_setup.status(home)["multiple"])


if __name__ == "__main__":
    unittest.main()
