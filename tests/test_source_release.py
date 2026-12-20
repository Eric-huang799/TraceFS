"""Source ZIP boundaries for benchmark data, generated fixtures and Skills."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from winbuild import package_release as release


class SourceReleaseTests(unittest.TestCase):
    def test_generated_images_and_objects_stay_out_of_source_zip(self):
        report = "performance/final-2026-12-19/"
        keep = ["README.md", "docs/images/visual-search.png", "tracefs/version.py",
                "benchmarks/semantic_smoke.py", report + "REPORT.md",
                report + "charts/05-visual-throughput.png", report + "summary.csv",
                report + "standard/semantic_charts.out"]
        exclude = ["skills/tracefs/scripts/connection.py", "tests/test_skill_files.py",
                   "tests/skill_live.py", "benchmarks/skill_files.py"]
        for suite in ("semantic-charts", "semantic-trends"):
            base = report + "standard/" + suite + "/"
            keep.append(base + "result.json")
            exclude.append(base + "archive/maintenance.lock")
            for i in range(8):
                exclude.extend([base + f"charts/{i}.png", base + f"archive/objects/ab/{i:062x}"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = keep + exclude
            for name in names:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding="utf8")
            target = root / "source.zip"
            with patch.object(release, "ROOT", root), patch.object(release.subprocess, "run") as git:
                git.return_value.stdout = ("\0".join(names) + "\0").encode()
                count = release.build_source("test", target, build_info="local")
            self.assertEqual(count, len(keep))
            with zipfile.ZipFile(target) as archive:
                prefix = "TraceFS-test/"
                self.assertCountEqual(archive.namelist(), [prefix + n for n in keep + ["BUILD-INFO.txt"]])
                for name in keep:
                    self.assertEqual(archive.read(prefix + name), name.encode())

    def test_filter_is_scoped_to_performance_and_survives_date_changes(self):
        self.assertFalse(release.include_source("performance/semantic-trends/archive/objects/ff/1"))
        self.assertFalse(release.include_source("performance/new/run/semantic-charts/charts/nested/img.png"))
        self.assertTrue(release.include_source("performance/new/run/charts/summary.png"))
        self.assertTrue(release.include_source("docs/semantic-trends/charts/example.png"))
        self.assertTrue(release.include_source("performance/new/run/semantic-trends/archive-summary.csv"))
