from .test_archive import Workspace, digest


class DesktopCase(Workspace):
    def test_search_retains_quoted_phrase_and_accepts_quoted_absolute_filename(self):
        one = self.src / "loss curve.png"
        one.write_bytes(b"near")
        (self.src/"curve loss.png").write_bytes(b"other")
        self.snap()
        model = self.view()
        found = model.lookup(self.repo, '"loss curve"')
        self.assertEqual([r["path"] for r in found["rows"]], [one.name])
        self.assertEqual(model.lookup(self.repo, f'"{one}"')["hit"]["sha256"], digest(b"near"))

    def view(self):
        from tracefs import ui_model
        return ui_model

    def test_choose_exact_version_and_restore_only_that_path(self):
        self.snap("old")
        (self.src / "loss.png").write_bytes(b"changed")
        self.snap("new")
        model = self.view()
        results = model.lookup(self.repo, "loss ext:png")
        self.assertEqual([r["label"] for r in results["rows"]], ["new", "old"])
        picked = results["rows"][1]
        target = self.base / "恢复"
        plan = model.recover(self.repo, picked, target, False, True)
        self.assertEqual(plan["paths"], ["loss.png"])
        self.assertFalse(target.exists())
        model.recover(self.repo, picked, target, False, False)
        self.assertEqual((target/"loss.png").read_bytes(), b"old")
        with self.assertRaises(ValueError):
            model.recover(self.repo, picked, target, False, False)

    def test_file_hash_matches_and_unknown_never_falls_back_to_names(self):
        self.snap("V1")
        self.cli("record","V1","--run","L07","--script","plot.py","--output","loss.png")
        self.cli("record","V1","--run","W02","--script","plot.py","--output","loss.png")
        report = self.base/"报告 副本.png"
        report.write_bytes(b"old")
        model = self.view()
        from_path = model.lookup(self.repo, str(report))
        self.assertEqual(from_path["rows"], model.lookup(self.repo, digest(b"old"))["rows"])
        self.assertEqual([r["run"] for r in from_path["hit"]["runs"]], ["L07","W02"])
        report.unlink()
        with self.assertRaises(ValueError):
            model.lookup(self.repo, str(report), file=True)
        self.assertEqual(model.lookup(self.repo, digest(b"unknown"))["rows"], [])
        self.assertEqual(model.lookup(self.repo, "", page=1, limit=2)["total"], 3)
        self.assertEqual(len(model.lookup(self.repo, "", page=1, limit=2)["rows"]), 1)

    def test_restore_tied_to_visible_content_even_if_repo_swapped(self):
        self.snap("V1")
        model = self.view()
        picked = model.lookup(self.repo, "loss")["rows"][0]
        self.repo = self.base / "second"
        (self.src/"loss.png").write_bytes(b"other")
        self.snap("V1")
        with self.assertRaises(ValueError):
            model.recover(self.repo, picked, self.base / "out", True, True)
