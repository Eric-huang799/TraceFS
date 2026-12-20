"""Only metadata from explicitly invoked local inventory is returned."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tracefs import environment


class EnvironmentManifestTests(unittest.TestCase):
    def test_sorted_normalized_pairs_no_secrets_or_discovery_hooks(self):
        packages = [
            ("Z.Some_pkg", "1.4+cu128"),
            ("z-some-pkg", "1.4+cu128"),
            ("z-some-pkg", "2!0.1.0rc1.dev2"),
            ("A", "3.0.post1"),
            ("private", "file:///home/person/secrets"),
            ("https://token@example.invalid/project", "1.0"),
            ("private", "1.0\nX-Auth: hidden"),
            (None, "1.2"),
            ("broken", None),
        ]
        distributions = [SimpleNamespace(metadata={"Name": n, "Version": v,
                                                    "Home-page": "https://hidden@example.invalid"})
                         for n, v in packages]
        with patch.object(sys, "path", ["synthetic"]), \
             patch.dict(os.environ, SECRET_API_KEY="never-leak"), \
             patch.object(environment.metadata.MetadataPathFinder, "find_distributions",
                          return_value=distributions):
            result = environment.environment_manifest()
        self.assertEqual(set(result), {"python_version", "implementation", "os", "os_version",
                                       "architecture", "packages", "skipped"})
        self.assertEqual(result["packages"], [
            dict(name="a", version="3.0.post1"),
            dict(name="z-some-pkg", version="1.4+cu128"),
            dict(name="z-some-pkg", version="2!0.1.0rc1.dev2"),
        ])
        self.assertEqual(result["skipped"], 5)
        self.assertEqual(result["implementation"], sys.implementation.name)
        self.assertTrue(result["python_version"].startswith(f"{sys.version_info.major}."))
        for secret in ("never-leak", "hidden", "token", "home/person", "example.invalid"):
            self.assertNotIn(secret, json.dumps(result))

    def test_bad_metadata_and_paths_do_not_leak_errors_or_abort(self):
        class Broken:
            @property
            def metadata(self):
                raise ValueError(r"C:\private\path")

        def discover(context):
            if context.path == ["bad"]:
                raise OSError("private installation details")
            return [Broken(), SimpleNamespace(metadata={"Name": "test", "Version": "1.0"})]

        with patch.object(sys, "path", [r"\\server\share", "bad", "good"]), \
             patch.object(environment.metadata.MetadataPathFinder, "find_distributions",
                          side_effect=discover) as finder:
            result = environment.environment_manifest()
        self.assertEqual(finder.call_count, 2)
        self.assertEqual(result["skipped"], 3)
        self.assertEqual(result["packages"], [dict(name="test", version="1.0")])
        self.assertNotIn("private", json.dumps(result))

    def test_reads_real_distribution_without_importing_its_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            dist = folder / "tracefs_test_probe-1.0.dist-info"
            dist.mkdir()
            (dist / "METADATA").write_text(
                "Metadata-Version: 2.1\nName: tracefs_test_probe\nVersion: 1.0\n"
                "Author-email: secret@example.invalid\n\nprivate description", encoding="utf8")
            (folder / "tracefs_test_probe.py").write_text(
                "raise AssertionError('this module must not run')", encoding="utf8")
            with patch.object(sys, "path", [tmp]), \
                 patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
                result = environment.environment_manifest()
            self.assertEqual(result["packages"], [dict(name="tracefs-test-probe", version="1.0")])
            self.assertNotIn("tracefs_test_probe", sys.modules)
            text = json.dumps(result)
            for secret in (folder.name, "private", "secret@example.invalid"):
                self.assertNotIn(secret, text)
