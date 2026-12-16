"""Relational checks adapted to a fixed file-only collection."""
import shutil

from .test_archive import Workspace, digest


class SearchCase(Workspace):
    def setUp(self):
        super().setUp()
        for name in ["Loss curve.PNG", "raw/curve loss.png", "raw/loss backup.png", "raw/café.txt",
                     "loss.txt", "noise.png", "v1.csv", "v12.csv", "under_score", "100%"]:
            path = self.src / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(name.encode("utf-8"))
        self.snap("V1", "--env", "local-A")

    def search(self, expr, *args):
        return self.cli("search", expr, *args)["candidates"]

    def paths(self, expr):
        return {r["path"] for r in self.search(expr)}

    def test_pipe_has_higher_precedence_than_space(self):
        self.assertEqual(self.paths("loss curve|ext:txt"),
                         {"Loss curve.PNG", "raw/curve loss.png", "loss.txt"})
        self.assertEqual(self.paths("curve | ext:txt loss"), self.paths("loss curve|ext:txt"))
        self.assertEqual(self.paths("loss !curve ext:png"), {"loss.png", "raw/loss backup.png"})
        self.assertEqual(self.paths('file:"loss curve"'), {"Loss curve.PNG"})

    def test_empty_complement_union_and_stable_pages(self):
        all_files = self.search("")
        self.assertEqual(len(all_files), 13)
        self.assertEqual(self.search("*"), all_files)
        self.assertEqual(self.search("", "--limit", "3", "--offset", "2"), all_files[2:5])
        self.assertEqual(self.paths("!loss"), self.paths("") - self.paths("loss"))
        self.assertEqual(self.paths("loss|ext:png"), self.paths("loss") | self.paths("ext:png"))
        self.assertEqual(self.cli("search", "ext:png;csv", "--count"), {"count": 8})

    def test_only_path_filter_considers_directories_and_index_works_offline(self):
        shutil.rmtree(self.src)
        shutil.rmtree(self.repo / "objects")
        self.assertEqual(self.paths("raw"), set())
        self.assertEqual(self.paths("path:raw/ ext:png !backup"), {"raw/curve loss.png"})
        self.assertEqual(self.paths("CAFÉ"), {"raw/café.txt"})
        self.assertEqual(self.paths("v?.csv"), {"v1.csv"})
        self.assertEqual(self.paths("*_*"), {"under_score"})
        self.assertEqual(self.paths("%"), {"100%"})
        self.assertEqual(self.paths("*.PNG"), self.paths("ext:png"))

    def test_search_distinguishes_snapshot_run_and_environment(self):
        self.cli("record", "V1", "--run", "L07", "--script", "plot.py",
                 "--input", "scores.csv", "--output", "loss.png")
        (self.src / "loss.png").write_bytes(b"new")
        self.snap("V2", "--env", "local-A")
        old = self.search("snap:V1 env:local-A run:L07")
        self.assertEqual([(r["label"], r["path"], r["sha256"]) for r in old],
                         [("V1", "loss.png", digest(b"old"))])
        self.assertEqual(self.search("run:L07", "--latest"), [])
        self.assertEqual(self.search("env:local-B"), [])
        latest = self.search("file:loss.png !curve", "--latest")
        self.assertEqual([(r["label"], r["sha256"]) for r in latest], [("V2", digest(b"new"))])

    def test_invalid_syntax_does_not_silently_match(self):
        for expr in ('"loss', "loss|", "|plot", "!", "badfield:abc"):
            with self.subTest(expr=expr):
                self.assertIn("error", self.cli("search", expr, code=1))
