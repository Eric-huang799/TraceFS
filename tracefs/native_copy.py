"""Stage a regular file's main byte stream with unbuffered Windows writes.

CopyFile2 would copy source metadata and potentially other data streams
outside TraceFS's SHA-256 manifest. Keep reads on the already checked handle.
"""
from contextlib import nullcontext
import ctypes as ct
import mmap
import os
import stat

from .ops import OperationCancelled

_BLOCK = 1024 * 1024
_ALIGNMENT = 4096
_UNSUPPORTED = {1, 50, 87}  # INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER

if os.name == "nt":
    from ctypes import wintypes as win

    _EXCLUDED = (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE |
                 stat.FILE_ATTRIBUTE_SPARSE_FILE | stat.FILE_ATTRIBUTE_COMPRESSED |
                 stat.FILE_ATTRIBUTE_ENCRYPTED | 0x40000 | 0x400000)  # recall attributes
    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _drive_type = _kernel.GetDriveTypeW
    _drive_type.argtypes = [win.LPCWSTR]
    _drive_type.restype = win.UINT
    _create = _kernel.CreateFileW
    _create.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID,
                        win.DWORD, win.DWORD, win.HANDLE]
    _create.restype = win.HANDLE
    _write_file = _kernel.WriteFile
    _write_file.argtypes = [win.HANDLE, win.LPVOID, win.DWORD, win.LPDWORD, win.LPVOID]
    _write_file.restype = win.BOOL
    _set_info = _kernel.SetFileInformationByHandle
    _set_info.argtypes = [win.HANDLE, ct.c_int, win.LPVOID, win.DWORD]
    _set_info.restype = win.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = [win.HANDLE]
    _close.restype = win.BOOL


def _local(path):
    drive = path.drive.removeprefix("\\\\?\\")
    if (not path.is_absolute() or len(drive) != 2 or drive[1] != ":"
            or any(":" in p or p == ".." for p in path.parts[1:])
            or _drive_type(path.anchor) != 3):  # DRIVE_FIXED
        return False
    # A drive letter alone does not exclude junctions and mounted volumes.
    return all(not p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
               for p in reversed(path.parents))


def _write(handle, address, length):
    written = win.DWORD()
    if not _write_file(handle, address, length, ct.byref(written), None):
        raise ct.WinError(ct.get_last_error())
    if written.value != length:
        raise OSError("归档临时文件写入不完整")


def _info(handle, kind, value):
    if not _set_info(handle, kind, ct.byref(value), ct.sizeof(value)):
        raise ct.WinError(ct.get_last_error())


def _transfer(src, handle, size, cancel, hasher):
    # Anonymous mappings are page aligned. Padding bytes must never enter
    # the hash or survive in the final file, including on a ragged last block.
    with mmap.mmap(-1, _BLOCK) as buf:
        address = ct.addressof(ct.c_char.from_buffer(buf))
        remaining = size
        while remaining:
            if cancel is not None and cancel.is_set():
                raise OperationCancelled()
            n = src.readinto(buf)
            if n != min(_BLOCK, remaining):
                raise ValueError("采集时文件已变化")
            if hasher is not None:
                hasher.update(memoryview(buf)[:n])
            aligned = (n + _ALIGNMENT - 1) // _ALIGNMENT * _ALIGNMENT
            if n != aligned:
                buf[n:aligned] = bytes(aligned - n)
            try:
                _write(handle, address, aligned)
                if n != aligned:
                    _info(handle, 6, ct.c_longlong(size))  # FileEndOfFileInfo
            except OSError as exc:
                if getattr(exc, "winerror", None) in _UNSUPPORTED:
                    return False
                raise
            remaining -= n
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        if src.read(1):
            raise ValueError("采集时文件已变化")
        return True


def try_copy(source, target, cancel=None, *, src=None, hasher=None):
    """Exclusively create target. On False restart src and discard hasher.

    The caller checks source identity/stability, verifies the resulting bytes
    and synchronises them before publishing. Never unlink a failed target by
    name: it may already belong to another process.
    """
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()
    if os.name != "nt" or not _local(source) or not _local(target):
        return False
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & _EXCLUDED:
        return False
    with source.open("rb") if src is None else nullcontext(src) as reader:
        if not os.path.samestat(info, os.fstat(reader.fileno())):
            raise ValueError("采集时文件已变化")
        # GENERIC_WRITE | DELETE, exclusive, CREATE_NEW, FILE_FLAG_NO_BUFFERING.
        handle = _create(str(target), 0x40010000, 0, None, 1, 0x20000000, None)
        if handle == ct.c_void_p(-1).value:
            code = ct.get_last_error()
            if code in _UNSUPPORTED:
                return False
            raise ct.WinError(code)
        success = False
        try:
            success = _transfer(reader, handle, info.st_size, cancel, hasher)
        finally:
            try:
                if not success:
                    _info(handle, 4, win.BOOL(True))  # FileDispositionInfo
            finally:
                if not _close(handle):
                    raise ct.WinError(ct.get_last_error())
        return success
