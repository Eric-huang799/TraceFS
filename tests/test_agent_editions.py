"""Standalone Agent contracts. All files and permissions live in disposable profiles."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tracefs import agent_cli, catalog, edition, mcp_setup, record, search, visual_install
from tracefs.agent import AgentScope, edition_info
from tracefs.version import VERSION

GPU = dict(ram_mib=32768, cpu_count=8, vram_mib=12288, cuda_mib=12288)
ROOT = Path(__file__).resolve().parents[1]


class AgentEditionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "TraceFS"
        self.src = self.base / "private-source-root"
        self.src.mkdir()
        (self.src / "report.txt").write_bytes(b"PRIVATE-DATA")
        (self.src / "chart.py").write_bytes(b"PRIVATE-SCRIPT")
        self.digest = hashlib.sha256(b"PRIVATE-DATA").hexdigest()
        self.repo = self.base / "archive"
        self.folder = ["--folder", str(self.src)]
        self.gallery = ["--gallery", str(self.src)]
        self.library = ["--repo", str(self.repo)]
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.base)))
        self.enterContext(patch.object(Path, "home", return_value=self.base))
        self.policy = self.enterContext(patch.object(edition, "current"))
        self.install = self.enterContext(patch.object(visual_install, "install",
                                         return_value=dict(python=str(self.base), device="cuda")))
        self.use("Locrix")

    def use(self, name, hardware=None):
        marker = self.base / edition.MARKER
        marker.write_text(json.dumps({"edition": name, "version": VERSION}), encoding="utf8")
        self.policy.return_value = edition.resolve(
            self.base, frozen=True, agent=True, hardware=GPU if hardware is None else hardware)

    def cli(self, *argv, ok=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = agent_cli.main(argv)
        data = json.loads(out.getvalue())
        self.assertEqual(code, 0 if ok else 1, (argv, data))
        self.assertEqual("error" in data, not ok)
        for private in (str(self.base), "PRIVATE-DATA", "PRIVATE-SCRIPT"):
            self.assertNotIn(private, str(data).replace("\\\\", "\\"))
        return data

    def test_all_markers_gate_the_same_agent_and_mcp_tools(self):
        self.cli(*self.library, "init")
        for family in (edition.AGENT, edition.DESKTOP):
            for level, name in enumerate(family):
                with self.subTest(name=name):
                    self.use(name)
                    info = self.cli(*self.gallery, *self.folder, *self.library, "edition")
                    self.assertEqual((info["edition"], info["tier"]), (name, edition.DESKTOP[level]))
                    self.assertEqual(info["visual"], level > 0)
                    self.assertEqual(info["qwen_download"], level > 1)
                    self.assertEqual(len(info["tools"]), 6 + (level > 0))
                    self.assertNotIn("tracefs_snapshot_create", info["tools"])
                    self.assertEqual(self.cli("edition")["tools"], [])
                    help_text = agent_cli.parser_for(info).format_help()
                    self.assertEqual("setup-visual" in help_text, level > 1)
                    self.assertEqual("index-images" in help_text, level > 0)
        self.install.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP SDK not installed")
    def test_mcp_lists_only_scoped_edition_tools_never_setup_or_index(self):
        from tracefs.mcp_server import create_server
        self.cli(*self.library, "init")
        scope = AgentScope(folder=self.src, gallery=self.src, repo=self.repo, allow_snapshot=True)
        self.addCleanup(scope.close)
        for name in edition.AGENT:
            self.use(name)
            app = create_server(scope)
            names = sorted(tool.name for tool in app._tool_manager.list_tools())
            self.assertEqual(names, sorted(edition_info(scope)["tools"]))
            self.assertEqual(len(names), 7 if name == "Locrix" else 8)
            self.assertIn(name, app.instructions)
            self.assertNotIn(str(self.base), app.instructions)
        self.install.assert_not_called()

    def test_hardware_can_reduce_permissions_and_setup_is_explicit_only(self):
        self.use("Lydix", dict(GPU, cuda_mib=0))
        self.assertEqual(self.cli("edition")["tier"], "Dorian")
        self.cli("setup-visual", ok=False)
        for name in ("Locrix", "Dorix"):
            self.use(name)
            self.cli("setup-visual", ok=False)
            with self.assertRaises(ValueError):
                agent_cli.setup_visual()
        self.use("Ionix")
        self.cli("--managed", "irrelevant", "setup-visual", ok=False)
        self.cli(*self.gallery, "setup-visual", ok=False)
        self.cli(*self.gallery, "images", "blue", ok=False)
        self.install.assert_not_called()
        self.assertEqual(self.cli("setup-visual"), {"ready": True, "device": "cuda"})
        self.install.assert_called_once()
        self.assertEqual(self.install.call_args.args[0], self.home)

    def test_locrix_has_no_visual_worker_even_with_explicit_gallery(self):
        with patch("tracefs.agent.VisualSession") as reader, patch("tracefs.agent_cli.VisualSession") as builder:
            self.cli(*self.gallery, "index-images", ok=False)
            self.cli(*self.gallery, "images", "blue", ok=False)
            scope = AgentScope(gallery=self.src)
            self.addCleanup(scope.close)
            with self.assertRaises(ValueError):
                scope.images("blue", "", 0)
            with self.assertRaises(ValueError):
                agent_cli.index_images(scope)
            reader.assert_not_called()
            builder.assert_not_called()
        self.install.assert_not_called()

    def test_dorix_uses_local_model_releases_worker_and_returns_metadata_only(self):
        self.use("Dorix")
        with patch("tracefs.agent.VisualSession") as factory:
            worker = factory.return_value
            worker.status.return_value = dict(available=True, searching=False, info={"completed": 1}, error="")
            worker.dispatch.return_value = dict(count=1, rows=[dict(
                path="figure.png", score=.75, sha256=self.digest, copies=1, mtime=12,
                thumb="PRIVATE-DATA", root=str(self.base))])
            result = self.cli(*self.gallery, "images", "blue", "--reference", "report.txt")
            self.assertEqual(result["items"][0]["path"], "figure.png")
            worker.close.assert_called_once()
            self.cli(*self.gallery, "images", "--reference", "../other.png", ok=False)
            worker.dispatch.return_value["rows"][0]["path"] = str(self.base)
            self.cli(*self.gallery, "images", "blue", ok=False)
        self.install.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("PIL"),
                         "Visual worker dependencies not installed")
    def test_dorix_indexes_an_empty_gallery_offline_in_a_real_worker(self):
        # No images -> the lazy worker never needs to load Qwen or access the network.
        self.use("Dorix")
        state = dict(python=Path(sys.executable), models=self.base, source="test", verified=True)
        with patch("tracefs.visual.runtime_state", return_value=state), \
                patch("tracefs.visual.model_files_present", return_value=True):
            result = self.cli(*self.gallery, "index-images")
            self.assertTrue(result["complete"])
            self.assertEqual(result["total"], 0)
        indexes = self.home / "visual-qwen2b-v1"
        self.assertEqual(len(list(indexes.glob("*.sqlite3"))), 1)
        self.assertFalse((indexes / "directories.json").exists())
        self.install.assert_not_called()

    def test_cli_init_snapshot_archive_trace_and_relative_filter(self):
        self.assertTrue(self.cli(*self.library, "init")["created"])
        self.cli(*self.library, "init", ok=False)
        args = [*self.folder, *self.library]
        self.cli(*args, "snapshot", "--label", "refused", ok=False)
        self.cli(*args, "--allow", "snapshot", ok=False)
        self.cli(*args, "--allow-snapshot", "snapshot", "--label", str(self.base), ok=False)
        snap = self.cli(*args, "--allow-snapshot", "snapshot", "--label", "one")
        self.assertEqual(snap["files"], 2)
        with catalog.catalog(self.repo) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 1)
            record.record(db, "one", "run1", "chart.py", [], [], ["report.txt"])
            # Desktop path filtering keeps its existing absolute-path semantics.
            self.assertEqual(search.search(db, "path:private-source-root", count=True)["count"], 2)
        self.assertEqual(self.cli(*self.library, "archive", "path:private-source-root")["total"], 0)
        archived = self.cli(*self.library, "archive", "path:report", "--latest")
        self.assertEqual(archived["items"][0]["sha256"], self.digest)
        trace = self.cli(*self.library, "trace", self.digest)
        self.assertEqual(trace["successful_runs"], 1)
        self.assertEqual(trace["items"][1]["run"], "run1")
        self.cli(*self.library, "trace", "bad-digest", ok=False)
        self.cli(*self.library, "archive", "txt", "--limit", "51", ok=False)
        self.cli(*self.library, "trace", self.digest, "--offset", "-1", ok=False)
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE runs SET run=?", (str(self.base),))
        self.cli(*self.library, "trace", self.digest, ok=False)

    def test_init_refuses_links_and_nonempty_or_relative_destinations(self):
        self.cli("--repo", "relative-folder", "init", ok=False)
        self.cli("--repo", str(self.src), "init", ok=False)
        self.cli(*self.folder, *self.library, "init", ok=False)
        self.assertFalse((self.src / "catalog.sqlite3").exists())
        self.repo.mkdir()
        lstat = Path.lstat

        def junction(path):
            if path == self.repo:
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return lstat(path)

        with patch.object(Path, "lstat", junction):
            self.cli("--repo", str(self.repo / "child"), "init", ok=False)
        self.assertFalse(any(self.repo.iterdir()))
        self.assertTrue(self.cli(*self.library, "init")["created"])

    def test_managed_cli_follows_revocation_and_cannot_build_index(self):
        self.use("Ionix")
        self.cli(*self.library, "init")
        exe = self.base / "TraceFS-Agent.exe"
        exe.write_bytes(b"test")
        # The standalone builder uses AgentScope's canonical path. Windows
        # runners may expose TEMP via its 8.3 alias (e.g. RUNNER~1).
        gallery = AgentScope(home=self.home, gallery=self.src).gallery
        index = agent_cli.VisualSession(self.home, gallery=gallery).db_path()
        index.parent.mkdir(parents=True)
        index.touch()
        with patch.object(mcp_setup, "agent_exe", return_value=exe):
            state = mcp_setup.save(self.home, enabled=True, folder=str(self.src), repo=str(self.repo),
                                   gallery=str(self.src), snapshot=True)
            grant = json.loads(state["config"])["mcpServers"]["tracefs"]["args"]
            self.assertIn("tracefs_snapshot_create", self.cli(*grant, "edition")["tools"])
            self.cli(*grant, "index-images", ok=False)
            self.cli(*grant, "setup-visual", ok=False)
            self.cli(*grant, "snapshot", "--label", "granted")
            mcp_setup.handle(self.home, "revoke", skill_state=state["skill_state"], target="snapshot")
            self.cli(*grant, "snapshot", "--label", "refused", ok=False)
            self.assertEqual(self.cli(*grant, "archive", "report")["total"], 1)
            mcp_setup.handle(self.home, "revoke", skill_state=state["skill_state"], target="managed")
            self.cli(*grant, "archive", "report", ok=False)
            self.cli(*grant, "edition", ok=False)
        self.install.assert_not_called()

    def test_skipped_sample_suppresses_exception_paths(self):
        self.cli(*self.library, "init")
        response = dict(root=str(self.src), repo=str(self.repo), source=str(self.src),
                        skipped_sample=[dict(path="ok.txt", reason=str(self.base)),
                                        dict(path=str(self.base), reason="test")])
        with patch("tracefs.snapshot_service.create_snapshot", return_value=response):
            result = self.cli(*self.folder, *self.library, "--allow-snapshot", "snapshot")
        self.assertEqual([item["path"] for item in result["skipped_sample"]], ["ok.txt"])

    @unittest.skipUnless(os.name == "nt" and (ROOT / "runtime/tracefs-disk.exe").is_file(),
                         "Windows disk helper not installed")
    def test_files_uses_only_authorized_folder_and_cleans_up(self):
        (self.base / "outside-report.txt").write_text("unshared", encoding="utf8")
        result = self.cli(*self.folder, "files", "report")
        self.assertTrue(result["complete"])
        self.assertEqual([item["path"] for item in result["items"]], ["report.txt"])
        self.assertFalse(self.home.exists())
