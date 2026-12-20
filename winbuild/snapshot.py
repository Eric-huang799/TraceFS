"""Build the C# quick-entry front end and its Python snapshot worker."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from tracefs.version import VERSION
from winbuild.compile_ui import make_icon
from winbuild.hardware_build import build as build_hardware
from winbuild.version_resource import resource

ROOT = Path(__file__).resolve().parents[1]


def build_worker(target, stage):
    name = "TraceFS-Snapshot-Worker"
    icon = stage / "TraceFS.ico"
    make_icon(icon)
    # The C# front starts this helper with CreateNoWindow; a console build
    # guarantees that redirected stdout is available for the JSON protocol.
    cmd = [sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--console",
           "--noconfirm", "--noupx", "--name", name, "--paths", str(ROOT),
           "--specpath", str(stage), "--workpath", str(stage / "work"),
           "--distpath", str(target), "--version-file", str(resource(stage, name)),
           "--icon", str(icon),
           "--add-binary", str(build_hardware(stage)) + os.pathsep + "."]
    for mod in ("torch", "transformers", "numpy", "IPython", "pandas", "scipy",
                "pytest", "tkinter", "matplotlib", "PIL", "jupyter", "notebook",
                "sklearn", "PyQt5", "PyQt6", "PySide6", "mcp", "anyio", "pydantic",
                "starlette", "uvicorn", "httpx", "sqlalchemy", "orjson", "grpc",
                "trio", "jinja2"):
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(ROOT / "winbuild" / "snapshot_launch.py"))
    subprocess.run(cmd, cwd=ROOT,
                   env=dict(os.environ, PYINSTALLER_CONFIG_DIR=str(stage / "cache")),
                   check=True)


def build_front(target, stage):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-.]?[0-9A-Za-z]+)?", VERSION)
    if not match:
        raise ValueError("Expected major.minor.patch with an optional prerelease suffix")
    numbers = (*map(int, match.groups()), 0)
    icon = stage / "TraceFS.ico"
    if not icon.is_file():
        make_icon(icon)
    version = stage / "SnapshotVersion.cs"
    version.write_text(
        "[assembly: System.Reflection.AssemblyTitle(\"TraceFS 快照\")]\n"
        "[assembly: System.Reflection.AssemblyProduct(\"TraceFS\")]\n"
        f"[assembly: System.Reflection.AssemblyVersion(\"{numbers[0]}.{numbers[1]}.{numbers[2]}.{numbers[3]}\")]\n"
        f"[assembly: System.Reflection.AssemblyFileVersion(\"{numbers[0]}.{numbers[1]}.{numbers[2]}.{numbers[3]}\")]\n"
        f"[assembly: System.Reflection.AssemblyInformationalVersion(\"{VERSION}\")]\n",
        encoding="utf-8")
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    cmd = [str(csc), "/nologo", "/optimize+", "/codepage:65001",
           "/target:winexe", "/platform:x64",
           "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
           "/r:System.Web.Extensions.dll",
           "/win32icon:" + str(icon),
           "/out:" + str(target / "TraceFS-Snapshot.exe"),
           str(ROOT / "winbuild/SnapshotShell.cs"), str(version)]
    subprocess.run(cmd, cwd=ROOT, check=True)


def build(target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix="snapshot-") as temp:
        stage = Path(temp)
        build_worker(target, stage)
        build_front(target, stage)


if __name__ == "__main__":
    build(ROOT / "work/studio")
