"""Verify the subset launched by WSL, without ambient site packages or the source tree."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class WorkerBundleTests(unittest.TestCase):
    def test_frozen_wsl_payload_imports_standalone(self):
        from winbuild.compile_ui import WSL_SOURCES
        src=Path(__file__).resolve().parents[1]/"tracefs"
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)/"tracefs"
            out.mkdir()
            for name in WSL_SOURCES:
                shutil.copyfile(src/(name+".py"),out/(name+".py"))
            env={k:v for k,v in os.environ.items() if not k.upper().startswith("PYTHON")}
            run=subprocess.run([sys.executable,"-B","-S","-X","utf8","-c",
                                "from tracefs.worker import emit_file"],cwd=temp,
                               env=env,capture_output=True,timeout=30)
            self.assertEqual(run.returncode,0,run.stderr.decode("utf8","replace"))
