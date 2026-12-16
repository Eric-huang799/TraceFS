"""Only recorded output versions of successful runs can explain a result."""
from .test_archive import Workspace, digest


class RunCase(Workspace):
    def record(self, label, run, *extra, code=0):
        return self.cli("record", label, "--run", run, "--script", "plot.py",
                        "--input", "scores.csv", "--output", "loss.png", *extra, code=code)

    def test_backfill_uses_old_script_and_retains_both_candidates(self):
        self.snap("V1", "--env", "local-A")
        (self.src / "plot.py").write_bytes(b"print(2)\n")
        (self.src / "loss.png").write_bytes(b"new")
        self.snap("V2", "--env", "local-A")
        self.record("V1", "L07")
        self.record("V2", "L08")
        old = self.cli("trace", digest(b"old"))
        self.assertEqual([r["run"] for r in old["runs"]], ["L07"])
        roles = {r["role"]: (r["path"], r["sha256"]) for r in old["runs"][0]["files"]}
        self.assertEqual(roles, {
            "script": ("plot.py", digest(b"print(1)\n")),
            "input": ("scores.csv", digest(b"42\n")),
            "output": ("loss.png", digest(b"old")),
        })
        self.assertEqual(self.cli("trace", digest(b"new"))["runs"][0]["run"], "L08")
        self.assertEqual(self.cli("trace", digest(b"42\n"))["runs"], [])
        self.src = self.base / "peer"
        self.src.mkdir()
        for name, data in self.v1.items():
            (self.src / name).write_bytes(data)
        (self.src / "params.json").write_text("{}", encoding="utf-8")
        self.snap("W1", "--env", "local-B")
        self.record("W1", "W02", "--config", "params.json")
        hits = self.cli("trace", digest(b"old"))["runs"]
        self.assertEqual([(r["run"], r["environment"]) for r in hits],
                         [("L07", "local-A"), ("W02", "local-B")])
        self.assertIn("config", {f["role"] for f in hits[1]["files"]})

    def test_failed_or_invalid_run_cannot_be_a_source(self):
        self.snap()
        self.record("V1", "failure", "--status", "failed")
        self.record("V1", "retry", "--input", "missing.csv", code=1)
        self.assertEqual(self.cli("trace", digest(b"old"))["runs"], [])
        self.record("V1", "retry")
        self.record("V1", "retry", code=1)
        hits = self.cli("trace", digest(b"old"))["runs"]
        self.assertEqual([r["run"] for r in hits], ["retry"])
