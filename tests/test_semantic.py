"""No model, network, external files or GPU required."""
import struct
import os
from unittest.mock import patch

from .test_archive import Workspace
from tracefs.semantic import LocalSearch, ModelKey
from tracefs.semantic.index import unit
from tracefs import catalog, record, store


class Fixture:
    key=ModelKey("fake","1","test",2)
    calls=0

    def encode_image(self, data):
        self.calls+=1
        return ("目标", [1,0]) if data.endswith(b"target") else ("其他", [0,1])

    def encode_text(self,text):
        return [1,0]


class SemanticCase(Workspace):
    def setUp(self):
        super().setUp()
        self.model=Fixture()
        self.img=b"\x89PNG\r\n\x1a\n"+bytes(8)+struct.pack(">II",25,10)
        (self.src/"loss.png").write_bytes(self.img+b"target")
        self.digest=store.sha256(self.src/"loss.png")

    @property
    def engine(self):
        return LocalSearch(self.repo,self.model)

    def test_source_mtime_is_per_version_local_and_inclusive(self):
        from datetime import datetime
        path=self.src/"loss.png"
        for label,dt in (("first",datetime(2026,1,1,0,1)),("last",datetime(2026,7,1,23,59)),
                         ("outside",datetime(2026,7,2,0,1))):
            os.utime(path,(dt.timestamp(),dt.timestamp()))
            self.snap(label)
        path.unlink()
        self.engine.build()
        versions=self.engine.query("曲线")["hits"][0]["versions"]
        self.assertEqual([v.get("modified_on") for v in versions],["2026-07-02","2026-07-01","2026-01-01"])
        result=self.engine.query("曲线",time_field="modified_on",start="2026-01-01",end="2026-07-01",strict=True)
        self.assertEqual([v["label"] for v in result["hits"][0]["versions"]],["last","first"])
        self.assertIsNone(result["hits"][0]["taken_on"])
        with catalog.catalog(self.repo) as db:
            db.execute("DROP TABLE version_times")
        self.assertEqual(self.engine.query("曲线",time_field="modified_on",start="2026-01-01",strict=True)["total"],0)
        self.assertEqual(self.engine.query("曲线",time_field="modified_on",start="2026-01-01")["total"],1)

    def test_project_clues_without_creating_run_evidence(self):
        (self.src/"loss.png").rename(self.src/"ACO_scores.png")
        (self.src/"base.png").write_bytes(self.img+b"other")
        (self.src/"ACO_solve.m").write_text("%% 蚁群优化算法 (ACO)\nsaveas(gcf, 'ACO_scores.png');",encoding="utf-8")
        self.snap()
        self.model.encode_image=lambda data: ("一幅线条图",[1,0])
        self.engine.build()
        (self.src/"ACO_solve.m").unlink()
        result=self.engine.query("蚁群算法的 MATLAB 实验结果图")
        first,second=result["hits"]
        self.assertGreater(first["rank_score"],second["rank_score"])
        self.assertEqual(first["versions"][0]["path"],"ACO_scores.png")
        self.assertIn("蚁群优化算法",first["versions"][0]["clue"])
        self.assertEqual(first["runs"],[])
        self.assertFalse(second["versions"][0].get("clue"))

    def test_clues_do_not_cross_snapshot_or_date_scope(self):
        (self.src/"plot.m").write_text("%% 蚁群优化\nexportgraphics(gcf,'loss.png');",encoding="utf-8")
        self.snap("old")
        (self.src/"plot.m").unlink()
        self.snap("new")
        self.engine.build()
        h=self.engine.query("蚁群优化",label="old")["hits"][0]
        self.assertIn("蚁群",h["versions"][0].get("clue",""))
        h=self.engine.query("蚁群优化",label="new")["hits"][0]
        self.assertFalse(h["versions"][0].get("clue"))
        self.assertEqual(h["rank_score"],h["similarity"])

    def test_distinct_project_title_beats_generic_visual_neighbor(self):
        (self.src/"loss.png").rename(self.src/"plain_results.png")
        (self.src/"new_results.png").write_bytes(self.img+b"other")
        (self.src/"reference.m").write_text("%% 蚁群算法\nsaveas(gcf,'plain_results.png');",encoding="utf8")
        (self.src/"new.m").write_text("%% 混合改进蚁群算法\nsaveas(gcf,'new_results.png');",encoding="utf8")
        self.snap()
        self.model.encode_image=lambda data: ("折线图",[0.9,0.436] if data.endswith(b"other") else [1,0])
        self.engine.build()
        result=self.engine.query("混合蚁群算法相关的matlab实验结果图")
        self.assertEqual(result["hits"][0]["versions"][0]["path"],"new_results.png")

    def test_index_history_reuse_and_environment_identity(self):
        for env in ["Windows","Linux"]:
            catalog.snapshot(self.repo,self.src,env,env)
            with catalog.catalog(self.repo) as db:
                record.record(db,env,"R1","plot.py",[],[],["loss.png"])
        stats=self.engine.build()
        self.assertEqual((stats["unique"],stats["versions"],stats["ready"]),(1,2,1))
        self.engine.build()
        self.assertEqual(self.model.calls,1)
        (self.src/"loss.png").unlink()
        group=self.engine.query("目标")["hits"][0]
        self.assertEqual(group["sha256"],self.digest)
        self.assertEqual(len(group["versions"]),2)
        self.assertEqual({(r["environment"],r["run"]) for r in group["runs"]},{("Windows","R1"),("Linux","R1")})
        one=self.engine.query("目标",expression="env:Linux")["hits"][0]
        self.assertEqual(len(one["versions"]),1)
        self.assertEqual([r["environment"] for r in one["runs"]],["Linux"])
        self.engine.clear()
        self.assertEqual(self.engine.query("目标")["status"],"index_not_ready")
        self.assertEqual(store.check(self.repo,self.digest,True),"verified")

    def test_after_page_one_and_date_filter(self):
        for i in range(51):
            (self.src/f"a{i:03d}.png").write_bytes(self.img+bytes([i]))
        self.snap()
        self.engine.build(limit=60)
        result=self.engine.query("目标",limit=1)
        self.assertEqual(result["hits"][0]["sha256"],self.digest)
        self.assertEqual(result["total"],52)
        self.assertEqual(self.engine.query("目标",start="2099-01-01",strict=True)["total"],0)
        self.assertEqual(self.engine.query("目标",start="2099-01-01")["total"],52)

    def test_modified_object_not_sent_or_cached(self):
        self.snap()
        store.object_path(self.repo,self.digest).write_bytes(self.img+b"broken")
        self.assertEqual(self.engine.build()["failed"],1)
        self.assertEqual(self.model.calls,0)

    def test_model_isolation_and_vector_validation(self):
        self.snap()
        self.engine.build()
        self.model.key=ModelKey("fake","2","test",2)
        self.assertEqual(LocalSearch(self.repo,self.model).query("x")["status"],"index_not_ready")
        for bad in ([0,0],[1,float("nan")],[1]):
            with self.assertRaises(ValueError):
                unit(bad,2)

    def test_missing_runtime_and_ordinary_query_independent(self):
        self.snap()
        from tracefs.workbench import Session
        app=Session(self.base/"home")
        app.open(self.repo)
        with patch.dict(os.environ,TRACEFS_MODELS=str(self.base/"empty")), patch(
                "socket.socket.connect",side_effect=AssertionError("unexpected connection")):
            self.assertEqual(app.find(text="loss")["total"],1)
            self.assertEqual(app.ai("query",text="x")["status"],"semantic_unavailable")
        self.assertFalse((self.repo/"semantic.sqlite3").exists())

    def test_no_index_only_encoding_and_live_orphan(self):
        catalog.snapshot(self.repo,self.src,"M",limit=-1)
        self.assertEqual(self.engine.build()["skipped"],1)
        self.assertEqual(self.model.calls,0)
        self.snap("V2")
        self.engine.build()
        store.object_path(self.repo,self.digest).unlink()
        hit=self.engine.query("目标")["hits"][0]
        self.assertEqual(hit["sha256"],self.digest)
        self.assertEqual(store.check(self.repo,self.digest,True),"missing")

    def test_legacy_sidecar_keeps_results_after_first_new_snapshot(self):
        self.snap()
        with catalog.catalog(self.repo) as db:
            db.execute("DROP TABLE library_info")
        self.engine.build()
        self.snap("V2")
        self.assertEqual(self.engine.build()["encoded"],0)
        self.assertEqual(self.model.calls,1)

    def test_dates_are_independent_and_exif_is_optional(self):
        from tracefs.semantic.metadata import taken_date
        def entry(tag,kind,count,offset):
            return struct.pack("<HHHIII",1,tag,kind,count,offset,0)
        tiff=b"II"+struct.pack("<HI",42,8)+entry(0x8769,4,1,26)+entry(0x9003,2,20,44)
        payload=b"Exif\0\0"+tiff+b"2021:07:12 17:00:00\0"
        jpeg=b"\xff\xd8\xff\xe1"+struct.pack(">H",2+len(payload))+payload
        self.assertEqual(taken_date(jpeg),"2021-07-12")
        self.assertIsNone(taken_date(jpeg[:-4]))
        self.snap()
        self.engine.build()
        for field,expected in (("taken_on",0),("run_on",0),("snapshot_on",1)):
            self.assertEqual(self.engine.query("目标",time_field=field,start="2000-01-01",
                                               strict=True)["total"],expected)

    def test_lexical_tie_break_preserves_raw_similarity(self):
        self.snap()
        (self.src/"loss.png").write_bytes(self.img+b"other")
        self.snap("V2")
        self.model.encode_image=lambda data: ("紫色气球" if data.endswith(b"other") else "紫色折线",[1,0])
        self.engine.build()
        for text in ("紫色气球","紫色折线"):
            best,other=self.engine.query(text)["hits"]
            self.assertEqual(best["similarity"],other["similarity"])
            self.assertEqual(best["caption"],text)
            self.assertGreater(best["rank_score"],other["rank_score"])

    def test_offline_only_and_no_loading_on_status(self):
        from tracefs.semantic.native import NativeProvider,SemanticUnavailable,WEIGHTS
        with patch.dict(os.environ,TRACEFS_MODELS="https://invalid.example"),patch(
                "socket.socket.connect",side_effect=AssertionError("unexpected connection")):
            with self.assertRaises(SemanticUnavailable):
                NativeProvider()
        with patch.dict(os.environ,TRACEFS_MODELS=str(self.base)),patch(
                "tracefs.semantic.native.WEIGHTS",{k:(sha,4) for k,(sha,n) in WEIGHTS.items()}):
            for name in WEIGHTS:
                (self.base/name).write_bytes(b"GGUF")
            engine=NativeProvider()
            self.assertIsNone(engine.process)
            with self.assertRaisesRegex(SemanticUnavailable,"校验"):
                engine.encode_text("目标")
            engine.close()

    def test_native_runtime_is_optional(self):
        self.snap()
        from tracefs.workbench import Session
        app=Session(self.base/"home")
        app.open(self.repo)
        with patch.dict(os.environ,TRACEFS_MODELS=str(self.base/"empty")):
            self.assertEqual(app.ai("status")["status"],"semantic_unavailable")
            self.assertEqual(app.ai("release")["status"],"released")
            self.assertEqual(app.find(text="loss")["total"],1)

    def test_exact_version_and_ordinary_query_require_no_runtime(self):
        self.snap()
        self.engine.build()
        v=self.engine.query("目标")["hits"][0]["versions"][0]
        from tracefs.workbench import Session
        app=Session(self.base/"demo")
        app.open(self.repo)
        with patch("http.client.HTTPConnection.connect",side_effect=AssertionError("unexpected HTTP")):
            self.assertEqual(app.find(text=v["sha256"])["total"],1)
            self.assertEqual(app.inspect(v)["archive"],"verified")
            target=self.base/"out"
            ticket=app.plan(v,str(target),False)
            self.assertEqual(app.apply(ticket["token"])["verified"],1)
            self.assertEqual(store.sha256(target/"loss.png"),v["sha256"])
            self.assertEqual(app.ai("clear")["status"],"cleared")
