"""Read directory spans in the desktop Rust index (disk-rs/src/index.rs, TFDI02).

The binary format stores siblings consecutively, with no path table. Only decode
names below the exact authorized root. Never use a cached file as live metadata.
"""
from contextlib import ExitStack
import mmap
import os
from pathlib import Path
import struct

from tracefs import store
from tracefs.disk import DiskIndex
from file_index import IGNORE, part_ok

HEADER = struct.Struct("<IIQqqI")
COUNT = struct.Struct("<I")
DIRECTORY = 0x10


class DesktopSeed(ExitStack):
    def __init__(self, home, root):
        super().__init__()
        self.root = Path(root)
        self.spans = {}
        self.wait = -1
        for roots in ([self.root], None):
            try:
                index = DiskIndex(home, roots)
                store.reject_links(index.cache)
                size = index.cache.stat().st_size
            except (OSError, ValueError):
                continue
            self.index = index
            # Don't parse a large whole-volume snapshot for tiny grants.
            self.wait = 0 if roots or size < 8 << 20 else 128
            break

    def _open(self):
        f = self.enter_context(self.index.cache.open("rb"))
        self.timestamp = int(os.fstat(f.fileno()).st_mtime)
        data = self.data = self.enter_context(mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ))
        if data[:6] != b"TFDI02":
            raise ValueError
        pos = 6
        spans = {}
        for volume in self.index.roots:
            count, = COUNT.unpack_from(data, pos)
            pos += COUNT.size
            if not 1 <= count <= 100_000_000:
                raise ValueError
            inside = self.root.is_relative_to(volume)
            parts = self.root.relative_to(volume).parts if inside else ()
            prefix = {0: 0} if inside and parts else {}
            dirs = {0: ("", 0)} if inside and not parts else {}
            for entry in range(1, count):
                parent, attrs, _, modified, _, length = HEADER.unpack_from(data, pos)
                start = pos + HEADER.size
                end = start + length
                if not 0 < length <= 4096 or end > len(data) or parent >= entry:
                    raise ValueError
                if parent in dirs:
                    rel, stamp = dirs[parent]
                    section = spans.get(rel)
                    if section is None:
                        spans[rel] = [stamp, pos, end]
                    elif section[2] == pos:
                        section[2] = end
                    else:
                        raise ValueError
                    if attrs & DIRECTORY and not attrs & IGNORE:
                        name = data[start:end].decode()
                        if part_ok(name):
                            dirs[entry] = (rel + "/" + name if rel else name, modified)
                elif attrs & DIRECTORY and parent in prefix and not attrs & IGNORE:
                    i = prefix[parent]
                    if parts[i].encode() == data[start:end]:
                        if i + 1 == len(parts):
                            dirs[entry] = ("", modified)
                        else:
                            prefix[entry] = i + 1
                pos = end
        if pos != len(data):
            raise ValueError
        self.spans = spans

    def read(self, rel, stamp_ns):
        if self.wait == 0:
            self.wait = -1
            try:
                self._open()
            except (OSError, ValueError, OverflowError, struct.error):
                self.close()
        elif self.wait > 0:
            self.wait -= 1
        section = self.spans.get(rel)
        if not section:
            return None
        stamp, pos, end = section
        # TFDI02 has second precision. Rescan ambiguous or changed directories.
        if stamp <= 0 or stamp >= self.timestamp or stamp != stamp_ns // 1_000_000_000:
            return None
        result = []
        skipped = 0
        while pos < end:
            _, attrs, _, _, _, length = HEADER.unpack_from(self.data, pos)
            pos += HEADER.size
            try:
                name = self.data[pos:pos+length].decode()
            except UnicodeDecodeError:
                return None
            pos += length
            if not part_ok(name):
                if name.casefold() != ".tracefs":
                    return None
            elif attrs & IGNORE:
                skipped += 1
            else:
                result.append((name, bool(attrs & DIRECTORY)))
        return result, skipped
