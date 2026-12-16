"""Tests run with small deterministic pixel vectors and no network, CUDA or weights."""
from datetime import datetime
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from tracefs.visual import VisualSession
from tracefs.visual_worker import Commands, Gallery, PAGE


class Pixels:
    width=3
    def __init__(self):
        self.encoded=0

    def encode(self, frames=(), text=""):
        self.encoded+=len(frames)
        values=np.asarray([f.getpixel((0,0)) for f in frames] or
                          ([(0,0,1)] if text=="blue" else [(1,0,0)]),dtype=np.float32)
        return values/np.linalg.norm(values,axis=1,keepdims=True)


class VisualTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"图像"
        self.root.mkdir()
        self.p=Pixels()
        self.index=Gallery(Path(tmp.name)/"index.sqlite3",self.root,self.p)
        self.addCleanup(self.index.close)
        self.blue=self.root/"文本上写了红色.png"
        self.red=self.root/"blue.WEBP"
        Image.new("RGB",(31,17),"blue").save(self.blue)
        Image.new("RGB",(35,26),"red").save(self.red,lossless=True)

    def test_pixels_ignore_names_and_group_only_after_filter(self):
        (self.root/"other.jpg").write_bytes(self.blue.read_bytes())
        result=list(self.index.build())[-1]
        self.assertEqual((result["total"],result["unique"],result["encoded"]),(3,2,2))
        first=self.index.search("blue")["rows"][0]
        self.assertEqual(first["copies"],2)
        self.assertEqual(first["score"],1.0)
        self.assertEqual(self.index.search("blue",extensions=["webp"])["rows"][0]["path"],str(self.red))
        self.assertEqual(self.index.search("blue",extensions=["png"])["rows"][0]["copies"],1)
        self.assertEqual(self.index.search("blue",extensions=["gif"])["rows"],[])
        self.assertEqual(self.index.search(reference=str(self.red))["rows"][0]["path"],str(self.red))
        self.assertEqual(self.p.encoded,2)

    def test_incremental_restart_rename_delete_and_changed_object(self):
        list(self.index.build())
        self.assertEqual(list(self.index.build())[-1]["encoded"],0)
        self.blue.rename(self.root/"renamed.png")
        self.assertEqual(list(self.index.build())[-1]["encoded"],0)
        self.assertEqual(self.index.search("blue")["rows"][0]["name"],"renamed.png")
        self.red.unlink()
        self.assertEqual(list(self.index.build())[-1]["total"],1)
        Image.new("RGB",(39,25),"red").save(self.blue)
        self.assertEqual(list(self.index.build())[-1]["encoded"],1)
        self.assertEqual(self.index.search("red")["rows"][0]["name"],self.blue.name)
        self.assertIn("data:image/jpeg",self.index.zoom(str(self.blue)))

    def test_pause_preserves_committed_batches_and_stale_files_are_not_previewed(self):
        gen=self.index.build(1)
        next(gen)
        gen.close()
        self.assertEqual(self.index.info()["total"],1)
        done=list(self.index.build())[-1]
        self.assertEqual(done["encoded"],1)
        self.assertEqual(done["reused"],1)
        self.red.write_bytes(b"bad")
        self.assertIsNone(self.index.search("red")["rows"][0]["thumb"])
        self.assertEqual(list(self.index.build())[-1]["skipped"],1)
        self.assertEqual(self.index.info()["total"],1)

    def test_rank_entire_scope_and_page_and_time(self):
        old=int(datetime(2020,1,1).timestamp())
        os.utime(self.blue,(old,old))
        for i in range(121):
            Image.new("RGB",(15,16),(200,i+1,0)).save(self.root/f"{i:03}.png")
        list(self.index.build())
        res=self.index.search("blue")
        self.assertEqual(res["count"],123)
        self.assertEqual(res["rows"][0]["name"],self.blue.name)
        self.assertEqual(len(self.index.page(PAGE*10)["rows"]),3)
        self.assertEqual(self.index.search("blue",lo=old*10**9,hi=(old+1)*10**9)["count"],1)
        self.assertEqual(self.index.search("blue",hi=old*10**9)["count"],0)

    def test_controller_reopens_scope_and_forget_does_not_touch_photos(self):
        home=self.root.parent/"profile"
        v=VisualSession(home)
        v.dispatch("select",path=str(self.root))
        restored=VisualSession(home)
        self.assertEqual(restored.status()["root"],str(self.root))
        with self.assertRaises(ValueError):
            restored.dispatch("search",text="webp",extension="jpg")
        with self.assertRaises(ValueError):
            restored.dispatch("forget",path=str(home))
        restored.dispatch("forget",path=str(self.root))
        self.assertEqual(restored.status()["roots"],[])
        self.assertTrue(self.blue.is_file() and self.red.is_file())

    def test_cache_refreshes_between_batches_and_after_file_change(self):
        gen=self.index.build(1)
        next(gen)
        self.assertEqual(self.index.search("blue")["count"],1)
        next(gen)
        self.assertEqual(self.index.search("blue")["count"],2)
        list(gen)
        self.assertEqual(self.index.search("blue")["rows"][0]["path"],str(self.blue))
        self.blue.unlink()
        list(self.index.build())
        self.assertEqual(self.index.search("blue")["rows"][0]["path"],str(self.red))

    def test_nonblocking_commands_keep_partial_and_coalesced_messages(self):
        c=Commands.__new__(Commands)
        c.pending=bytearray()
        c.fd=0
        parts=[b'{"action":"bu',b'',b'ild"}\n{"action":"pause"}\n',None]
        def available():
            chunk=parts[0]
            if chunk is None:
                return -1
            if not chunk:
                parts.pop(0)
            return len(chunk)
        c.available=available
        with patch("tracefs.visual_worker.os.read",side_effect=lambda fd,n:parts.pop(0)):
            self.assertIsNone(c.get(0))
            self.assertEqual(c.get(0)["action"],"build")
            self.assertEqual(c.get(0)["action"],"pause")
            self.assertEqual(c.get(0)["action"],"close")

    def test_inaccessible_root_does_not_clear_library(self):
        list(self.index.build())
        with patch("tracefs.visual_worker.os.scandir",side_effect=PermissionError):
            with self.assertRaises(ValueError):
                list(self.index.build())
        self.assertEqual(self.index.info()["total"],2)

    def test_empty_scope_does_not_warm_model(self):
        v=VisualSession(self.root.parent/"profile")
        v.dispatch("select",path=str(self.root))
        with patch.object(v,"start") as start:
            v.dispatch("warm")
            start.assert_not_called()
