"""Quick-entry messages and registry ownership without opening a Tk window."""
import sys
import tempfile
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from tracefs.ops import OperationCancelled
from winbuild import snapshot_launch as launch
from winbuild import snapshot_progress as progress


class _Key:
    def __init__(self, registry, path):
        self.registry = registry
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def CreateKeyEx(self, _root, path, _reserved, _access):
        return _Key(self, path)

    def SetValueEx(self, key, name, _reserved, _kind, value):
        self.values[(key.path, name)] = value

    def DeleteKey(self, _root, path):
        keys = [key for key in self.values if key[0] == path or key[0].startswith(path + "\\")]
        if not keys:
            raise FileNotFoundError(path)
        for key in keys:
            del self.values[key]


class SnapshotLaunchTests(unittest.TestCase):
    def test_error_messages_are_actionable(self):
        self.assertEqual(progress._error_text(OperationCancelled()),
                         "已取消，本次写入的对象已清理。")
        self.assertEqual(progress._error_text(ValueError(
            "归档库正在进行其它整理操作，请稍后重试")),
            "归档库正在进行其它整理操作，请稍后重试。")
        self.assertEqual(progress._error_text(ValueError("归档库和工作目录不能相互包含")),
                         "源目录与归档库不能相互包含，请换一个目录或换一个库。")
        detail = progress._result_detail({
            "files": 2, "index_only": 1, "skipped": 1,
            "skipped_sample": [{"reason": "链接"}], "new_objects": 3,
            "added_bytes": 1024})
        self.assertIn("2 个文件", detail)
        self.assertIn("跳过 1 项（链接或联接点）", detail)

    def test_registry_register_and_unregister_are_idempotent(self):
        fake = _FakeWinreg()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "TraceFS-Snapshot.exe"
            main = root / "TraceFS.exe"
            snapshot.write_bytes(b"snapshot")
            main.write_bytes(b"main")
            with patch.dict(sys.modules, {"winreg": types.SimpleNamespace(
                    HKEY_CURRENT_USER=fake.HKEY_CURRENT_USER,
                    KEY_SET_VALUE=fake.KEY_SET_VALUE, REG_SZ=fake.REG_SZ,
                    CreateKeyEx=fake.CreateKeyEx, SetValueEx=fake.SetValueEx,
                    DeleteKey=fake.DeleteKey)}):
                launch.register(snapshot, main)
                launch.register(snapshot, main)
                self.assertEqual(len(fake.values), 3)
                self.assertIn('"%s" "%%1"' % snapshot.resolve(),
                              fake.values[
                                  (r"Software\Classes\Directory\shell\TraceFS.Snapshot\Command",
                                   "")])
                self.assertTrue(launch.unregister())
                self.assertFalse(launch.unregister())
                self.assertEqual(fake.values, {})
