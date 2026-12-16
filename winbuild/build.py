"""Run from the project root with python -B -m winbuild.build."""
import argparse
from importlib.metadata import distribution
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw
import tkinterdnd2
from demo import draw

ROOT = Path(__file__).resolve().parents[1]


def icon(path):
    # Match the three stacked snapshots on the toolbar.
    im = Image.new("RGBA", (1024,1024))
    g = ImageDraw.Draw(im)
    g.rounded_rectangle((8,8,1015,1015), radius=220, fill="#102943")
    for center, color in [(690,"#5498F8"),(512,"#85C5FA"),(334,"#58D9C4")]:
        shape = [(122,center),(512,center-184),(902,center),(512,center+184)]
        g.polygon(shape, fill=color)
        g.line(shape+[shape[0]],fill="#102943",width=35,joint="curve")
    im.resize((256,256), Image.Resampling.LANCZOS).save(
        path, sizes=[(n,n) for n in (16,20,24,32,40,48,64,96,128,256)])


def build(target):
    if sys.platform != "win32" or platform.machine().upper()!="AMD64" or sys.maxsize < 2**32:
        raise SystemExit("Use a Windows x64 Python environment.")
    target.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="build-",dir=target) as tmp:
        stage=Path(tmp)
        assets=stage/"samples"
        assets.mkdir()
        draw(assets/"V1",1)
        draw(assets/"V2",3)
        ico=stage/"TraceFS.ico"
        icon(ico)
        cmd=[sys.executable, "-B", "-m", "PyInstaller", "--noconfirm", "--noupx",
             "--onefile", "--windowed", "--name", "TraceFS", "--icon", str(ico),
             "--version-file", str(ROOT/"winbuild"/"version.txt"), "--paths", str(ROOT),
             "--specpath", str(stage), "--workpath", str(stage/"work"), "--distpath", str(target)]
        def data(source, dest):
            cmd.extend(["--add-data", f"{source}{os.pathsep}{dest}"])
        data(assets, "samples")
        data(ico, ".")
        # WSL runs its own python3 against this small set of regular source files.
        for name in ("__init__", "catalog", "collect", "experiment", "record", "restore", "store", "worker"):
            data(ROOT/"tracefs"/(name+".py"), "tracefs")
        rel="tkinterdnd2/tkdnd/win-x64"
        for path in (Path(tkinterdnd2.__file__).parent.parent/rel).iterdir():
            if path.suffix in (".tcl",".dll"):
                data(path, rel)
        for package in ("tkinterdnd2",):
            license_text=distribution(package).read_text("LICENSE")
            if license_text:
                notice=stage/(package+"-LICENSE.txt")
                notice.write_text(license_text,encoding="utf-8")
                data(notice, "notices")
        for license_path in [Path(sys.prefix)/"LICENSE_PYTHON.txt", Path(sys.prefix)/"LICENSE.txt"]:
            if license_path.is_file():
                data(license_path, "notices")
                break
        cmd.append(str(ROOT/"winbuild"/"launch.py"))
        env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(stage/"cache"))
        subprocess.run(cmd, env=env, cwd=ROOT, check=True)
        print(target/"TraceFS.exe")


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=ROOT/"work"/"windows")
    build(p.parse_args().out.resolve())
