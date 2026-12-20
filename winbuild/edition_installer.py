"""Build offline, current-user TraceFS installers with a fixed payload manifest."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
DESKTOP = ("Lydian", "Ionian", "Dorian", "Locrian")
AGENT = ("Lydix", "Ionix", "Dorix", "Locrix")
EDITIONS = DESKTOP + AGENT
AGENT_EXES = {"TraceFS-Agent.exe"}
DESKTOP_EXES = AGENT_EXES | {"TraceFS.exe", "TraceFS-Snapshot.exe", "TraceFS-Snapshot-Worker.exe"}
CONFIG = "TraceFS.edition.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _payload(path, kind):
    files, seen, total = {}, set(), 0
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) > 256:
            raise ValueError("Too many package entries")
        for info in archive.infolist():
            name = info.filename
            key = name.casefold()
            if (not name or info.orig_filename != name or key in seen or key == CONFIG.casefold()
                    or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith((".", " "))
                    or re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9¹²³]", key.split(".")[0].strip())
                    or stat.S_ISLNK(info.external_attr >> 16)
                    or info.flag_bits & 1 or info.compress_type not in (0, 8)):
                raise ValueError(f"Invalid installer payload entry: {name!r}")
            total += info.file_size
            if total > 1024**3:
                raise ValueError("Uncompressed package exceeds 1 GiB")
            with archive.open(info) as raw:
                files[name] = dict(size=info.file_size, sha256=hashlib.file_digest(raw, "sha256").hexdigest())
            seen.add(key)
    programs = {name for name in files if name.lower().endswith(".exe")}
    if programs != (AGENT_EXES if kind == "agent" else DESKTOP_EXES):
        raise ValueError(f"Unexpected executables in {kind} payload")
    return dict(sha256=_hash(path), size=total, files=files)


_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware>
  </windowsSettings></application>
  <dependency><dependentAssembly><assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls"
    version="6.0.0.0" processorArchitecture="amd64" publicKeyToken="6595b64144ccf1df" language="*"/>
  </dependentAssembly></dependency>
</assembly>"""


def _compile(target, version, edition, desktop_zip, agent_zip, *, test_host=False):
    if edition not in ("Auto", *EDITIONS):
        raise ValueError("Unknown installer edition")
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:[-.]?(?:alpha|beta|rc|pre|preview|dev)[0-9A-Za-z]*)?", version)
    if not match:
        raise ValueError("Invalid version")
    target = Path(target).absolute()
    if target.suffix.lower() != ".exe":
        raise ValueError("Installer target must be an EXE file")
    paths = {}
    if edition not in AGENT:
        paths["desktop"] = Path(desktop_zip).resolve(strict=True)
    if edition not in DESKTOP:
        paths["agent"] = Path(agent_zip).resolve(strict=True)
    payloads = {name: _payload(path, name) for name, path in paths.items()}
    target.parent.mkdir(parents=True, exist_ok=True)
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(prefix="installer-build-", dir=target.parent) as tmp:
        stage = Path(tmp)
        (stage / "package.json").write_text(json.dumps(dict(
            edition=edition, version=version, payloads=payloads)), encoding="utf8")
        (stage / "user.manifest").write_text(_MANIFEST, encoding="utf8")
        (stage / "Info.cs").write_text(
            'using System.Reflection;\n'
            '[assembly: AssemblyTitle("TraceFS 安装程序")]\n'
            f'[assembly: AssemblyProduct("TraceFS {edition}")]\n'
            f'[assembly: AssemblyVersion("{match[1]}.0")]\n'
            f'[assembly: AssemblyFileVersion("{match[1]}.0")]\n'
            f'[assembly: AssemblyInformationalVersion("{version}")]\n', encoding="utf8")
        cmd = [str(compiler), "/nologo", "/optimize+", "/platform:x64", "/codepage:65001",
               "/target:winexe", "/out:setup.exe", "/win32manifest:user.manifest",
               "/resource:package.json,package.json", "/r:System.Windows.Forms.dll",
               "/r:System.Drawing.dll", "/r:System.IO.Compression.dll", "/r:System.Web.Extensions.dll",
               "/r:Microsoft.CSharp.dll"]
        for name, path in paths.items():
            # Use controlled relative resource names even if a parent's path has a comma.
            local = stage / (name + ".zip")
            try:
                os.link(path, local)
            except OSError:
                from shutil import copyfile
                copyfile(path, local)
            cmd.append(f"/resource:{local.name},{local.name}")
        if test_host:
            (stage / "TestHost.cs").write_text(_TEST_HOST, encoding="utf8")
            cmd += ["/main:TestHost", "TestHost.cs"]
        else:
            from .compile_ui import make_icon
            make_icon(stage / "TraceFS.ico")
            cmd += ["/main:EditionInstaller", "/win32icon:TraceFS.ico"]
        cmd += ["Info.cs", str(HERE / "EditionInstaller.cs"), str(HERE / "Hardware.cs")]
        subprocess.run(cmd, cwd=stage, check=True, creationflags=NO_WINDOW)
        (stage / "setup.exe").replace(target)
    return target


def build_installer(target, version, edition, desktop_zip, agent_zip):
    """Create a production EXE. Only Auto contains both desktop and Agent ZIPs."""
    return _compile(target, version, edition, desktop_zip, agent_zip)


# Compiled into a separate test executable only. Production has no silent install
# switch, no test environment variables, and no way to pass consent by argument.
_TEST_HOST = r"""
using System;
using System.IO;
sealed class TestHost {
    static int Main(string[] args) {
        try {
            string target = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "fixture-" + args[0]);
            string chosen = args[0];
            if (Array.IndexOf(EditionInstaller.Choices, chosen) < 0) return 4;
            int asked = 0;
            var plan = EditionInstaller.Select(chosen, delegate(string warning) {
                if (!warning.Contains(EditionInstaller.Recommended(chosen))
                    || !warning.Contains(EditionInstaller.Effective(chosen))
                    || !warning.Contains(EditionInstaller.Description(chosen)))
                    throw new InvalidOperationException("Incomplete warning.");
                asked++;
                return args[1] == "accept" || args[1] == "cancel";
            });
            if (plan == null) return 3;
            if (asked != (chosen == EditionInstaller.Recommended(chosen) ? 0 : 1)) return 5;
            EditionInstaller.Install(plan, target, null, new System.Threading.CancellationToken(args[1] == "cancel"));
            return 0;
        } catch (OperationCanceledException) {
            return 6;
        } catch (Exception e) {
            Console.Error.WriteLine(e.ToString());
            return 1;
        }
    }
}
"""


def verify_installations(version, desktop_zip, agent_zip, *, test_root=None):
    """Extract inert test copies to a private, temporary workspace. Run no product EXE."""
    results = {}
    payloads = {
        "desktop": _payload(Path(desktop_zip), "desktop"),
        "agent": _payload(Path(agent_zip), "agent"),
    }
    with tempfile.TemporaryDirectory(prefix="installer-test-", dir=test_root) as tmp:
        base = Path(tmp).absolute()
        host = _compile(base / "TestHost.exe", version, "Auto", desktop_zip, agent_zip, test_host=True)
        for edition in EDITIONS:
            destination = base / ("fixture-" + edition)
            kind = "desktop" if edition in DESKTOP else "agent"
            expected = payloads[kind]["files"]
            run = subprocess.run([host, edition, "accept"], capture_output=True, timeout=120,
                                 creationflags=NO_WINDOW)
            if run.returncode:
                raise RuntimeError(f"{edition}: test helper exited {run.returncode}: {run.stderr[:500]!r}")
            repeat = subprocess.run([host, edition, "accept"], capture_output=True, timeout=30,
                                    creationflags=NO_WINDOW)
            if repeat.returncode != 1:
                raise ValueError(f"{edition}: installer did not reject an existing destination")
            if {p.name for p in destination.iterdir()} != set(expected) | {CONFIG}:
                raise ValueError(f"{edition}: installed files differ")
            if json.loads((destination / CONFIG).read_text("utf8")) != dict(version=version, edition=edition):
                raise ValueError(f"{edition}: edition or version mismatch")
            for name, info in expected.items():
                if _hash(destination / name) != info["sha256"]:
                    raise ValueError(f"{edition}: {name} failed verification")
            results[edition] = dict(ok=True, payload=kind, files=len(expected), sha256=payloads[kind]["sha256"])
            # Keep peak scratch space bounded even for large production packages.
            for name in [*expected, CONFIG]:
                (destination / name).unlink()
            destination.rmdir()
    return results
