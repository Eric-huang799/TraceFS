"""Portable reproducibility fixtures use only synthetic local libraries."""

import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tracefs import catalog, environment, health, record, reproduction, store
from tracefs.ops import OperationCancelled


def inventory():
    return {
        "python_version": "3.12.1",
        "implementation": "cpython",
        "os": "Windows",
        "os_version": "10.0.1",
        "architecture": "x86_64",
        "skipped": 0,
        "packages": [{"name": "some_pkg", "version": "1.1+gpu"}, {"name": "utils", "version": "2.0"}],
    }


def encode(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.repo = self.tmp / "repo"
        self.source = self.tmp / "work"
        self.target = self.tmp / "复现材料"
        self.env = "meta/tracefs-environment.json"
        self.files = {
            "run.py": b"raise AssertionError('must not execute')",
            "data/样本.bin": b"\x00\xffinput",
            "config.json": b'{"lr":0.2}',
            "unrelated": b"never include unrelated files",
            "result": b"original output",
            self.env: encode(inventory()),
        }

    def archive(self, *, configs=None, limit=4096, inputs=None):
        for name, raw in self.files.items():
            path = self.source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(raw)
        catalog.snapshot(self.repo, self.source, "s1", limit=limit)
        with catalog.catalog(self.repo) as db:
            record.record(
                db,
                "s1",
                "试验",
                "run.py",
                inputs or ["data/样本.bin"],
                configs if configs is not None else ["config.json", self.env],
                ["result"],
            )

    def check(self):
        return reproduction.check_run(self.repo, "s1", "试验")

    def export(self, **kwargs):
        return reproduction.export_run(self.repo, "s1", "试验", self.target, **kwargs)

    def compare(self, **kwargs):
        return reproduction.compare_run_environment(self.repo, "s1", "试验", **kwargs)

    def rewrite(self, update):
        path = self.target / "manifest.json"
        data = json.loads(path.read_bytes())
        update(data)
        raw = encode(data)
        path.write_bytes(raw)
        (self.target / "manifest.sha256").write_bytes((sha(raw) + "  manifest.json\n").encode())

    def test_offline_portable_run_preserves_bytes_ignores_unrelated_never_executes(self):
        self.archive(inputs=["data/样本.bin", "config.json"])
        shutil.rmtree(self.source)
        store.object_path(self.repo, sha(self.files["result"])).unlink()
        info = self.check()
        self.assertEqual(info["environment_file"], self.env)
        self.assertEqual(info["packages"], 2)
        self.assertEqual(info["environment_status"], "available")
        with (
            patch("subprocess.Popen", side_effect=AssertionError("never launch anything")),
            patch.object(environment, "environment_manifest", side_effect=AssertionError("no scan")),
        ):
            result = self.export(expected=info["export_key"])
        self.assertEqual(result["project_files"], 4)
        self.assertTrue(result["environment_saved"])
        manifest = json.loads((self.target / "manifest.json").read_bytes())
        self.assertNotIn(self.tmp.name, str(manifest))
        self.assertEqual(
            manifest["expected_outputs"],
            [
                {
                    "path": "result",
                    "size": len(self.files["result"]),
                    "sha256": sha(self.files["result"]),
                }
            ],
        )
        self.assertEqual(
            set(
                next(row for row in manifest["files"] if row["path"] == "project/config.json")[
                    "roles"
                ]
            ),
            {"input", "config"},
        )
        for name in self.files:
            path = self.target / "project" / name
            if name in ("result", "unrelated"):
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_bytes(), self.files[name])
        self.assertEqual((self.target / "environment.json").read_bytes(), self.files[self.env])
        self.assertIn("some-pkg==1.1+gpu", (self.target / "requirements.txt").read_text())
        self.assertIn("手动", (self.target / "REPRODUCE.txt").read_text(encoding="utf-8"))
        shutil.rmtree(self.repo)
        moved = self.target.rename(self.tmp / "moved")
        verified = reproduction.verify_bundle(moved, expected=result["manifest_sha256"])
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["verified"], result["files"])
        self.assertEqual(verified["files"], 7)

    def test_only_linked_archived_config_can_supply_environment(self):
        self.archive(configs=["config.json"])
        self.assertEqual(self.check()["environment_status"], "missing")
        with self.assertRaises(ValueError):
            self.compare()
        with patch.object(environment, "environment_manifest", side_effect=AssertionError("no scan")):
            result = self.export()
        self.assertFalse(result["environment_saved"])
        self.assertFalse((self.target / "requirements.txt").exists())
        self.assertFalse((self.target / "environment.json").exists())
        self.assertTrue(reproduction.verify_bundle(self.target)["valid"])

    def test_multiple_inventories_never_pick_arbitrary_one(self):
        self.files["env2.json"] = encode(dict(inventory(), python_version="3.10"))
        self.archive(configs=["env2.json", self.env])
        self.assertEqual(self.check()["environment_status"], "ambiguous")
        self.assertFalse(self.export()["environment_saved"])

    def test_untrusted_metadata_cannot_generate_installer_input(self):
        self.files[self.env] = encode(
            dict(
                inventory(),
                packages=[
                    {"name": "valid", "version": "1.0\n--extra-index-url https://example.invalid"}
                ],
            )
        )
        self.archive()
        self.assertEqual(self.check()["environment_status"], "invalid")
        self.assertFalse(self.export()["environment_saved"])
        self.assertFalse((self.target / "requirements.txt").exists())
        with self.assertRaises(ValueError):
            environment.parse_environment(b'{"packages":[],"packages":[]}')
        with self.assertRaises(ValueError):
            environment.parse_environment(encode(dict(inventory(), extra="private")))
        with self.assertRaises(ValueError):
            environment.parse_environment(b" " * (environment.MAX_BYTES + 1))

    def test_duplicate_normalized_distributions_are_not_pinned(self):
        source = inventory()
        source["packages"].append({"name": "Some.pkg", "version": "1.5"})
        self.files[self.env] = encode(source)
        self.archive()
        result = self.export()
        self.assertTrue(any("多个版本" in message for message in result["warnings"]))
        pins = (self.target / "requirements.txt").read_text().splitlines()
        self.assertEqual([p for p in pins if not p.startswith("#")], ["utils==2.0"])

    def test_compare_archived_inventory_with_external_json_and_running_interpreter(self):
        self.archive()
        (self.source / self.env).write_bytes(b"{}")
        data = inventory()
        data.update(
            python_version="3.12.2",
            skipped=2,
            packages=[{"name": "SOME.pkg", "version": "1.2"}, {"name": "other", "version": "1.0"}],
        )
        candidate = self.tmp / "candidate.json"
        candidate.write_bytes(encode(data))
        with patch.object(environment, "environment_manifest", side_effect=AssertionError("no scan")):
            result = self.compare(candidate=candidate, expected=self.check()["export_key"])
        self.assertFalse(result["matching"])
        self.assertEqual(result["missing"], [{"name": "utils", "version": "2.0"}])
        self.assertEqual(result["extra"], [{"name": "other", "version": "1.0"}])
        self.assertEqual(
            result["changed"], [{"name": "some-pkg", "expected": "1.1+gpu", "actual": "1.2"}]
        )
        self.assertEqual(
            result["runtime"], [{"name": "python_version", "expected": "3.12.1", "actual": "3.12.2"}]
        )
        self.assertTrue(any("跳过" in w for w in result["warnings"]))
        with patch.object(
            environment,
            "environment_manifest",
            return_value=environment.parse_environment(self.files[self.env]),
        ):
            self.assertTrue(self.compare()["matching"])
        with patch("sys.frozen", True, create=True), self.assertRaises(ValueError):
            self.compare()
        candidate.write_bytes(b"not JSON")
        with self.assertRaises(ValueError):
            self.compare(candidate=candidate)

    def test_stale_approval_and_changed_library_rejected(self):
        self.archive()
        key = self.check()["export_key"]
        with catalog.catalog(self.repo) as db:
            db.execute("UPDATE library_info SET identity=?", ("other",))
        with self.assertRaises(ValueError):
            self.export(expected=key)
        with self.assertRaises(ValueError):
            self.compare(expected=key)
        self.assertFalse(self.target.exists())

    def test_summary_only_cannot_export(self):
        self.archive(limit=4)
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.target.exists())

    def test_missing_input_refuses_even_with_prior_check(self):
        self.archive()
        key = self.check()["export_key"]
        store.object_path(self.repo, sha(self.files["run.py"])).unlink()
        with self.assertRaises(ValueError):
            self.export(expected=key)
        self.assertFalse(self.target.exists())

    def test_forbidden_destinations_and_collision_during_export(self):
        self.archive()
        for target in (
            self.repo / "new",
            self.source / "new",
            self.tmp / "absent" / "child",
            self.tmp / ".." / "escape",
            self.source,
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                reproduction.export_run(self.repo, "s1", "试验", target)

        def collision(stage, *_):
            if stage == "bundle" and not self.target.exists():
                self.target.mkdir()
                (self.target / "keep").write_bytes(b"keep")

        with self.assertRaises(ValueError):
            self.export(progress=collision)
        self.assertEqual([p.name for p in self.target.iterdir()], ["keep"])
        self.assertEqual((self.target / "keep").read_bytes(), b"keep")
        self.assertFalse(list(self.tmp.glob(".tracefs-experiment-*")))

    def test_cancel_at_each_phase_leaves_no_partial_data(self):
        self.archive()
        for phase in ("verify", "export", "bundle"):
            event = threading.Event()

            def stop(stage, *_, phase=phase, event=event):
                if stage == phase:
                    event.set()

            with self.subTest(phase=phase), self.assertRaises(OperationCancelled):
                self.export(progress=stop, cancel=event)
            self.assertFalse(self.target.exists())
            self.assertFalse(list(self.tmp.glob(".tracefs-experiment-*")))
        self.assertTrue(self.check()["inputs_ready"])

    def test_catalog_exit_failure_prevents_publication(self):
        self.archive()
        original = health.read_catalog

        @contextmanager
        def changed(*args, **kwargs):
            with original(*args, **kwargs) as db:
                yield db
            raise ValueError("changed during export")

        with patch.object(health, "read_catalog", changed), self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.tmp.glob(".tracefs-experiment-*")))

    def test_changed_missing_and_injected_file_detected(self):
        self.archive()
        self.export()
        (self.target / "project" / "run.py").write_bytes(b"X" * len(self.files["run.py"]))
        (self.target / "project" / "hook.py").write_bytes(b"injected")
        (self.target / "requirements.txt").unlink()
        result = reproduction.verify_bundle(self.target)
        self.assertFalse(result["valid"])
        self.assertEqual({r["state"] for r in result["issues"]}, {"corrupt", "missing", "unexpected"})
        self.assertEqual(result["issue_count"], 3)

    def test_manifest_traversal_rejected_before_any_payload_read(self):
        self.archive()
        self.export()
        self.rewrite(lambda data: data["files"][0].update(path="project/../../other"))
        with patch.object(store, "sha256", side_effect=AssertionError("unsafe read")):
            self.assertFalse(reproduction.verify_bundle(self.target)["valid"])

    def test_modifications_during_verification_do_not_return_success(self):
        self.archive()
        self.export()

        def edit(stage, message, count, total):
            if stage == "bundle" and count == total:
                (self.target / "project" / "run.py").write_bytes(b"replaced")
                (self.target / "REPRODUCE.txt").unlink()

        result = reproduction.verify_bundle(self.target, progress=edit)
        self.assertFalse(result["valid"])
        self.assertEqual(result["verified"], result["files"] - 2)
        self.assertEqual({r["state"] for r in result["issues"]}, {"missing", "corrupt"})

    def test_cannot_drop_script_or_guide_from_manifest(self):
        self.archive()
        self.export()
        self.rewrite(lambda data: data.update(files=[]))
        self.assertFalse(reproduction.verify_bundle(self.target)["valid"])

    def test_sidecar_and_external_trust_anchor(self):
        self.archive()
        pinned = self.export()["manifest_sha256"]
        self.rewrite(lambda data: data.update(label="different"))
        self.assertTrue(reproduction.verify_bundle(self.target)["valid"])
        self.assertFalse(reproduction.verify_bundle(self.target, expected=pinned)["valid"])
        (self.target / "manifest.sha256").unlink()
        self.assertFalse(reproduction.verify_bundle(self.target)["valid"])

    def test_linked_bundle_paths_fail_closed(self):
        self.archive()
        self.export()
        link = self.target / "project" / "data"
        original = link.rename(self.tmp / "original")
        guard = nullcontext()
        try:
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(self.source / "data"), str(link))
                self.addCleanup(link.rmdir)
            else:
                link.symlink_to(self.source / "data", target_is_directory=True)
        except PermissionError:
            # Sandboxed Windows denies even junction creation. Emulate only
            # the OS reparse tag; exercise the real reject_links implementation.
            import stat
            from types import SimpleNamespace

            if link.exists():
                link.rmdir()
            original.rename(link)
            lstat = Path.lstat

            def tagged(path):
                info = lstat(path)
                if path == link:
                    return SimpleNamespace(st_mode=stat.S_IFLNK)
                return info

            guard = patch.object(Path, "lstat", tagged)
        with guard:
            self.assertFalse(reproduction.verify_bundle(self.target)["valid"])
            with self.assertRaises(ValueError):
                reproduction.export_run(self.repo, "s1", "试验", link / "unexpected")
        self.assertFalse((self.source / "data" / "unexpected").exists())

    def test_cli_explicit_environment_offline_transfer_and_failure_status(self):
        from tracefs import cli

        def command(*args, code=0):
            output = io.StringIO()
            argv = ["tracefs", "--json", "--repo", str(self.repo), *map(str, args)]
            with patch("sys.argv", argv), redirect_stdout(output):
                self.assertEqual(cli.main(), code, output.getvalue())
            return json.loads(output.getvalue())

        self.archive()
        external = self.tmp / "other.json"
        with patch.object(environment, "environment_manifest", return_value=inventory()):
            command("environment", "--out", external)
        result = command("compare-env", "s1", "试验", "--against", external)
        self.assertTrue(result["matching"])
        result = command("export-run", "s1", "试验", "--to", self.target)
        shutil.rmtree(self.repo)
        args = ("verify-bundle", self.target, "--sha256", result["manifest_sha256"])
        self.assertTrue(command(*args)["valid"])
        (self.target / "project" / "run.py").write_bytes(b"changed")
        self.assertFalse(command(*args, code=1)["valid"])

    def test_desktop_operations_including_verification_without_open_library(self):
        from tracefs.workbench import Session

        def task(session, kind, **args):
            op = {"id": 1, "op": kind + "Async", "args": args}
            answer = session.respond(json.dumps(op))
            self.assertNotIn("error", answer)
            until = time.monotonic() + 10
            while (status := session.taskStatus())["busy"] and time.monotonic() < until:
                time.sleep(0.01)
            self.assertFalse(status["busy"])
            self.assertFalse(status["error"], status)
            self.assertEqual(status["kind"], kind)
            return status["result"]

        self.archive()
        desktop = Session(self.tmp / "desktop")
        desktop.open(self.repo)
        args = {"label": "s1", "run": "试验"}
        args["expected"] = task(desktop, "checkRun", **args)["export_key"]
        compared = task(desktop, "compareEnvironment", **args, candidate=str(self.source / self.env))
        self.assertTrue(compared["matching"])
        result = task(desktop, "exportRun", **args, target=str(self.target))
        offline = Session(self.tmp / "other")
        self.assertTrue(
            task(
                offline, "verifyBundle", target=str(self.target), expected=result["manifest_sha256"]
            )["valid"]
        )
