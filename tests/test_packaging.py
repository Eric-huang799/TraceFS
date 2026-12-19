"""The Python core can be installed and invoked without the Windows build tree."""
import tomllib
import unittest
from pathlib import Path

from tracefs import cli


ROOT = Path(__file__).resolve().parents[1]


class PackagingCase(unittest.TestCase):
    def setUp(self):
        self.data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_console_entry_and_optional_groups(self):
        project = self.data["project"]
        self.assertEqual(project["name"], "tracefs")
        self.assertEqual(project["requires-python"], ">=3.12")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["scripts"]["tracefs"], "tracefs.cli:main")
        self.assertTrue(callable(cli.main))
        self.assertEqual(project["optional-dependencies"]["agent"],
                         ["mcp==1.26.0", "pydantic>=2.11,<3"])
        self.assertIn("visual", project["optional-dependencies"])
        self.assertIn("dev", project["optional-dependencies"])

    def test_runtime_json_files_are_package_data(self):
        package = self.data["tool"]["setuptools"]["package-data"]["tracefs"]
        self.assertIn("*.json", package)
        for name in ("visual_install.json", "visual_model.json"):
            self.assertTrue((ROOT / "tracefs" / name).is_file(), name)
