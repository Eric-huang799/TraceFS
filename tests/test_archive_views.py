"""Cross-entry-point checks for the archive inspection and protection workflows."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tracefs import agent_cli, bundled, catalog, cli, store
from tracefs.workbench import Session
from winbuild.check_assets import generate


class ArchiveViews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = bundled.prepare(self.base / "archive", generate(self.base))
        self.session = Session(self.base / "profile")
        self.addCleanup(self.session.stopProtection)
        self.session.open(self.repo)

    def rpc(self, op, **args):
        response = self.session.respond(json.dumps(dict(op=op, id=10, args=args)))
        self.assertEqual(response["id"], 10)
        self.assertNotIn("error", response)
        json.dumps(response)
        return response["data"]

    def task(self, op, **args):
        state = self.rpc(op, **args)
        end = time.monotonic() + 6
        while state["busy"] and time.monotonic() < end:
            time.sleep(.02)
            state = self.rpc("taskStatus")
        self.assertFalse(state["busy"])
        self.assertFalse(state["error"], state)
        return state["result"]

    def cli(self, *args, code=0):
        buf = StringIO()
        with patch("sys.argv", ["tracefs", "--json", "--repo", str(self.repo), *args]), redirect_stdout(buf):
            self.assertEqual(cli.main(), code, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_archive_comparison_and_verified_restore_of_older_version(self):
        result = self.task("compareAsync", before="V1", after="V2")
        self.assertEqual(result, self.cli("diff", "V1", "V2"))
        rows = self.rpc("fileHistory", label="V2", path="plot.py")["rows"]
        self.assertEqual(rows, self.cli("history", "V2", "plot.py")["rows"])
        self.assertEqual([r["label"] for r in rows], ["V2", "V1"])
        item = rows[1]
        detail = self.rpc("versionDetail", label="V1", path="plot.py", sha256=item["sha256"])
        self.assertIn("#087F87", detail["preview"]["text"])
        target = self.base / "restored"
        ticket = self.session.plan(detail["item"], str(target), False)
        self.assertEqual(self.session.apply(ticket["token"])["verified"], 1)
        self.assertEqual(store.sha256(target / "plot.py"), item["sha256"])
        with self.assertRaises(ValueError):
            self.session.versionDetail("V2", "plot.py", item["sha256"])

    def test_lineage_materials_and_document_search(self):
        row = self.cli("history", "V1", "loss.png")["rows"][-1]
        self.assertEqual(self.rpc("relations", sha256=row["sha256"], direction="upstream")["total"], 4)
        self.assertEqual(self.task("checkRunAsync", label="V1", run="L07"), self.cli("check-run", "V1", "L07"))
        matches = self.task("documentsAsync", label="V1", query="COLOR")
        self.assertEqual(matches, self.cli("grep", "V1", "COLOR"))
        self.assertEqual(matches["rows"][0]["path"], "plot.py")

    def test_health_detects_damage_even_with_no_issue_samples(self):
        self.assertTrue(self.task("healthAsync")["healthy"])
        row = self.cli("history", "V1", "plot.py")["rows"][-1]
        store.object_path(self.repo, row["sha256"]).write_bytes(b"changed")
        data = self.cli("health", "--limit", "0", code=1)
        self.assertFalse(data["healthy"])
        self.assertEqual(data["issues"], [])
        self.assertEqual(data["corrupt"], 1)
        self.assertFalse(self.cli("check-run", "V1", "L07", code=1)["inputs_ready"])

    def test_only_explicit_environment_export_and_no_overwrite(self):
        path = self.base / "environment.json"
        with patch("tracefs.environment.environment_manifest", return_value={"packages": []}):
            self.cli("environment", "--out", str(path))
        self.cli("environment", "--out", str(path), code=1)
        self.assertEqual(json.loads(path.read_text("utf8")), {"packages": []})

    def test_protection_bound_to_one_database(self):
        src = self.base / "data"
        src.mkdir()
        (src/"x").write_bytes(b"new material")
        result = self.task("createAsync", repo=str(self.repo), source=str(src), label="mini", maxMiB=0)
        self.assertEqual(result["index_only"], 1)
        self.assertFalse(self.cli("protect", str(src))["changed"])
        self.rpc("protect", action="start", source=str(src), minutes=1)
        self.session.open(self.repo)
        self.assertTrue(self.rpc("protect")["active"])
        other = self.base / "other"
        catalog.snapshot(other, src, "other")
        self.session.open(other)
        self.assertFalse(self.rpc("protect")["active"])

    def test_agent_cli_scoped_three_queries_never_emit_root(self):
        row = self.cli("history", "V1", "loss.png")["rows"][-1]
        for cmd in (["diff", "V1", "V2"], ["history", "V1", "loss.png"], ["lineage", row["sha256"]]):
            with self.subTest(command=cmd):
                buf = StringIO()
                with redirect_stdout(buf):
                    code = agent_cli.main(["--repo", str(self.repo), *cmd])
                self.assertEqual(code, 0)
                result = json.loads(buf.getvalue())
                self.assertGreater(len(result["items"]), 0)
                self.assertNotIn(self.base.name, str(result))
