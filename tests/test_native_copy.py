"""Windows unbuffered staging must be equivalent to copying just the bytes."""
import ctypes
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import native_copy
from tracefs.ops import OperationCancelled


class NativeCopyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.src = base / "数据.bin"
        self.tmp = base / "暂存.bin"

    def test_cancel_before_copy_never_creates_file(self):
        self.src.write_bytes(b"123")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(OperationCancelled):
            native_copy.try_copy(self.src, self.tmp, cancel)
        self.assertFalse(self.tmp.exists())

    @unittest.skipIf(os.name == "nt", "portable fallback")
    def test_portable_fallback_leaves_no_temp(self):
        self.src.write_bytes(b"123")
        self.assertFalse(native_copy.try_copy(self.src, self.tmp))
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_single_stream_hash_matches_for_aligned_and_ragged_lengths(self):
        for length in (0, 1, 4095, 4096, 2**20 - 1, 2**20, 2**20 + 1, 2**22 + 7):
            with self.subTest(length=length):
                data = os.urandom(length)
                self.src.write_bytes(data)
                h = hashlib.sha256()
                with self.src.open("rb") as src:
                    copied = native_copy.try_copy(self.src, self.tmp, src=src, hasher=h)
                    self.assertTrue(copied)
                    self.assertEqual(src.tell(), length)
                self.assertEqual(self.tmp.read_bytes(), data)
                self.assertEqual(h.digest(), hashlib.sha256(data).digest())
                self.tmp.unlink()

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_does_not_copy_readonly_or_named_streams(self):
        self.src.write_bytes(b"content")
        try:
            Path(str(self.src) + ":private").write_bytes(b"unhashed metadata")
        except OSError:
            self.skipTest("no alternate data stream support")
        self.src.chmod(stat.S_IREAD)
        try:
            self.assertTrue(native_copy.try_copy(self.src, self.tmp))
            self.assertEqual(self.tmp.read_bytes(), b"content")
            self.assertFalse(Path(str(self.tmp) + ":private").exists())
            self.assertFalse(self.tmp.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        finally:
            self.src.chmod(stat.S_IWRITE)

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_existing_temp_survives_name_collision(self):
        self.src.write_bytes(b"content")
        self.tmp.write_bytes(b"someone else's temp")
        with self.assertRaises(FileExistsError):
            native_copy.try_copy(self.src, self.tmp)
        self.assertEqual(self.tmp.read_bytes(), b"someone else's temp")

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_excludes_network_paths_and_stream_names_before_open(self):
        self.src.write_bytes(b"content")
        self.assertFalse(native_copy.try_copy(Path(r"\\host\share\file"), self.tmp))
        self.assertFalse(native_copy.try_copy(Path(str(self.src) + ":stream"), self.tmp))
        self.assertFalse(native_copy.try_copy(self.src, Path(str(self.tmp) + ":stream")))
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_cancel_after_first_block_removes_only_own_temp(self):
        self.src.write_bytes(b"A" * 2**22)
        cancel = threading.Event()
        write = native_copy._write

        def stop_after_write(*args):
            write(*args)
            cancel.set()

        with patch.object(native_copy, "_write", stop_after_write):
            with self.assertRaises(OperationCancelled):
                native_copy.try_copy(self.src, self.tmp, cancel)
        self.assertFalse(self.tmp.exists())
        self.assertEqual(self.src.stat().st_size, 2**22)

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_unavailable_direct_io_falls_back_but_disk_full_is_reported(self):
        self.src.write_bytes(b"content")
        with patch.object(native_copy, "_write", side_effect=ctypes.WinError(87)):
            self.assertFalse(native_copy.try_copy(self.src, self.tmp))
        self.assertFalse(self.tmp.exists())
        with patch.object(native_copy, "_write", side_effect=ctypes.WinError(112)):
            with self.assertRaises(OSError) as failure:
                native_copy.try_copy(self.src, self.tmp)
        self.assertEqual(failure.exception.winerror, 112)
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_input_errors_are_not_treated_as_unsupported_output_io(self):
        self.src.write_bytes(b"content")
        with self.src.open("rb") as src:
            with patch.object(src, "readinto", side_effect=ctypes.WinError(87)):
                with self.assertRaises(OSError) as failure:
                    native_copy.try_copy(self.src, self.tmp, src=src)
        self.assertEqual(failure.exception.winerror, 87)
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_source_growth_aborts_and_removes_partial_file(self):
        self.src.write_bytes(b"X" * 2**20)
        write = native_copy._write

        def grow(*args):
            write(*args)
            with self.src.open("ab") as f:
                f.write(b"unexpected")

        with patch.object(native_copy, "_write", grow):
            with self.assertRaises(ValueError):
                native_copy.try_copy(self.src, self.tmp)
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_wrong_source_handle_cannot_be_archived(self):
        self.src.write_bytes(b"X")
        other = self.src.with_name("other")
        other.write_bytes(b"Y")
        with other.open("rb") as wrong:
            with self.assertRaises(ValueError):
                native_copy.try_copy(self.src, self.tmp, src=wrong)
        self.assertFalse(self.tmp.exists())

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_extended_length_path(self):
        folder = Path("\\\\?\\" + str(self.src.parent)) / ("x" * 140) / ("y" * 140)
        folder.mkdir(parents=True)
        self.addCleanup(folder.parent.rmdir)
        self.addCleanup(folder.rmdir)
        src, target = folder / "src", folder / "target"
        src.write_bytes(b"content")
        self.addCleanup(src.unlink)
        self.addCleanup(target.unlink, missing_ok=True)
        self.assertTrue(native_copy.try_copy(src, target))
        self.assertEqual(target.read_bytes(), b"content")
