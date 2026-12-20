"""Build the WebView2 frontend and package it with the Python data engine."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from PIL import Image,ImageDraw
from winbuild.version_resource import resource

ROOT=Path(__file__).resolve().parents[1]
# Linux python3 imports plain source files, not the Windows PyInstaller module archive.
WSL_SOURCES = ("__init__", "catalog", "collect", "experiment", "record", "restore",
               "store", "worker", "maintenance", "ops")
SDK="https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3537.50/microsoft.web.webview2.1.0.3537.50.nupkg"
HASH="5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa"


def make_icon(target):
    im=Image.new("RGBA",(1024,1024))
    g=ImageDraw.Draw(im)
    g.rounded_rectangle((15,15,1008,1008),radius=238,fill="#1277fa")
    mask=im.getchannel("A")
    for y in range(1024):
        f=y/1024
        g.line((0,y,1023,y),fill=(int(69-60*f),int(180-92*f),int(255-18*f)))
    im.putalpha(mask)
    for i,c in [(2,"#9acfff"),(1,"#c8eaff"),(0,"#ffffff")]:
        y=327+173*i
        g.polygon([(112,y),(512,y-189),(912,y),(512,y+189)],fill=c)
    im.resize((256,256),Image.Resampling.LANCZOS).save(target,sizes=[(i,i) for i in [16,20,24,32,40,48,64,128,256]])


def host(target, sdk):
    from tracefs.pdf_ocr import build_worker
    from winbuild.hardware_build import build as build_hardware
    target.mkdir(parents=True,exist_ok=True)
    build_hardware(target)
    build_worker(target)
    if not sdk:
        sdk=target.parent/"webview2.zip"
        if not sdk.exists():
            urllib.request.urlretrieve(SDK,sdk)
    if hashlib.sha256(sdk.read_bytes()).hexdigest()!=HASH:
        raise ValueError("Unexpected Microsoft.Web.WebView2 package")
    parts=["lib/net462/Microsoft.Web.WebView2."+s+".dll" for s in ("Core","WinForms")]
    with zipfile.ZipFile(sdk) as z:
        for f in parts+["runtimes/win-x64/native/WebView2Loader.dll","LICENSE.txt"]:
            (target/Path(f).name).write_bytes(z.read(f))
    icon=target/"TraceFS.ico"
    make_icon(icon)
    csc=Path(os.environ["WINDIR"])/"Microsoft.NET"/"Framework64"/"v4.0.30319"/"csc.exe"
    cmd=[str(csc),"/nologo","/optimize+","/codepage:65001","/target:winexe","/platform:x64",
         "/r:System.Windows.Forms.dll","/r:System.Drawing.dll","/r:System.Web.Extensions.dll",
         "/win32icon:"+str(icon),"/out:"+str(target/"TraceFS.Host.exe")]
    cmd.extend("/r:"+str(target/Path(f).name) for f in parts)
    subprocess.run([*cmd,str(ROOT/"winbuild"/"Shell.cs")],check=True)
    for p in sorted((ROOT/"web").iterdir()):
        if p.suffix in (".html",".css",".js",".svg"):
            (target/"web").mkdir(exist_ok=True)
            shutil.copyfile(p,target/"web"/p.name)


def package(target, folder):
    with tempfile.TemporaryDirectory(prefix="freeze-",dir=target) as temp:
        stage=Path(temp)
        cmd=[sys.executable,"-B","-m","PyInstaller","--onefile","--noconfirm","--noupx",
             "--windowed","--name","TraceFS","--icon",str(folder/"TraceFS.ico"),
             "--version-file",str(resource(stage)),"--paths",str(ROOT),
             "--specpath",str(stage),"--workpath",str(stage/"work"),"--distpath",str(target)]
        def data(file,dest):
            cmd.extend(["--add-data",str(file)+os.pathsep+dest])
        native=ROOT/"runtime"/"nobodywho.pyd"
        from tracefs.semantic.native import RUNTIME_HASH
        from tracefs.store import sha256
        if not native.is_file() or sha256(native)!=RUNTIME_HASH:
            raise ValueError("Please run python -m winbuild.prepare_native before packaging")
        cmd.extend(["--add-binary",str(folder/"TraceFS.Hardware.exe")+os.pathsep+".",
                    "--add-binary",str(native)+os.pathsep+"runtime",
                    "--add-binary",str(Path(sys.base_prefix)/"python3.dll")+os.pathsep+".",
                    "--exclude-module","numpy","--exclude-module","PIL.AvifImagePlugin",
                    "--hidden-import","multiprocessing.popen_spawn_win32"])
        from importlib.metadata import distribution
        license_file=next(f for f in distribution("Pillow").files if f.name=="LICENSE" and ".dist-info" in str(f))
        data(license_file.locate(),"notices/Pillow")
        data(ROOT/"winbuild"/"EUPL-1.2.txt","notices")
        data(ROOT/"winbuild"/"THIRD_PARTY.txt","notices")
        for name in ("TraceFS.Host.exe","Microsoft.Web.WebView2.Core.dll","Microsoft.Web.WebView2.WinForms.dll",
                     "WebView2Loader.dll","LICENSE.txt"):
            data(folder/name,".")
        data(ROOT/"web","web")
        data(ROOT/"runtime"/"tracefs-disk.exe","runtime")
        data(folder/"TraceFS.Ocr.exe","runtime")
        data(folder/"pdfium.dll","runtime")
        data(folder/"LicenseRef-PdfiumThirdParty.txt","notices/PDFium")
        for filename in ("visual_worker.py","visual_qwen.py","visual_model.json","visual_demand.py",
                         "visual_profile.py","vl_stage_text.py","vl_stage_vision.py"):
            data(ROOT/"tracefs"/filename,"tracefs")
        data(ROOT/"tracefs"/"visual_install.json","tracefs")
        for name in WSL_SOURCES:
            data(ROOT/"tracefs"/(name+".py"),"tracefs")
        for lic in ("LICENSE_PYTHON.txt","LICENSE.txt"):
            if (Path(sys.prefix)/lic).is_file():
                data(Path(sys.prefix)/lic,"notices")
                break
        cmd.append(str(ROOT/"winbuild"/"studio.py"))
        subprocess.run(cmd,cwd=ROOT,env=dict(os.environ,PYINSTALLER_CONFIG_DIR=str(stage/"cache")),check=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,default=ROOT/"work"/"studio")
    p.add_argument("--sdk",type=Path)
    p.add_argument("--host-only",action="store_true")
    args=p.parse_args()
    target=args.out.resolve()
    host(target/"host",args.sdk)
    if not args.host_only:
        package(target,target/"host")
