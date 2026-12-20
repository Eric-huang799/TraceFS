"""Only compile disposable fixtures. Never launch a packaged app or create a shortcut."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import zipfile

from tracefs.version import VERSION
from winbuild import edition_installer as setup


CSC = Path(os.environ.get("WINDIR", "")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="edition-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).absolute()
        self.agent = self.root / "内核,测试.zip"
        self.desktop = self.root / "desktop.zip"
        for path, programs in [(self.agent, setup.AGENT_EXES), (self.desktop, setup.DESKTOP_EXES)]:
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
                for program in sorted(programs):
                    z.writestr(program, program.encode() * 16500)
                z.writestr("中文说明.txt", "测试")
                z.writestr("example.json", "{}")

    def test_disallow_unsafe_names_and_payloads(self):
        symlink = zipfile.ZipInfo("link.txt")
        symlink.external_attr = stat.S_IFLNK << 16
        for name in ("../bad", "sub/thing", "sub\\thing", "C:\\bad", "file:stream", "a.", "NUL.txt",
                     "LPT1 ", "com².log", "tracEfs-AGENT.EXE", "example.JSON", "other.exe",
                     "TRACEFS.EDITION.JSON", symlink):
            with self.subTest(name=name):
                bad = self.root / "bad.zip"
                bad.write_bytes(self.agent.read_bytes())
                with zipfile.ZipFile(bad, "a") as z:
                    z.writestr(name, b"x")
                with self.assertRaises(ValueError):
                    setup._payload(bad, "agent")
        with self.assertRaises(ValueError):
            setup._payload(self.agent, "desktop")
        with self.assertRaises(ValueError):
            setup._payload(self.desktop, "agent")

    def test_build_rejects_invalid_templates_and_versions(self):
        output = self.root / "demo.exe"
        for version, edition in ((VERSION, "Other"), (VERSION, "auto"), ("1.0/../x", "Auto")):
            with self.assertRaises(ValueError):
                setup.build_installer(output, version, edition, self.desktop, self.agent)
        self.assertFalse(output.exists())


@unittest.skipUnless(os.name == "nt" and CSC.is_file() and importlib.util.find_spec("PIL"),
                     "Windows x64 .NET Framework and Pillow required")
class InstallerTests(unittest.TestCase):
    setUp = PackageTests.setUp

    def execute(self, path, *args):
        return subprocess.run([path, *args], cwd=self.root, timeout=45,
                              creationflags=setup.NO_WINDOW, capture_output=True)

    def build(self, edition, *, host=False):
        output = self.root / (edition + ("-test.exe" if host else ".exe"))
        if host:
            return setup._compile(output, VERSION, edition, self.desktop, self.agent, test_host=True)
        return setup.build_installer(output, VERSION, edition, self.desktop, self.agent)

    def test_all_templates_check_without_extracting_or_accepting_switches(self):
        for template in ("Auto", *setup.EDITIONS):
            with self.subTest(template=template):
                program = self.build(template)
                previous = set(self.root.iterdir())
                check = self.execute(program, "--check")
                self.assertEqual(check.returncode, 0, check.stderr)
                report = json.loads(check.stdout)
                self.assertTrue(report["ok"])
                self.assertEqual(report["version"], VERSION)
                self.assertEqual(report["edition"], template)
                self.assertEqual(report["fixed"], template != "Auto")
                choices = list(setup.EDITIONS) if template == "Auto" else [template]
                self.assertEqual(report["editions"], choices)
                self.assertEqual([row["edition"] for row in report["selections"]], choices)
                self.assertEqual(report["hardware"]["recommended"], report["recommended_desktop"])
                rank = setup.DESKTOP.index(report["recommended_desktop"])
                self.assertEqual(setup.AGENT[rank], report["recommended_agent"])
                kinds = set()
                for row in report["selections"]:
                    ed = row["edition"]
                    desktop = ed in setup.DESKTOP
                    family = setup.DESKTOP if desktop else setup.AGENT
                    kinds.add("desktop" if desktop else "agent")
                    self.assertEqual(row["payload"], "desktop" if desktop else "agent")
                    self.assertEqual(row["confirmation"], rank != family.index(ed))
                    self.assertEqual(row["effective"], family[max(rank, family.index(ed))])
                self.assertEqual(set(report["payloads"]), kinds)
                for kind in kinds:
                    archive = self.desktop if kind == "desktop" else self.agent
                    self.assertEqual(report["payloads"][kind], setup._payload(archive, kind))
                self.assertEqual(self.execute(program, "Lydian", "accept").returncode, 2)
                self.assertEqual(set(self.root.iterdir()), previous)

    def test_extract_verify_and_clean_all_editions(self):
        previous = set(self.root.iterdir())
        report = setup.verify_installations(VERSION, self.desktop, self.agent, test_root=self.root)
        self.assertEqual(set(report), set(setup.EDITIONS))
        self.assertTrue(all(r["ok"] for r in report.values()))
        self.assertEqual(set(self.root.iterdir()), previous)

    def test_wrong_edition_denial_cancel_fixed_template_and_overwrite(self):
        check = json.loads(self.execute(self.build("Auto"), "--check").stdout)
        edition = next(row["edition"] for row in check["selections"] if row["confirmation"])
        other = setup.AGENT[0]
        folder = self.root / ("fixture-" + edition)
        for template in ("Auto", edition):
            host = self.build(template, host=True)
            previous = set(self.root.iterdir())
            if template != "Auto":
                self.assertEqual(self.execute(host, other, "accept").returncode, 4)
            self.assertEqual(self.execute(host, edition, "decline").returncode, 3)
            self.assertEqual(self.execute(host, edition, "cancel").returncode, 6)
            self.assertEqual(set(self.root.iterdir()), previous)
        folder.mkdir()
        sentinel = folder / "TraceFS.exe"
        sentinel.write_bytes(b"preserve")
        self.assertEqual(self.execute(host, edition, "accept").returncode, 1)
        self.assertEqual(sentinel.read_bytes(), b"preserve")
        self.assertEqual(list(folder.iterdir()), [sentinel])

    def test_corrupt_resource_fails_closed_and_cleans_staging(self):
        for host in (False, True):
            exe = self.build("Locrix", host=host)
            data = bytearray(exe.read_bytes())
            position = data.index(self.agent.read_bytes())
            data[position + 40] ^= 1
            exe.write_bytes(data)
            before = set(self.root.iterdir())
            result = self.execute(exe, "Locrix", "accept") if host else self.execute(exe, "--check")
            self.assertEqual(result.returncode, 1)
            if not host:
                self.assertFalse(json.loads(result.stdout)["ok"])
            self.assertEqual(set(self.root.iterdir()), before)

    def test_wrong_fixed_manifest_rejected_even_with_same_payload(self):
        exe = self.build("Dorix")
        old = b'"edition": "Dorix"'
        raw = exe.read_bytes()
        self.assertIn(old, raw)
        exe.write_bytes(raw.replace(old, b'"edition": "Lydix"'))
        result = self.execute(exe, "--check")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])
