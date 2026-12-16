import shutil
from .test_archive import Workspace, digest


class ExperimentCase(Workspace):
    def setUp(self):
        super().setUp()
        self.script = self.src / "plot.py"
        self.script.write_text(
            "from pathlib import Path\n"
            "value = Path('scores.csv').read_bytes() + Path('params').read_bytes()\n"
            "Path('loss.png').write_bytes(value)\n"
            "print('done')\n", encoding="utf-8")
        (self.src / "params").write_bytes(b"units")
        self.options = ("--script", "plot.py", "--input", "scores.csv",
                        "--config", "params", "--output", "loss.png")
        self.cmd = ("run", self.src, "--label", "V1", "--run", "A", *self.options)

    def test_declared_run_tracks_before_and_after_and_is_distinct_from_manual(self):
        original = self.script.read_bytes()
        first = self.cli(*self.cmd)
        self.assertEqual(first["status"], "success")
        self.assertEqual(first["verified_inputs"], 3)
        self.script.write_bytes(b"raise RuntimeError()\n")
        (self.src / "scores.csv").unlink()
        (self.src / "loss.png").unlink()
        hit = self.cli("trace", digest(b"42\nunits"))["runs"][0]
        self.assertEqual((hit["run"], hit["evidence"]), ("A", "observed"))
        self.assertLessEqual(hit["started"], hit["finished"])
        self.assertEqual({x["role"]: x["sha256"] for x in hit["files"]},
                         {"script": digest(original), "input": digest(b"42\n"),
                          "config": digest(b"units"), "output": digest(b"42\nunits")})
        self.cli("record", "V1", "--run", "B", *self.options)
        self.assertEqual([r["evidence"] for r in self.cli("trace", digest(b"42\nunits"))["runs"]],
                         ["observed", "manual"])
        self.assertEqual(len(self.cli("runs")["runs"]), 2)
        self.cli("restore", "V1", "--to", self.base / "out")
        self.assertEqual((self.base / "out" / "plot.py").read_bytes(), original)

    def test_failed_process_unchanged_output_and_mutated_input_excluded(self):
        self.snap("before")
        for i, script in enumerate((
            "raise SystemExit(7)",
            "print('stale output')",
            "from pathlib import Path\nPath('scores.csv').write_bytes(b'99\\n')\n"
            "Path('loss.png').write_bytes(b'invalid')",
        )):
            self.script.write_text(script, encoding="utf-8")
            self.cli("run", self.src, "--label", f"bad{i}", "--run", f"failed{i}",
                     *self.options, code=1)
        self.assertEqual([s["label"] for s in self.cli("list")["snapshots"]], ["before"])
        self.assertEqual(self.cli("trace", digest(b"old"))["runs"], [])
        self.assertEqual(self.cli("trace", digest(b"invalid"))["matches"], [])
        events = self.cli("runs")["runs"]
        self.assertEqual([r["status"] for r in events], ["failed"] * 3)
        self.assertTrue(all(r["error"] for r in events))

    def test_precheck_stops_duplicate_or_invalid_job_before_execution(self):
        self.cli(*self.cmd)
        self.script.write_text("from pathlib import Path\nPath('marker').touch()\n",
                               encoding="utf-8")
        for label, run, extra in (("V1", "other", []), ("other", "A", []),
                                  ("invalid", "C", ["--input", "../outside"]),
                                  ("missing", "D", ["--input", "notfound"])):
            self.cli("run", self.src, "--label", label, "--run", run,
                     *self.options, *extra, code=1)
        self.assertFalse((self.src / "marker").exists())

    def test_python_context_binds_a_rewritten_identical_output_and_propagates_errors(self):
        import tracefs
        options = dict(repo=self.repo, root=self.src, script="plot.py",
                       inputs=["scores.csv"], outputs=["loss.png"])
        with tracefs.experiment("A", label="V1", **options):
            fresh = self.src / "tmp"
            fresh.write_bytes(b"old")
            fresh.replace(self.src / "loss.png")
        with self.assertRaisesRegex(RuntimeError, "interrupt"):
            with tracefs.experiment("B", label="V2", **options):
                raise RuntimeError("interrupt")
        shutil.rmtree(self.src)
        self.assertEqual([r["run"] for r in self.cli("trace", digest(b"old"))["runs"]], ["A"])
        self.assertEqual({r["run"]: r["status"] for r in self.cli("runs")["runs"]},
                         {"A": "success", "B": "failed"})
