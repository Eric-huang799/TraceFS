import csv
import json
import subprocess
import sys

from .test_archive import PROJECT, Workspace


class BenchmarkCase(Workspace):
    def test_run_cost_smoke_keeps_the_output_identical(self):
        out = self.base / "cost"
        p = subprocess.run([sys.executable, "-B", "-S", "-m", "benchmarks.run_cost",
                            "--out", out, "--smoke"], cwd=PROJECT, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr)
        with (out / "run.csv").open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual({r['mode'] for r in rows}, {"script","record"})
        self.assertEqual(len({r["sha256"] for r in rows}), 1)

    def test_index_checks_return_ids_and_attribution_truth(self):
        out = self.base / "index"
        p = subprocess.run([sys.executable, "-B", "-S", "-m", "benchmarks.index",
                            "--out", out, "--smoke"], cwd=PROJECT, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=40)
        self.assertEqual(p.returncode, 0, p.stderr)
        with (out / "index.csv").open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertTrue({"sha_lookup", "substring", "trace", "path", "run", "cli"}
                        <= {r["phase"] for r in rows})
        report = json.loads((out / "accuracy.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report), 24)
        self.assertTrue(all(x["trace"] == x["expected"] for x in report))
        self.assertTrue(any(len(x["expected"]) == 2 for x in report))
        self.assertTrue(any(len(x["expected"]) == 0 for x in report))

    def test_smoke_uses_real_files_and_counts_all_three_snapshots(self):
        out = self.base / "metrics"
        result = subprocess.run([sys.executable, "-B", "-m", "benchmarks.disk", "--smoke",
                                 "--out", out], cwd=PROJECT, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        with (out / "disk.csv").open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertTrue(all(float(r["ms"]) > 0 for r in rows))
        by = {r["phase"]: r for r in rows}
        self.assertEqual(int(by["rescan"]["added"]), 0)
        self.assertEqual(int(by["restore"]["verified"]), int(by["restore"]["n"]))
        self.assertEqual(int(by["update"]["added"]), int(by["update"]["changed"])*4096)
        self.assertTrue(json.loads((out/"disk.json").read_text(encoding="utf-8"))["complete"])
