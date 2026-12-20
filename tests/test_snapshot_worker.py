"""The JSON worker protocol consumed by the C# quick-snapshot front end."""
import io
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from tracefs.maintenance import BUSY
from tracefs.ops import OperationCancelled
from tracefs import snapshot_worker


class SnapshotWorkerTests(unittest.TestCase):
    def test_frozen_worker_includes_edition_hardware_probe(self):
        from winbuild import snapshot
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            with patch.object(snapshot, "build_hardware",
                              return_value=stage / "TraceFS.Hardware.exe"), \
                    patch.object(snapshot.subprocess, "run") as run:
                snapshot.build_worker(stage, stage)
            cmd = run.call_args.args[0]
            binaries = [cmd[i+1] for i, arg in enumerate(cmd) if arg == "--add-binary"]
            self.assertIn(str(stage / "TraceFS.Hardware.exe") + os.pathsep + ".", binaries)

    def _run(self, source, fake, *, stdin=""):
        out = io.StringIO()
        with patch.object(snapshot_worker, "create_snapshot", fake), \
                patch.object(snapshot_worker, "_log", lambda *_args, **_kwargs: None), \
                patch("sys.stdout", out), patch("sys.stdin", io.StringIO(stdin)):
            code = snapshot_worker.run(str(source))
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_success_emits_progress_and_success_json(self):
        with tempfile.TemporaryDirectory() as temp:
            def fake(source, **kwargs):
                kwargs["progress"]("scan", "已处理 1 个文件", 1, 0)
                return {"label": "demo", "files": 1, "index_only": 0, "skipped": 0,
                        "skipped_sample": [], "new_objects": 1, "added_bytes": 4,
                        "objects": 1, "repo": "C:/repo"}

            code, messages = self._run(Path(temp), fake)
        self.assertEqual(code, 0)
        self.assertEqual(messages[0]["event"], "progress")
        self.assertEqual(messages[-1]["event"], "success")
        self.assertIn("快照已建立：demo", messages[-1]["message"])

    def test_error_and_cancel_emit_error_json(self):
        with tempfile.TemporaryDirectory() as temp:
            def failed(source, **kwargs):
                raise ValueError(BUSY)
            code, messages = self._run(Path(temp), failed)
            self.assertEqual(code, 2)
            self.assertEqual(messages[-1]["event"], "error")
            self.assertIn("其它整理操作", messages[-1]["message"])

            def cancelled(source, **kwargs):
                raise OperationCancelled()
            code, messages = self._run(Path(temp), cancelled)
            self.assertEqual(code, 3)
            self.assertTrue(messages[-1]["cancelled"])

    def test_stdin_cancel_is_forwarded_to_the_core(self):
        with tempfile.TemporaryDirectory() as temp:
            seen = {}

            def fake(source, **kwargs):
                cancel = kwargs["cancel"]
                seen["set"] = cancel.wait(timeout=1.0)
                if seen["set"]:
                    raise OperationCancelled()
                return {"label": "demo", "files": 0, "index_only": 0, "skipped": 0,
                        "skipped_sample": [], "new_objects": 0, "added_bytes": 0,
                        "objects": 0, "repo": "C:/repo"}

            code, messages = self._run(Path(temp), fake, stdin="cancel\n")
        self.assertEqual(code, 3)
        self.assertTrue(seen["set"])
        self.assertEqual(messages[-1]["event"], "error")


if __name__ == "__main__":
    unittest.main()
