"""Build the optional console executable used by MCP clients over stdio."""
from importlib.metadata import distribution
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from winbuild.hardware_build import build as build_hardware
from winbuild.version_resource import resource

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix="agent-") as temp:
        stage = Path(temp)
        name = "TraceFS-Agent"
        cmd = [sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--console",
               "--noconfirm", "--noupx", "--name", name, "--paths", str(ROOT),
               "--specpath", str(stage), "--workpath", str(stage/"work"),
               "--distpath", str(target), "--version-file", str(resource(stage, name)),
               "--copy-metadata", "mcp", "--collect-data", "jsonschema_specifications",
               "--hidden-import", "anyio._backends._asyncio"]
        # These run in the separate visual Python process, or are optional
        # integrations from the developer's environment.
        for mod in ("torch", "transformers", "numpy", "IPython", "pandas", "scipy",
                    "pytest", "tkinter", "matplotlib", "PIL", "jupyter", "notebook",
                    "sklearn", "PyQt5", "PyQt6", "PySide6", "uvloop", "grpc",
                    "sqlalchemy", "orjson", "email_validator", "boto3", "trio", "jinja2"):
            cmd.extend(["--exclude-module", mod])

        def data(path, dest):
            cmd.extend(["--add-data", str(path)+os.pathsep+dest])

        cmd.extend(["--add-binary", str(build_hardware(stage))+os.pathsep+"."])
        data(ROOT/"runtime/tracefs-disk.exe", "runtime")
        data(ROOT/"disk-rs/MIT.txt", "notices/ev")
        for f in ("visual_worker.py", "visual_qwen.py", "visual_model.json", "visual_demand.py",
                  "visual_profile.py", "vl_stage_text.py", "vl_stage_vision.py"):
            data(ROOT/"tracefs"/f, "tracefs")
        data(ROOT/"tracefs"/"visual_install.json", "tracefs")
        for pkg in ("mcp", "anyio", "pydantic", "pydantic-core", "starlette", "click",
                    "pyjwt", "jsonschema", "uvicorn", "httpx", "httpcore", "sniffio",
                    "jsonschema-specifications", "referencing", "rpds-py", "attrs", "h11",
                    "pywin32", "python-multipart", "pydantic-settings", "sse-starlette",
                    "httpx-sse", "typing-inspection", "typing-extensions", "colorama",
                    "annotated-types", "certifi", "idna", "python-dotenv"):
            try:
                files = distribution(pkg).files or ()
            except ModuleNotFoundError:
                continue
            for file in files:
                if "license" in file.name.lower() and ".dist-info" in str(file) and file.locate().is_file():
                    data(file.locate(), "notices/"+pkg)
        for f in ("LICENSE_PYTHON.txt", "LICENSE.txt"):
            if (Path(sys.prefix)/f).is_file():
                data(Path(sys.prefix)/f, "notices")
                break
        cmd.append(str(ROOT/"tracefs/mcp_server.py"))
        subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, PYINSTALLER_CONFIG_DIR=str(stage/"cache")),
                       check=True)


if __name__ == "__main__":
    build(ROOT/"work/studio")
