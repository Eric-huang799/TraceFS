"""Regression coverage for fresh profiles, approved scopes and offline result paging."""
import hashlib
import io
import json
import signal
import sqlite3
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from tracefs.agent import AgentScope, relative_path
from tracefs.bundled import prepare
from tracefs.version import VERSION
from tracefs.visual import VisualSession
from tracefs.visual_worker import Gallery
from tracefs.workbench import Session
from winbuild.check_assets import generate
from winbuild.version_resource import resource
from .test_visual import Pixels


class ReleaseTests(unittest.TestCase):
    def test_python_distribution_and_desktop_share_release_version(self):
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        package = tomllib.loads(project.read_text(encoding="utf-8"))["project"]
        self.assertEqual(package["version"], VERSION)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.home = self.tmp / "profile"
        self.home.mkdir()
        self.photos = self.tmp / "图库"
        self.photos.mkdir()

    def test_fresh_profile_no_assets_or_dummy_archive(self):
        s = Session(self.home)
        self.assertEqual(s.start(), dict(version=VERSION, repo="", default=str(self.home/".tracefs"),
                                         total=0, counts={}, snaps=[]))
        self.assertEqual(s.find()["rows"], [])
        with self.assertRaises(ValueError):
            s.demo()
        self.assertFalse(list(self.home.iterdir()))

    def test_existing_profile_skips_previous_auto_demo_and_keeps_user_repo(self):
        app = Session(self.home)
        repo = prepare(app.demo_dir, generate(self.tmp))
        app.config.write_text(str(repo), encoding="utf8")
        self.assertFalse(app.start()["repo"])
        self.assertTrue((repo/"catalog.sqlite3").is_file())
        dest = self.home/".tracefs"
        (self.photos/"a.csv").write_text("abc")
        app.create(str(dest), str(self.photos), "A")
        self.assertEqual(Session(self.home).start()["repo"], str(dest))
        self.assertEqual(app.find()["total"], 1)

    def test_version_resource_and_clean_up_when_no_library(self):
        info = resource(self.tmp).read_text(encoding="utf8")
        self.assertIn("FileVersion', '"+VERSION, info)
        self.assertIn("ProductVersion', '"+VERSION, info)
        session = Session(self.home)
        model = session.provider = Mock()
        session.ai("release")
        model.close.assert_called_once()

    def test_query_vector_keeps_paging_after_unload(self):
        for i in range(25):
            Image.new("RGB",(9,10),(i+1,1,70)).save(self.photos/f"{i:02}.png")
        db = self.tmp/"v.sqlite3"
        index = Gallery(db,self.photos,Pixels())
        try:
            list(index.build())
            query = dict(text="blue",extensions=("png",))
            index.search(**query)
            original = index.page(12)
            resume = index.resume_query(query)
        finally:
            index.close()
        denied = Pixels()
        denied.encode = Mock(side_effect=AssertionError("unnecessary model call"))
        reopened = Gallery(db,self.photos,denied)
        try:
            restored = reopened.search(**resume,offset=12)
            self.assertEqual(original["rows"],restored["rows"])
            self.assertEqual(restored["offset"],12)
            denied.encode.assert_not_called()
        finally:
            reopened.close()

    def test_agent_only_opens_authorized_data(self):
        with self.assertRaises(ValueError):
            AgentScope()
        for p in ("../other",str(self.tmp/"secret.png"),"C:secret.png",r"\private",r"\\host\file"):
            with self.assertRaises(ValueError):
                relative_path(self.photos,p)
        scope = AgentScope(folder=self.photos)
        self.addCleanup(scope.close)
        with self.assertRaises(ValueError):
            scope.archive("ext:png",False,0,1)
        with self.assertRaises(ValueError):
            scope.images("blue","",0)

    def test_agent_image_index_is_read_only_and_payload_has_no_pixels(self):
        image = self.photos/"match.WEBP"
        Image.new("RGB",(12,12),"blue").save(image, lossless=True)
        db = self.tmp/"gallery.sqlite3"
        index = Gallery(db,self.photos,Pixels())
        try:
            list(index.build())
        finally:
            index.close()
        view = Gallery(db,self.photos,Pixels(),read_only=True)
        try:
            item = view.search(reference=str(image))["rows"][0]
            self.assertEqual(item["path"],image.name)
            self.assertEqual(item["sha256"],hashlib.sha256(image.read_bytes()).hexdigest())
            self.assertNotIn("thumb",item)
            with self.assertRaises(sqlite3.OperationalError):
                view.db.execute("UPDATE meta SET completed=0")
        finally:
            view.close()
        v = VisualSession(self.home, gallery=self.photos)
        for method in ("build","forget","select","zoom"):
            with self.assertRaises(ValueError):
                v.dispatch(method)
        self.assertFalse(v.base.exists())

    def test_agent_archives_are_paged_and_strip_machine_paths(self):
        repo = prepare(self.tmp/"library",generate(self.tmp))
        scope = AgentScope(repo=repo)
        self.addCleanup(scope.close)
        first = scope.archive("loss ext:png",False,0,1)
        self.assertEqual((first["total"],first["next_offset"]),(3,1))
        item = first["items"][0]
        origin = scope.origins(item["sha256"],0,12)
        self.assertEqual((origin["versions"],origin["successful_runs"]),(2,2))
        self.assertNotIn("root",item)
        self.assertNotIn(str(self.tmp),str(origin))
        with self.assertRaises(ValueError):
            scope.origins("short",0,12)

    def test_cli_signal_handler_sets_cancel_event_and_keeps_partial_result(self):
        from tracefs import cli
        from tracefs.ops import OperationCancelled

        class Args:
            cmd = "gc"
            json = True

        parser = Mock()
        parser.parse_args.return_value = Args()
        installed = {}

        def fake_signal(_which, handler):
            if callable(handler):
                installed["handler"] = handler
            return signal.SIG_DFL

        with patch.object(cli, "parser", return_value=parser), \
                patch.object(cli, "execute",
                             side_effect=OperationCancelled({"removed": 2})) as execute, \
                patch.object(cli.signal, "signal", side_effect=fake_signal), \
                redirect_stdout(io.StringIO()) as out:
            code = cli.main()
        data = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual((data["removed"], data["cancelled"]), (2, True))
        cancel = execute.call_args.kwargs["cancel"]
        installed["handler"](signal.SIGINT, None)
        self.assertTrue(cancel.is_set())

    def test_cli_label_auto_uses_the_folder_name(self):
        from tracefs import cli
        (self.photos / "a.txt").write_text("a", encoding="utf8")
        args = cli.parser().parse_args([
            "--repo", str(self.tmp / "auto-repo"), "--json",
            "snapshot", str(self.photos), "--label-auto",
        ])
        result = cli.execute(args)
        self.assertTrue(result["label"].startswith("图库-"))
        self.assertEqual(result["files"], 1)

    def test_agent_query_has_an_internal_timeout(self):
        repo = prepare(self.tmp/"library",generate(self.tmp))
        scope = AgentScope(repo=repo)
        self.addCleanup(scope.close)
        with self.assertRaises(sqlite3.OperationalError):
            with scope.catalog(query_timeout=0.01) as db:
                db.execute("WITH RECURSIVE c(x) AS (VALUES(0) UNION ALL "
                           "SELECT x+1 FROM c LIMIT 1000000) SELECT count(*) FROM c").fetchone()
