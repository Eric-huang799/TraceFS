"""Tests for choosing, downloading and verifying the visual runtime.

No network, torch or weights are used; downloads run against a file:// URL
and interpreter probes are mocked except for the missing-file path.
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tracefs import visual_install as vi
from tracefs.visual import VisualSession


class SetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.user = self.tmp / "user"
        self.program = self.tmp / "program"
        self.local = self.tmp / "local"
        for path in (self.user, self.program, self.local):
            path.mkdir()
        self.env = {
            "USERPROFILE": str(self.user),
            "ProgramData": str(self.program),
            "LOCALAPPDATA": str(self.local),
            "PATH": "",
        }

    def test_runtime_state_prefers_env_saved_then_conda_then_portable(self):
        home = self.tmp / "home"
        home.mkdir()
        base = self.tmp / "program-base"
        portable = vi._python(base / vi.RUNTIME_DIR / "python")
        portable.parent.mkdir(parents=True)
        portable.write_bytes(b"")
        with patch.object(vi, "program_base", lambda: base), \
                patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(vi.runtime_state(home)["python"], portable)
            self.assertEqual(vi.runtime_state(home)["source"], "portable")
            vi.write_config(home, python=portable, models=self.tmp / "m", source="portable")
            self.assertEqual(vi.runtime_state(home)["source"], "saved")
            with patch.dict(os.environ, {"TRACEFS_VISUAL_PYTHON": str(self.tmp / "explicit.exe")}):
                state = vi.runtime_state(home)
                self.assertEqual(state["python"], self.tmp / "explicit.exe")
                self.assertEqual(state["source"], "env")
        conda = self.program / "anaconda3" / "python.exe"
        conda.parent.mkdir(parents=True)
        conda.write_bytes(b"")
        home2 = self.tmp / "home2"
        home2.mkdir()
        with patch.object(vi, "program_base", lambda: self.tmp / "empty-program"), \
                patch.dict(os.environ, self.env, clear=True):
            state = vi.runtime_state(home2)
            self.assertEqual(state["python"], conda)
            self.assertEqual(state["source"], "conda")

    def test_runtime_state_prefers_conda_over_portable(self):
        home = self.tmp / "home-order"
        home.mkdir()
        conda = self.program / "anaconda3" / "python.exe"
        conda.parent.mkdir(parents=True)
        conda.write_bytes(b"")
        base = self.tmp / "program-order"
        portable = vi._python(base / vi.RUNTIME_DIR / "python")
        portable.parent.mkdir(parents=True)
        portable.write_bytes(b"")
        with patch.object(vi, "program_base", lambda: base), \
                patch.dict(os.environ, self.env, clear=True):
            state = vi.runtime_state(home)
        self.assertEqual((state["python"], state["source"]), (conda, "conda"))

    def test_runtime_state_finds_models_from_env_program_or_home(self):
        home = self.tmp / "home"
        home.mkdir()
        program = self.tmp / "program-base"
        program.mkdir()
        target = home / "models" / vi.MODEL_NAME
        target.mkdir(parents=True)
        (target / "model.safetensors").write_bytes(b"x")
        with patch.object(vi, "program_base", lambda: program), \
                patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(vi.runtime_state(home)["models"], target)
        custom = self.tmp / "custom-models"
        model = custom / vi.MODEL_NAME
        model.mkdir(parents=True)
        (model / "model.safetensors").write_bytes(b"x")
        with patch.object(vi, "program_base", lambda: program), \
                patch.dict(os.environ, {**self.env, "TRACEFS_MODELS": str(custom)}, clear=True):
            self.assertEqual(vi.runtime_state(home)["models"], model)

    def test_conda_scan_prefers_base_then_named_environment(self):
        anaconda = self.program / "anaconda3"
        base_python = anaconda / "python.exe"
        base_python.parent.mkdir(parents=True)
        base_python.write_bytes(b"")
        named = anaconda / "envs" / "ml" / "python.exe"
        named.parent.mkdir(parents=True)
        named.write_bytes(b"")
        miniconda = self.user / "miniconda3" / "python.exe"
        miniconda.parent.mkdir(parents=True)
        miniconda.write_bytes(b"")
        found = list(vi.conda_pythons(self.env))
        self.assertEqual(found[:3], [base_python, named, miniconda])

    def test_choose_python_uses_conda_before_download(self):
        home = self.tmp / "home"
        home.mkdir()
        anaconda = self.program / "anaconda3" / "python.exe"
        anaconda.parent.mkdir(parents=True)
        anaconda.write_bytes(b"")
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(vi, "probe", return_value={"ok": True, "cuda": False}) as probed:
            python, source, info = vi.choose_python(home)
        self.assertEqual(Path(python), anaconda)
        self.assertEqual(source, "conda")
        self.assertFalse(info["cuda"])
        probed.assert_called_once()

    def test_choose_python_falls_back_when_conda_is_unusable(self):
        home = self.tmp / "home"
        home.mkdir()
        anaconda = self.program / "anaconda3" / "python.exe"
        anaconda.parent.mkdir(parents=True)
        anaconda.write_bytes(b"")
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(vi, "probe", return_value={"ok": False, "error": "missing package"}) as probed:
            python, source, info = vi.choose_python(home)
        self.assertIsNone(python)
        probed.assert_called_once()

    def test_explicit_broken_interpreter_is_reported(self):
        home = self.tmp / "home"
        home.mkdir()
        with patch.dict(os.environ, {**self.env, "TRACEFS_VISUAL_PYTHON": str(self.tmp / "x.exe")},
                        clear=True), \
                patch.object(vi, "probe", return_value={"ok": False, "error": "boom"}):
            with self.assertRaisesRegex(RuntimeError, "TRACEFS_VISUAL_PYTHON"):
                vi.choose_python(home)

    def test_probe_of_missing_interpreter_fails(self):
        self.assertFalse(vi.probe(self.tmp / "missing-python.exe").get("ok"))

    def test_verify_model_checks_sizes_then_hashes(self):
        folder = self.tmp / "model"
        folder.mkdir()
        (folder / "a.bin").write_bytes(b"hello")
        (folder / "b.bin").write_bytes(b"world")
        manifest = {"files": {
            "a.bin": {"size": 5, "sha256": hashlib.sha256(b"hello").hexdigest()},
            "b.bin": {"size": 5, "sha256": hashlib.sha256(b"world").hexdigest()},
        }}
        self.assertTrue(vi.verify_model(folder, manifest))
        self.assertTrue(vi.verify_model(folder, manifest, deep=True))
        (folder / "b.bin").write_bytes(b"other")
        self.assertFalse(vi.verify_model(folder, manifest, deep=True))
        (folder / "b.bin").write_bytes(b"world!")
        self.assertFalse(vi.verify_model(folder, manifest))
        (folder / "b.bin").unlink()
        self.assertFalse(vi.verify_model(folder, manifest))

    def test_model_files_present_uses_manifest_sizes(self):
        folder = self.tmp / "model"
        folder.mkdir()
        (folder / "a.bin").write_bytes(b"hello")
        manifest = {"files": {"a.bin": {"size": 5, "sha256": hashlib.sha256(b"hello").hexdigest()}}}
        with patch.object(vi, "load_manifests", return_value=(manifest, {})):
            self.assertTrue(vi.model_files_present(folder))
            (folder / "a.bin").write_bytes(b"hell")
            self.assertFalse(vi.model_files_present(folder))

    def test_fetch_downloads_and_removes_bad_part(self):
        source = self.tmp / "source.bin"
        source.write_bytes(b"a" * 2000)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        dest = self.tmp / "dest.part"
        vi.fetch(source.as_uri(), dest, 2000, digest)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        dest.write_bytes(b"broken")
        with self.assertRaises(RuntimeError):
            vi.fetch(source.as_uri(), dest, 2000, "0" * 64, attempts=1)
        self.assertFalse(dest.exists())

    def test_fetch_can_be_cancelled(self):
        source = self.tmp / "source.bin"
        source.write_bytes(b"a" * 10)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(vi.SetupCancelled):
            vi.fetch(source.as_uri(), self.tmp / "dest.part", 10,
                     hashlib.sha256(source.read_bytes()).hexdigest(), cancel=cancel)

    def test_safe_extract_blocks_zip_slip(self):
        good = self.tmp / "good.zip"
        with zipfile.ZipFile(good, "w") as bundle:
            bundle.writestr("python/runtime.txt", "ok")
        vi.safe_extract(good, self.tmp / "out")
        self.assertEqual((self.tmp / "out" / "python" / "runtime.txt").read_text(), "ok")
        bad = self.tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as bundle:
            bundle.writestr("../escape.txt", "no")
        with self.assertRaises(ValueError):
            vi.safe_extract(bad, self.tmp / "out2")
        self.assertFalse((self.tmp / "escape.txt").exists())

    def test_install_runtime_downloads_extracts_and_probes(self):
        home = self.tmp / "home"
        release = self.tmp / "release"
        release.mkdir()
        archive = release / "runtime.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("python/python.exe", "fake")
            bundle.writestr("runtime.json", "{}")
        runtime = {
            "version": "test",
            "archive": {"name": archive.name, "size": archive.stat().st_size,
                        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()},
            "release": {"base_url": release.as_uri()},
            "layout": {"python_exe": "python/python.exe"},
        }
        stages = []
        with patch.object(vi, "probe", return_value={"ok": True, "cuda": False}):
            python, info = vi.install_runtime(
                home, runtime, report=lambda stage, message, done=0, total=0: stages.append(stage))
        self.assertTrue(python.is_file())
        self.assertTrue(info["ok"])
        self.assertIn("runtime", stages)
        self.assertIn("extract", stages)
        self.assertFalse((home / vi.RUNTIME_DIR / "runtime.zip.part").exists())

    def test_download_model_assembles_split_file_and_verifies(self):
        home = self.tmp / "home"
        target = home / "models" / vi.MODEL_NAME
        release = self.tmp / "release"
        release.mkdir()
        first, second = b"abcd", b"efghij"
        single = b"xyz"
        (release / "model.bin.part1").write_bytes(first)
        (release / "model.bin.part2").write_bytes(second)
        (release / "a.txt").write_bytes(single)
        manifest = {
            "total_bytes": len(single) + len(first) + len(second),
            "release": {"base_url": release.as_uri()},
            "parts": [
                {"name": "model.bin.part1", "size": len(first),
                 "sha256": hashlib.sha256(first).hexdigest()},
                {"name": "model.bin.part2", "size": len(second),
                 "sha256": hashlib.sha256(second).hexdigest()},
            ],
            "files": {
                "a.txt": {"size": len(single), "sha256": hashlib.sha256(single).hexdigest()},
                "model.bin": {"size": len(first) + len(second),
                              "sha256": hashlib.sha256(first + second).hexdigest(),
                              "parts": ["model.bin.part1", "model.bin.part2"]},
            },
        }
        vi.download_model(target, manifest)
        self.assertEqual((target / "a.txt").read_bytes(), single)
        self.assertEqual((target / "model.bin").read_bytes(), first + second)
        self.assertFalse((target / "model.bin.part1").exists())
        self.assertFalse((target / "model.bin.part2").exists())
        self.assertFalse((target / "model.bin.assembling").exists())

    def test_config_roundtrip_and_malformed(self):
        home = self.tmp / "home"
        vi.write_config(home, python=self.tmp / "py.exe", models=self.tmp / "m", source="conda", device="cuda")
        data = vi.read_config(home)
        self.assertEqual((data["source"], data["device"]), ("conda", "cuda"))
        (home / vi.CONFIG_NAME).write_text("{broken", encoding="utf8")
        self.assertEqual(vi.read_config(home), {})

    def test_download_model_cleans_stale_assembling_file(self):
        target = self.tmp / "model"
        target.mkdir()
        stale = target / "x.assembling"
        stale.write_bytes(b"stale")
        vi.download_model(target, {
            "release": {"base_url": "https://invalid.example"},
            "total_bytes": 0, "files": {}, "parts": [],
        })
        self.assertFalse(stale.exists())

    def test_install_reuses_conda_and_selected_model(self):
        home = self.tmp / "home"
        home.mkdir()
        python = self.tmp / "conda" / "python.exe"
        python.parent.mkdir()
        python.write_bytes(b"")
        model = self.tmp / "model"
        model.mkdir()
        stages = []
        with patch.object(vi, "choose_python", return_value=(python, "conda", {"ok": True, "cuda": True})), \
                patch.object(vi, "find_model", return_value=model), \
                patch.object(vi, "install_runtime") as runtime, \
                patch.object(vi, "download_model") as download:
            result = vi.install(home, report=lambda stage, message, done=0, total=0: stages.append(stage))
        runtime.assert_not_called()
        download.assert_not_called()
        self.assertEqual((result["source"], result["device"]), ("conda", "cuda"))
        config = vi.read_config(home)
        self.assertEqual(Path(config["python"]), python)
        self.assertEqual(Path(config["models"]), model)
        self.assertIn("done", stages)

    def test_install_downloads_runtime_and_model_when_missing(self):
        home = self.tmp / "home"
        home.mkdir()
        python = self.tmp / "runtime" / "python.exe"
        python.parent.mkdir()
        python.write_bytes(b"")
        model = home / "models" / vi.MODEL_NAME
        model.mkdir(parents=True)
        with patch.object(vi, "choose_python", return_value=(None, "", {})), \
                patch.object(vi, "install_runtime", return_value=(python, {"ok": True, "cuda": False})) as runtime, \
                patch.object(vi, "find_model", return_value=None), \
                patch.object(vi, "download_model") as download:
            result = vi.install(home)
        runtime.assert_called_once()
        download.assert_called_once()
        self.assertEqual(result["source"], "portable")
        self.assertEqual(result["device"], "cpu")

    def test_session_setup_runs_in_background_and_records_progress(self):
        home = self.tmp / "session"
        session = VisualSession(home)

        def fake(home, report=None, cancel=None):
            report("check", "正在检测")
            return {"source": "conda"}

        with patch("tracefs.visual_install.install", side_effect=fake):
            session.dispatch("setup")
            deadline = time.time() + 5
            while session.status()["setup"]["busy"] and time.time() < deadline:
                time.sleep(0.01)
            state = session.status()
        self.assertEqual(state["setup"]["stage"], "done")
        self.assertEqual(state["setup"]["source"], "conda")
        self.assertEqual(state["setup"]["message"], "视觉环境已就绪")

    def test_session_setup_can_be_cancelled(self):
        home = self.tmp / "session"
        session = VisualSession(home)

        def fake(home, report=None, cancel=None):
            report("runtime", "正在下载")
            if cancel.wait(2):
                raise vi.SetupCancelled("已取消")
            return {"source": "portable"}

        with patch("tracefs.visual_install.install", side_effect=fake):
            session.dispatch("setup")
            deadline = time.time() + 5
            while not session.status()["setup"]["busy"] and time.time() < deadline:
                time.sleep(0.01)
            session.dispatch("cancelSetup")
            deadline = time.time() + 5
            while session.status()["setup"]["busy"] and time.time() < deadline:
                time.sleep(0.01)
            state = session.status()
        self.assertEqual(state["setup"]["stage"], "cancelled")

    def test_probe_cancel_before_start(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(vi.SetupCancelled):
            vi.probe(Path(sys.executable), cancel=cancel)

    def test_packages_present_checks_installed_site(self):
        prefix = self.tmp / "conda"
        python = vi._python(prefix)
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        site = prefix / "Lib" / "site-packages"
        for name in ("torch", "torchvision", "transformers", "PIL", "numpy", "safetensors"):
            (site / name).mkdir(parents=True)
        (site / "transformers" / "models" / "qwen3_vl").mkdir(parents=True)
        self.assertTrue(vi.packages_present(python, user=False))
        (site / "torch").rmdir()
        self.assertFalse(vi.packages_present(python, user=False))

    def test_runtime_state_marks_bare_conda_unverified(self):
        home = self.tmp / "home"
        home.mkdir()
        conda = self.program / "anaconda3" / "python.exe"
        conda.parent.mkdir(parents=True)
        conda.write_bytes(b"")
        empty = self.tmp / "empty-program"
        empty.mkdir()
        env = {**self.env, "APPDATA": str(self.tmp / "roaming")}
        with patch.object(vi, "program_base", lambda: empty), \
                patch.dict(os.environ, env, clear=True):
            state = vi.runtime_state(home)
            self.assertEqual((state["source"], state["verified"], state["checked"]),
                             ("conda", False, False))
            site = conda.parent / "Lib" / "site-packages"
            for name in ("torch", "torchvision", "transformers", "PIL", "numpy", "safetensors"):
                (site / name).mkdir(parents=True)
            (site / "transformers" / "models" / "qwen3_vl").mkdir(parents=True)
            # Package directories alone are not a real import probe.
            self.assertFalse(vi.runtime_state(home)["verified"])
            vi.remember_verification(home, conda, {"ok": True, "python": "3.12"})
            state = vi.runtime_state(home)
            self.assertTrue(state["verified"])
            self.assertTrue(state["checked"])

    def test_verification_cache_expires_and_failure_is_short_lived(self):
        home = self.tmp / "verify-cache"
        home.mkdir()
        python = self.tmp / "python.exe"
        python.write_bytes(b"")
        vi.write_config(home, python=python, models=self.tmp / "model")
        vi.remember_verification(home, python, {"ok": True, "python": "3.12"})
        self.assertTrue(vi.runtime_state(home)["verified"])
        target = home / "visual-verify.json"

        def expire():
            data = json.loads(target.read_text(encoding="utf8"))
            for record in data["records"].values():
                record["checked"] = "2000-01-01T00:00:00+00:00"
            target.write_text(json.dumps(data), encoding="utf8")

        expire()
        state = vi.runtime_state(home)
        self.assertFalse(state["verified"])
        self.assertFalse(state["checked"])
        self.assertTrue(state.get("grace"))
        self.assertIsNone(vi.cached_verification(home, python))
        vi.remember_verification(home, python, {"ok": False, "error": "临时失败"})
        with patch.object(vi, "conda_pythons", lambda: []), \
                patch.object(vi, "portable_pythons", lambda home: []):
            self.assertFalse(vi.runtime_state(home)["verified"])
            self.assertTrue(vi.runtime_state(home)["checked"])
            expire()
            self.assertFalse(vi.runtime_state(home)["checked"])
        self.assertFalse(vi.cached_verification(home, python, force=True))

    def test_verification_key_tracks_key_package_files(self):
        home = self.tmp / "verify-packages"
        home.mkdir()
        python = self.tmp / "env" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        package = python.parent / "Lib" / "site-packages" / "torch" / "__init__.py"
        package.parent.mkdir(parents=True)
        package.write_text("v1", encoding="utf8")
        vi.write_config(home, python=python, models=self.tmp / "model")
        vi.remember_verification(home, python, {"ok": True})
        self.assertTrue(vi.runtime_state(home)["verified"])
        time.sleep(0.01)
        package.write_text("version two", encoding="utf8")
        state = vi.runtime_state(home)
        self.assertFalse(state["verified"])
        self.assertFalse(state["checked"])

    def test_start_requires_verified_environment(self):
        home = self.tmp / "home-start"
        home.mkdir()
        python = self.tmp / "python.exe"
        python.write_bytes(b"")
        session = VisualSession(home)
        session.root = str(self.tmp)
        state = {"python": python, "models": self.tmp / "model", "source": "conda",
                 "verified": False}
        with patch("tracefs.visual.runtime_state", return_value=state), \
                patch("tracefs.visual.model_files_present", return_value=True):
            with self.assertRaisesRegex(ValueError, "尚未通过验证"):
                session.start()

    def test_verify_action_forces_a_fresh_probe(self):
        home = self.tmp / "home-force"
        home.mkdir()
        python = self.tmp / "python.exe"
        python.write_bytes(b"")
        vi.write_config(home, python=python, models=self.tmp / "model")
        vi.remember_verification(home, python, {"ok": True})
        session = VisualSession(home)
        with patch("tracefs.visual.model_files_present", return_value=True), \
                patch.object(session, "_start_verify") as start:
            session.dispatch("verify")
        start.assert_called_once_with(python)

    def test_runtime_state_falls_back_from_failed_saved_environment(self):
        home = self.tmp / "home-fallback"
        home.mkdir()
        saved = self.tmp / "bad" / "python.exe"
        saved.parent.mkdir()
        saved.write_bytes(b"")
        vi.write_config(home, python=saved, models=self.tmp / "model")
        conda = self.program / "anaconda3" / "python.exe"
        conda.parent.mkdir(parents=True)
        conda.write_bytes(b"")
        empty = self.tmp / "empty-program"
        empty.mkdir()
        with patch.object(vi, "program_base", lambda: empty), \
                patch.dict(os.environ, self.env, clear=True):
            vi.remember_verification(home, saved, {"ok": False, "error": "broken"})
            state = vi.runtime_state(home)
        self.assertEqual((state["python"], state["source"]), (conda, "conda"))
        self.assertFalse(state["checked"])

    def test_status_starts_background_verification(self):
        home = self.tmp / "profile-verify"
        home.mkdir()
        python = self.tmp / "python.exe"
        python.write_bytes(b"")
        state = {"python": python, "models": self.tmp / "model", "source": "conda",
                 "verified": False, "checked": False}
        gate = threading.Event()

        def fake_probe(path, timeout=60, temp=None):
            gate.wait(2)
            return {"ok": True, "python": "3.12"}

        session = VisualSession(home)
        with patch("tracefs.visual.runtime_state", return_value=state), \
                patch("tracefs.visual.model_files_present", return_value=True), \
                patch("tracefs.visual.probe", side_effect=fake_probe), \
                patch("tracefs.visual.remember_verification") as remember:
            current = session.status()
            self.assertTrue(current["verifying"])
            self.assertFalse(current["available"])
            gate.set()
            deadline = time.time() + 3
            while session._verifying and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(remember.called)

    def test_status_requires_verified_environment(self):
        home = self.tmp / "profile"
        home.mkdir()
        python = self.tmp / "python.exe"
        python.write_bytes(b"")
        state = {"python": python, "models": self.tmp / "model", "source": "conda",
                 "verified": False}
        session = VisualSession(home)
        with patch("tracefs.visual.runtime_state", return_value=state), \
                patch("tracefs.visual.model_files_present", return_value=True):
            current = session.status()
        self.assertFalse(current["available"])
        self.assertEqual(current["missing"], "env")
        self.assertFalse(current["runtime"]["verified"])
        state["verified"] = True
        with patch("tracefs.visual.runtime_state", return_value=state), \
                patch("tracefs.visual.model_files_present", return_value=True):
            current = session.status()
        self.assertTrue(current["available"])
        self.assertEqual(current["missing"], "")


if __name__ == "__main__":
    unittest.main()
