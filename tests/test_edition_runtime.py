"""No model, GPU, network or real gallery is required for edition tests."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from tracefs import edition, visual_demand, visual_install, visual_worker
from tracefs.visual import VisualSession
from tracefs.version import VERSION
from tracefs.visual_profile import choose_device, choose_profile

GIB = 1024**3


def hardware(vram=16384, *, cuda=None, cpu=12, ram=32768):
    return {"ram_mib": ram, "vram_mib": vram, "cpu_count": cpu,
            "cuda_mib": vram if cuda is None else cuda}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.marker = self.tmp / edition.MARKER
        self.home = self.tmp / "profile"
        self.photos = self.tmp / "图库"
        self.photos.mkdir()

    def test_all_eight_editions_are_caps_even_on_fast_hardware(self):
        for index, (desktop, agent) in enumerate(zip(edition.DESKTOP, edition.AGENT, strict=True)):
            for name in (desktop, agent):
                with self.subTest(name=name):
                    self.marker.write_text(json.dumps({"edition": name, "version": VERSION}),
                                           encoding="utf-8-sig")
                    info = edition.resolve(self.tmp, frozen=True, hardware=hardware())
                    self.assertEqual(info["edition"], name)
                    self.assertEqual(info["version"], VERSION)
                    self.assertEqual(info["agent"], name == agent)
                    self.assertEqual(info["tier"], desktop)
                    self.assertEqual(info["visual"], index > 0)
                    self.assertEqual(info["qwen_download"], index >= 2)
                    self.assertEqual(info["resident"], index == 3)
                    self.assertEqual(info["preload"], index == 3)

    def test_classification_boundaries_and_64_bit_capacity(self):
        for mib, name in ((0, "Dorian"), (4095, "Dorian"), (4096, "Ionian"),
                          (8191, "Ionian"), (8192, "Lydian"), (49152, "Lydian")):
            self.assertEqual(edition.recommend(hardware(mib)), name)
        self.assertEqual(edition.recommend(hardware(32768, ram=7679)), "Locrian")
        self.assertEqual(edition.recommend(hardware(32768, cpu=2)), "Locrian")
        self.assertEqual(edition.recommend(hardware(0, cpu=4, ram=7680)), "Dorian")

    def test_wrong_selection_cannot_bypass_graphics_or_system_limits(self):
        for config in (hardware(0), hardware(2048), hardware(cuda=0), hardware(cpu=2),
                       hardware(ram=4096), hardware(4096, ram=8192), {}):
            for name in ("Lydian", "Lydix", "Ionian", "Ionix"):
                with self.subTest(name=name, config=config):
                    result = edition.policy(name, config)
                    self.assertFalse(result["qwen_download"])
                    self.assertFalse(result["preload"])
        self.assertEqual(edition.policy("Lydix", hardware(6144))["tier"], "Ionian")
        self.assertEqual(edition.policy("Lydix", hardware(6144))["recommended"], "Ionix")
        self.assertEqual(edition.policy("Lydian", hardware(cuda=6144))["tier"], "Ionian")

    def test_missing_invalid_or_inaccessible_marker_cannot_unlock_weak_devices(self):
        self.assertEqual(edition.resolve(self.tmp, frozen=False)["tier"], "Development")
        fallback = edition.resolve(self.tmp, frozen=True, agent=True, hardware=hardware(0))
        self.assertEqual(fallback["edition"], "Dorix")
        self.assertFalse(fallback["qwen_download"])
        for bad in (b"bad json", b'{"edition":"lydian"}', b"[]", b"x"*4097):
            self.marker.write_bytes(bad)
            result = edition.resolve(self.tmp, frozen=True, hardware=hardware())
            self.assertFalse(result["visual"])
            self.assertFalse(result["qwen_download"])
        self.marker.unlink()
        self.assertFalse(edition.resolve(self.tmp, frozen=True)["visual"])

    def test_frozen_program_uses_own_marker_and_embedded_probe_not_cwd(self):
        embedded = self.tmp / "extracted"
        embedded.mkdir()
        helper = embedded / edition.PROBE
        helper.write_bytes(b"not executed")
        self.marker.write_text('{"edition":"Dorix","version":"1.2.0beta1"}')
        payload = {**hardware(), "recommended": "Lydian"}
        edition._current.cache_clear()
        self.addCleanup(edition._current.cache_clear)
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "_MEIPASS", str(embedded), create=True),
            patch.object(sys, "executable", str(self.tmp / "TraceFS-Agent.exe")),
            patch.object(subprocess, "run", return_value=SimpleNamespace(
                stdout=json.dumps(payload).encode())) as native,
        ):
            result = edition.current()
            self.assertEqual(result["tier"], "Dorian")
            result.update(qwen_download=True)
            result["hardware"].clear()
            self.assertFalse(edition.current()["qwen_download"])
            self.assertEqual(edition.current()["hardware"], payload)
            native.assert_called_once()
            self.assertEqual(native.call_args.args[0], [str(helper)])
            self.assertEqual(native.call_args.kwargs["cwd"], embedded)

    def test_helper_disagreement_failure_or_timeout_fails_closed(self):
        (self.tmp / edition.PROBE).write_bytes(b"not executed")
        mismatch = json.dumps({**hardware(0), "recommended": "Lydian"}).encode()
        for failure in (SimpleNamespace(stdout=mismatch), SimpleNamespace(stdout=b"not json"),
                        subprocess.TimeoutExpired("probe", 12), PermissionError()):
            with patch.object(subprocess, "run", side_effect=[failure]):
                self.assertFalse(edition.resolve(self.tmp, frozen=True)["visual"])

    def test_download_paths_fail_before_files_network_or_setup_thread(self):
        with (
            patch.object(edition, "current", return_value=edition.policy("Dorix", hardware())),
            patch("urllib.request.urlopen", side_effect=AssertionError("network request")),
            patch("tracefs.visual.threading.Thread", side_effect=AssertionError("setup launched")),
        ):
            session = VisualSession(self.home)
            actions = [
                lambda: session.dispatch("setup"),
                lambda: visual_install.install(self.home),
                lambda: visual_install.install_runtime(self.home, {}),
                lambda: visual_install.download_model(self.home, {}),
                lambda: visual_install._download_model(self.home, {}),
                lambda: visual_install.fetch("https://example.invalid", self.home, 1, "0"*64),
            ]
            for action in actions:
                with self.assertRaisesRegex(ValueError, "关闭模型下载"):
                    action()
        self.assertFalse(self.home.exists())

    def test_disabled_edition_never_opens_gallery_or_probes_python(self):
        with (
            patch.object(edition, "current", return_value=edition.policy("Locrix", hardware())),
            patch("tracefs.visual.runtime_state", side_effect=AssertionError("touched runtime")),
            patch.object(subprocess, "Popen", side_effect=AssertionError("child process")),
        ):
            with self.assertRaises(ValueError):
                VisualSession(self.home, gallery=self.photos)
            with self.assertRaises(ValueError):
                visual_install.probe(sys.executable)
        self.assertFalse(self.home.exists())

    def test_build_scope_does_not_read_or_modify_desktop_gallery_list(self):
        config = self.home / "visual-qwen2b-v1" / "directories.json"
        config.parent.mkdir(parents=True)
        config.write_bytes(b"not-json")
        with self.assertRaises(ValueError):
            VisualSession(self.home, build_only=True)
        session = VisualSession(self.home, gallery=self.photos, build_only=True)
        self.assertEqual(session.root, str(self.photos))
        self.assertFalse(session.read_only)
        with (
            patch.object(session, "start"),
            patch.object(session, "send") as send,
            patch.object(session, "status", return_value={}),
        ):
            session.dispatch("build")
            send.assert_called_once_with("build")
            for action in ("select", "forget", "search", "result", "setup"):
                with self.assertRaises(ValueError):
                    session.dispatch(action)
        self.assertEqual(config.read_bytes(), b"not-json")

    def test_no_preload_for_dorian_or_ionian(self):
        for name in ("Dorian", "Ionix", "Lydian"):
            with patch.object(edition, "current", return_value=edition.policy(name, hardware())):
                session = VisualSession(self.home)
                session.root = str(self.photos)
                session.data["info"] = {"total": 1}
                with (
                    patch.object(session, "start") as start,
                    patch.object(session, "send") as send,
                    patch.object(session, "status", return_value={"available": True}),
                ):
                    session.dispatch("warm")
                    session.dispatch("preload")
                    if name == "Lydian":
                        self.assertTrue(start.called)
                        send.assert_called_with("preload")
                    else:
                        start.assert_not_called()
                        send.assert_not_called()

    def test_dorian_worker_receives_cpu_and_offline_limits_even_if_gpu_visible(self):
        state = {"python": Path(sys.executable), "verified": True, "models": self.photos}
        with (
            patch.object(edition, "current", return_value=edition.policy("Dorian", hardware())),
            patch("tracefs.visual.runtime_state", return_value=state),
            patch("tracefs.visual.model_files_present", return_value=True),
            patch("tracefs.visual.threading.Thread"),
            patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "0"}),
            patch.object(subprocess, "Popen") as spawn,
        ):
            session = VisualSession(self.home, gallery=self.photos, build_only=True)
            session.start()
            env = spawn.call_args.kwargs["env"]
            self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "-1")
            self.assertEqual(env["OMP_NUM_THREADS"], "2")
            self.assertEqual(env["TRANSFORMERS_OFFLINE"], "1")
            self.assertEqual(env["HF_HUB_OFFLINE"], "1")
            command = json.loads(spawn.return_value.stdin.write.call_args.args[0])
            self.assertEqual(command["tier"], "Dorian")
            self.assertFalse(command["read_only"])

    def test_device_memory_fallback_and_runtime_precision_limits(self):
        self.assertEqual(choose_device("Ionian", True, 4*GIB, 12*GIB), "cpu")
        self.assertEqual(choose_device("Dorian", True, 15*GIB, 12*GIB), "cpu")
        self.assertEqual(choose_device("Lydian", True, 6*GIB, 8*GIB), "cuda")
        with self.assertRaises(ValueError):
            choose_device("Dorian", True, 15*GIB, 6*GIB)
        with self.assertRaises(ValueError):
            choose_device("Locrian", True, 15*GIB, 20*GIB)
        profile = {"device": "cuda", "name": "test", "total_bytes": 24*GIB,
                   "free_bytes": 16*GIB, "cpu_count": 24, "bf16": True}
        for tier, result in (
            ("Lydian", ("cuda", 32, "bf16", 6)),
            ("Ionian", ("cuda", 8, "fp16", 4)),
            ("Dorian", ("cpu", 1, "fp32", 2)),
        ):
            selected = choose_profile(**profile, tier=tier)
            self.assertEqual(tuple(selected[k] for k in ("device", "batch", "precision", "threads")), result)
        profile.update(free_bytes=GIB, bf16=False)
        small = choose_profile(**profile, tier="Lydian")
        self.assertEqual((small["precision"], small["batch"]), ("fp16", 1))

    def test_cpu_encoder_loads_on_miss_and_releases_after_job(self):
        encoder = visual_demand.OnDemand(self.tmp, Mock(), tier="Dorian")
        model = SimpleNamespace(device="cpu", label="CPU", batch=1, profile={"batch": 1},
                                encode=Mock(return_value=np.array([[1.0]])))
        with (
            patch.object(visual_demand, "StagedText") as staged,
            patch.object(visual_demand, "Qwen", return_value=model) as load,
        ):
            staged.stamp_of.return_value = 1
            encoder.prepare_build()
            encoder.preload()
            load.assert_not_called()
            encoder.encode(text="test")
            self.assertIs(encoder.full, model)
            self.assertEqual(encoder.batch, 1)
            self.assertEqual(load.call_args.kwargs["tier"], "Dorian")
            encoder.release_after_use()
            self.assertIsNone(encoder.full)
            self.assertEqual(encoder.stage, "index")
            staged.assert_not_called()

    def test_dorian_gallery_returns_same_ranking_with_no_resident_vectors(self):
        class Pixels:
            tier = "Dorian"
            width = 3
            calls = 0

            def encode(self, frames=(), text=""):
                self.calls += 1
                return np.array([f.getpixel((0, 0)) for f in frames] or [[0, 0, 1]], dtype=np.float32)

        Image.new("RGB", (30, 20), "blue").save(self.photos / "a.png")
        Image.new("RGB", (30, 20), "red").save(self.photos / "b.png")
        encoder = Pixels()
        gallery = visual_worker.Gallery(self.tmp / "db", self.photos, encoder)
        self.addCleanup(gallery.close)
        list(gallery.build(batch=1))
        self.assertEqual(gallery.threads, 2)
        self.assertEqual(gallery.search(text="blue")["rows"][0]["name"], "a.png")
        self.assertEqual(gallery.search(reference=str(self.photos / "b.png"))["rows"][0]["name"], "b.png")
        self.assertEqual(encoder.calls, 3)
        self.assertEqual((gallery.blocks, gallery.last_id), ([], 0))
