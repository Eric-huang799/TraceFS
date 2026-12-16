"""Service-level regressions using disposable libraries and a synthetic WSL stream."""
from tracefs import catalog, record, wsl
from tracefs.experiment import declaration
from tracefs.workbench import Session
from hashlib import sha256
from pathlib import Path
import io
import json

import tempfile
import unittest


def line(**fields):
    return json.dumps(fields).encode("ascii") + b"\n"


class DesktopAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tracefs-review-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.src = self.base / "source"
        self.src.mkdir()
        self.repo = self.base / "library"
        self.dest = self.base / "recovered"
        self.ui = Session(self.base / "profile")

    def invoke(self, op, **args):
        request = dict(id=1, op=op, args=args)
        return self.ui.respond(json.dumps(request).encode("ascii"))

    def call(self, op, **args):
        response = self.invoke(op, **args)
        self.assertNotIn("error", response, response.get("error"))
        return response["data"]

    def fixtures(self):
        (self.src / "image.bin").write_bytes(b"unchanged")
        settings = self.src / "params.json"
        for repo, n in ((self.repo, 1), (self.base / "second", 2)):
            settings.write_bytes(json.dumps(dict(n=n)).encode())
            catalog.snapshot(repo, self.src, "V1")
        self.call("open", path=str(self.repo))
        return self.call("find", text="image.bin")["rows"][0]

    def test_preview_must_bind_the_whole_manifest(self):
        row = self.fixtures()
        plan = self.call("plan", item=row, target=str(self.dest), whole=True)
        self.assertEqual(plan["count"], 2)
        self.assertTrue(plan["token"])
        self.assertFalse(self.dest.exists())
        # Both paths are temporary, under the same private directory.
        self.repo.rename(self.base / "saved")
        (self.base / "second").rename(self.repo)
        reply = self.invoke("apply", token=plan["token"])
        content = None
        if (self.dest / "params.json").is_file():
            content = (self.dest / "params.json").read_bytes()
        count = reply.get("data", {}).get("verified")
        self.assertFalse(self.dest.exists(), f"stale plan wrote {content!r}, verified={count}")
        self.assertIn("error", reply)

    def test_reopen_revokes_plan_and_token_is_single_use(self):
        row = self.fixtures()
        args = dict(item=row, target=str(self.dest), whole=False)
        token = self.call("plan", **args)["token"]
        self.call("open", path=str(self.repo))
        self.assertIn("error", self.invoke("apply", token=token))
        self.assertFalse(self.dest.exists())
        token = self.call("plan", **args)["token"]
        self.assertEqual(self.call("apply", token=token)["verified"], 1)
        self.assertEqual((self.dest / "image.bin").read_bytes(), b"unchanged")
        self.assertIn("error", self.invoke("apply", token=token))

    def pair(self):
        data = line(root="/tmp/tracefs-review")
        for name, content in [(r"notes\report.txt", b"flat"),
                              ("notes/report.txt", b"nested"), ("plot.py", b"pass")]:
            data += line(path=name, size=len(content), saved=True)
            data += content + line(sha256=sha256(content).hexdigest())
        wsl.receive(self.repo, io.BytesIO(data + line(done=True)), "U",
                    "wsl:Fixture", 1024, None, lambda: None)
        self.call("open", path=str(self.repo))

    def test_selected_bytes_or_no_restore(self):
        self.pair()
        row = self.call("find", text=sha256(b"flat").hexdigest())["rows"][0]
        self.assertEqual(row["path"], r"notes\report.txt")
        self.assertEqual(self.call("inspect", item=row)["preview"]["text"], "flat")
        preview = self.invoke("plan", item=row, target=str(self.dest), whole=False)
        self.assertFalse(self.dest.exists())
        if "error" in preview or preview["data"]["issues"]:
            return
        result = self.invoke("apply", token=preview["data"]["token"])
        if "error" in result:
            self.assertFalse(self.dest.exists())
            return
        files = [p.read_bytes() for p in self.dest.rglob("*") if p.is_file()]
        self.assertEqual(files, [b"flat"], "selected content differs from restored content")
        self.assertEqual(preview["data"]["paths"], [row["path"]], "preview changed identity")

    def test_manual_record_does_not_rebind_output(self):
        self.pair()
        try:
            with catalog.catalog(self.repo) as db:
                record.record(db, "U", "manual", "plot.py", [], [], [r"notes\report.txt"])
        except ValueError:
            return
        with catalog.catalog(self.repo) as db:
            self.assertEqual(record.sources(db, sha256(b"nested").hexdigest()), [],
                             "a different output acquired the manual run")
            self.assertEqual(len(record.sources(db, sha256(b"flat").hexdigest())), 1)

    def test_linux_declaration_keeps_literal_backslashes_or_rejects(self):
        try:
            job = declaration("test", "plot.py", [], [], [r"notes\report.txt"], linux=True)
        except ValueError:
            return
        self.assertEqual(job["roles"]["outputs"], [r"notes\report.txt"])

    def test_distinct_environments_can_share_a_run_number(self):
        (self.src / "plot.py").write_bytes(b"pass")
        (self.src / "loss.png").write_bytes(b"same")
        for env in ["A", "B"]:
            catalog.snapshot(self.repo, self.src, env, env)
            with catalog.catalog(self.repo) as db:
                record.record(db, env, "R1", "plot.py", [], [], ["loss.png"])
        self.call("open", path=str(self.repo))
        row = self.call("find", text="loss.png")["rows"][0]
        runs = self.call("inspect", item=row)["runs"]
        self.assertCountEqual([(r["environment"],r["run"]) for r in runs],
                              [("A","R1"),("B","R1")])
