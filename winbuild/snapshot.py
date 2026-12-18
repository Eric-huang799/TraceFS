"""Build the windowed quick-entry executable for right-click snapshot creation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from winbuild.version_resource import resource

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix="snapshot-") as temp:
        stage = Path(temp)
        name = "TraceFS-Snapshot"
        cmd = [sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--windowed",
               "--noconfirm", "--noupx", "--name", name, "--paths", str(ROOT),
               "--specpath", str(stage), "--workpath", str(stage / "work"),
               "--distpath", str(target), "--version-file", str(resource(stage, name))]
        # The quick launcher must not bring in the visual/model stack, the
        # full-disk engine, or FastMCP.  Tkinter is deliberately kept for the
        # small progress window.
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


if __name__ == "__main__":
    build(ROOT / "work/studio")
