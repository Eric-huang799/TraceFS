"""Successful run records form a content-addressed lineage graph."""
from .test_archive import Workspace, digest
from tracefs import catalog, lineage


class LineageCase(Workspace):
    def setUp(self):
        super().setUp()
        self.files = {
            "raw.csv": b"raw-1\n",
            "preprocess.py": b"print('preprocess')\n",
            "config.json": b'{"seed": 1}\n',
            "processed.csv": b"processed-1\n",
            "train.py": b"print('train')\n",
            "model.pth": b"model-1",
            "evaluate.py": b"print('evaluate')\n",
            "metrics.csv": b"metric-1\n",
            "plot.py": b"print('plot')\n",
            "result.png": b"png-1",
            "failed.png": b"png-failed",
        }
        for name, data in self.files.items():
            (self.src / name).write_bytes(data)
        self.snap()
        self.record("R1", "preprocess.py", "--input", "raw.csv",
                    "--config", "config.json", "--output", "processed.csv")
        self.record("R2", "train.py", "--input", "processed.csv", "--output", "model.pth")
        self.record("R3", "evaluate.py", "--input", "model.pth", "--output", "metrics.csv")
        self.record("R4", "plot.py", "--input", "metrics.csv", "--output", "result.png")
        self.record("R5", "plot.py", "--input", "raw.csv", "--output", "failed.png",
                    "--status", "failed")

    def record(self, run, script, *args):
        return self.cli("record", "V1", "--run", run, "--script", script, *args)

    def test_upstream_reaches_raw_data_and_ignores_failed_runs(self):
        result = self.cli("lineage", str(self.src / "result.png"), "--direction", "upstream")
        upstream = {n["name"] for n in result["nodes"] if n["depth"] > 0}
        self.assertEqual(upstream, {
            "metrics.csv", "plot.py", "model.pth", "evaluate.py", "train.py",
            "processed.csv", "preprocess.py", "raw.csv", "config.json",
        })
        self.assertNotIn("failed.png", upstream)
        self.assertEqual(result["sha256"], digest(self.files["result.png"]))
        self.assertEqual(result["nodes"][0]["sha256"], result["sha256"])
        self.assertEqual(result["nodes"][0]["depth"], 0)
        self.assertEqual({e["run"] for e in result["edges"]}, {"R1", "R2", "R3", "R4"})
        self.assertTrue(all(e["target_path"] != "failed.png" for e in result["edges"]))

    def test_depth_limits_direct_dependencies(self):
        direct = self.cli("lineage", str(self.src / "result.png"),
                          "--direction", "upstream", "--depth", "1")
        self.assertEqual({n["name"] for n in direct["nodes"] if n["depth"] > 0},
                         {"metrics.csv", "plot.py"})
        self.assertEqual({e["run"] for e in direct["edges"]}, {"R4"})

    def test_descendants_find_affected_outputs_and_depth(self):
        down = self.cli("lineage", str(self.src / "raw.csv"), "--direction", "downstream")
        names = {n["name"] for n in down["nodes"] if n["depth"] > 0}
        self.assertEqual(names, {"processed.csv", "model.pth", "metrics.csv", "result.png"})
        depths = {n["name"]: n["depth"] for n in down["nodes"]}
        self.assertEqual(depths["processed.csv"], 1)
        self.assertEqual(depths["model.pth"], 2)
        self.assertEqual(depths["metrics.csv"], 3)
        self.assertEqual(depths["result.png"], 4)
        with catalog.catalog(self.repo) as db:
            affected = lineage.find_affected_outputs(db, digest(self.files["raw.csv"]))
            self.assertEqual({n["name"] for n in affected}, names)

    def test_compare_reports_common_and_unique_ancestors(self):
        with catalog.catalog(self.repo) as db:
            result = lineage.compare_lineage(
                db, digest(self.files["metrics.csv"]), digest(self.files["result.png"]))
        common = {n["name"] for n in result["common"]}
        self.assertIn("metrics.csv", common)
        self.assertIn("raw.csv", common)
        self.assertEqual(result["only_a"], [])
        self.assertEqual({n["name"] for n in result["only_b"]}, {"plot.py", "result.png"})

    def test_failed_run_has_no_lineage(self):
        failed = self.cli("lineage", str(self.src / "failed.png"))
        self.assertEqual([n for n in failed["nodes"] if n["depth"] > 0], [])
        self.assertEqual(failed["edges"], [])

    def test_mermaid_output_contains_nodes_and_run_edges(self):
        result = self.cli("lineage", str(self.src / "result.png"),
                          "--direction", "upstream", "--mermaid")
        source = result["mermaid"]
        self.assertTrue(source.startswith("flowchart LR"))
        self.assertIn("result.png", source)
        self.assertIn("R4", source)
        self.assertIn("classDef query", source)

    def test_public_helpers_match_cli(self):
        with catalog.catalog(self.repo) as db:
            up = lineage.trace_ancestors(db, digest(self.files["result.png"]))
            self.assertEqual(len(up), 9)
            down = lineage.trace_descendants(db, digest(self.files["raw.csv"]))
            self.assertEqual({n["name"] for n in down},
                             {"processed.csv", "model.pth", "metrics.csv", "result.png"})
