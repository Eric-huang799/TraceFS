"""End-to-end tests against the actual Rust child, restricted to temporary trees."""
import tempfile
from pathlib import Path
import unittest
import time
import os
from datetime import datetime

class DiskTests(unittest.TestCase):
    def setUp(self):
        from tracefs.disk import DiskIndex
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.src=self.base/"Data 中文"
        self.src.mkdir()
        self.folder=self.src/"abc 子目录"
        self.folder.mkdir()
        self.p=self.folder/"SA_AFSA_results.png"
        self.p.write_bytes(b"png")
        when=datetime(2026,7,1,23,55).timestamp()
        os.utime(self.p,(when,when))
        (self.folder/"SA_AFSA_code.m").write_text("%% 模拟退火改进鱼群算法\nsaveas(gcf,'SA_AFSA_results.png');",encoding="utf-8")
        (self.src/"other.png").write_bytes(b'test')
        self.idx=DiskIndex(self.base/"profile",[self.src])
        self.addCleanup(self.idx.close)
        self.wait(lambda:self.idx.status()["ready"])

    def wait(self,fn):
        for _ in range(150):
            if fn():return
            time.sleep(.045)
        self.fail("Disk index did not reach expected state")

    def test_names_dates_paging_and_live(self):
        self.assertEqual(self.idx.query('ext:png')["total"],2)
        self.assertEqual(self.idx.query('SA_AFSA !ext:m dm:2026-01-01..2026-07-01')["total"],1)
        self.assertEqual(self.idx.query('path:"abc 子目录" ext:png')["rows"][0]["path"],str(self.p))
        self.assertEqual(self.idx.query("ext:png !other")["total"],1)
        self.assertEqual(self.idx.query("folder:")["total"],1)
        self.assertEqual(self.idx.query("ext:png",limit=1,offset=1)["total"],2)
        new=self.folder/"renamed.png"
        self.p.rename(new)
        self.wait(lambda:self.idx.query("renamed")["total"]==1)
        self.assertEqual(self.idx.query("SA_AFSA_results")["total"],0)
        new.unlink()
        self.wait(lambda:self.idx.query("renamed")["total"]==0)
        self.assertFalse((self.base/"profile"/".tracefs").exists())

    def test_new_and_moved_subtree(self):
        new=self.src/"incoming"
        new.mkdir()
        (new/"实验记录.txt").write_text("test",encoding='utf8')
        self.wait(lambda:self.idx.query("实验记录")["total"]==1)
        new.rename(self.src/"moved")
        self.wait(lambda:self.idx.query("path:moved 实验记录")["total"]==1)
        self.assertEqual(self.idx.query('path:incoming')["total"],0)

    def test_experiment_hints_and_no_run(self):
        d=self.idx.pictures("退火鱼群算法相关的matlab实验结果图",start="2026-01-01",end="2026-07-01")
        self.assertEqual(d["rows"][0]["path"],str(self.p))
        self.assertIn("模拟退火",d["rows"][0]["clue"])
        self.assertEqual(d["total"],1)
        self.assertFalse((self.base/"profile"/"catalog.sqlite3").exists())

    def test_cache_and_page_consistency(self):
        for i in range(85):
            (self.src/f"R{i:03}.txt").write_text('x',encoding="utf8")
        self.wait(lambda:self.idx.query("ext:txt")["total"]==85)
        a=self.idx.query("ext:txt",order="name",limit=50)
        b=self.idx.query("ext:txt",order="name",limit=50,offset=50)
        self.assertEqual([r['name'] for r in a['rows']+b['rows']],[f"R{i:03}.txt" for i in range(85)])
        self.idx.close()
        self.wait(lambda:self.idx.status()["ready"])
        self.assertEqual(self.idx.query("ext:txt")["total"],85)

    def test_cache_restart_reconciles_offline_rename_and_delete(self):
        from tracefs.disk import DiskIndex
        self.assertFalse(self.idx.status()["cached"])
        self.idx.close()
        self.assertGreater(self.idx.cache.stat().st_size, 0)
        self.p.rename(self.folder / "renamed.png")
        (self.src / "other.png").unlink()
        reopened = DiskIndex(self.base / "profile", [self.src])
        self.addCleanup(reopened.close)
        self.wait(lambda: reopened.status()["ready"])
        self.assertTrue(reopened.status()["cached"])
        self.assertEqual([r["name"] for r in reopened.query("ext:png")["rows"]], ["renamed.png"])

    def test_truncated_cache_is_rebuilt_and_reused(self):
        self.idx.close()
        cache = self.idx.cache
        cache.write_bytes(cache.read_bytes()[:-1])
        self.wait(lambda: self.idx.status()["ready"])
        self.assertFalse(self.idx.status()["cached"])
        self.assertEqual(self.idx.query("ext:png")["total"], 2)
        self.idx.close()
        self.wait(lambda: self.idx.status()["ready"])
        self.assertTrue(self.idx.status()["cached"])

    def test_cache_save_failure_preserves_search_and_cleans_only_own_stage(self):
        self.idx.close()
        cache = self.idx.cache
        cache.unlink()
        cache.mkdir()  # Force the staging file's final rename to fail.
        unrelated = cache.with_suffix(".previous.tmp")
        unrelated.write_bytes(b"keep")
        self.wait(lambda: self.idx.status()["ready"])
        self.assertEqual(self.idx.query("ext:png")["total"], 2)
        self.idx.close()
        warning = self.idx._stderr_tail()
        self.assertIn("cache_save_failed", warning)
        self.assertNotIn(str(self.base), warning)
        self.assertTrue(cache.is_dir())
        self.assertEqual(list(cache.parent.glob("*.tmp")), [unrelated])
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_explicit_preview_and_duplicate_copies(self):
        data=b"\x89PNG\r\n\x1a\n"+bytes(8)+(10).to_bytes(4,"big")*2
        self.p.write_bytes(data)
        (self.folder/"copy.png").write_bytes(data)
        self.wait(lambda:self.idx.query("ext:png")["total"]==3)
        res=self.idx.pictures("MATLAB 模拟退火")
        self.assertEqual(len(res["rows"]),1)
        self.assertEqual(len(res["rows"][0]["copies"]),1)
        self.assertEqual(self.idx.preview(str(self.p))["w"],10)
        with self.assertRaises(ValueError):
            self.idx.preview(str(self.base/"outside.txt"))
        with self.assertRaises(ValueError):
            self.idx.query("file:",start="2026-07-02",end="2026-07-01")
        self.assertEqual(self.idx.query("file: (SA_AFSA ext:m)")["total"],1)

    def test_session_lifecycle(self):
        from tracefs.workbench import Session
        session=Session(self.base/"profile")
        session.disks=self.idx
        self.assertEqual(session.disk("query",text="SA_AFSA")["total"],2)
        with self.assertRaises(ValueError):
            session.disk("_send",line="s")
        session.disk("refresh")
        self.wait(lambda:self.idx.status()["ready"])
        self.assertTrue(self.idx.status()["cached"])
