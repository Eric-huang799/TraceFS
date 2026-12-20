"""Build the shared, local Windows hardware probe in the caller's staging folder."""
import os
from pathlib import Path
import subprocess


def build(target: Path) -> Path:
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    output = target / "TraceFS.Hardware.exe"
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = Path(__file__).resolve().with_name("Hardware.cs")
    subprocess.run([str(compiler), "/nologo", "/platform:x64", "/target:exe",
                    "/optimize+", "/codepage:65001", "/define:TRACEFS_HARDWARE_EXE",
                    "/out:" + str(output), str(source)], check=True)
    return output
