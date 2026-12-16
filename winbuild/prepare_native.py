"""Install one pinned binary into the source tree, never global site-packages."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from tracefs.semantic.native import RUNTIME_HASH,runtime_file

WHEEL="nobodywho-6.0.0-cp39-abi3-win_amd64.whl"
DIGEST="92dfa536a4238af18f5ee570c1a4dde9ed1c96f3d5c6ac051d400d7a441f4beb"


def prepare(wheel):
    if hashlib.sha256(wheel.read_bytes()).hexdigest()!=DIGEST:
        raise ValueError("需要原版 NobodyWho 6.0.0 Windows x64 wheel，SHA-256 不符")
    with zipfile.ZipFile(wheel) as z:
        data=z.read("nobodywho/nobodywho.pyd")
    if hashlib.sha256(data).hexdigest()!=RUNTIME_HASH:
        raise ValueError("扩展模块校验失败")
    target=runtime_file()
    target.parent.mkdir(exist_ok=True)
    if target.exists() and target.read_bytes()==data:
        print("推理组件已就绪")
        return
    with target.open("xb") as f:
        f.write(data)
    print(target)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--wheel",type=Path)
    args=parser.parse_args()
    if args.wheel:
        prepare(args.wheel)
    else:
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([sys.executable,"-m","pip","download","--only-binary=:all:","--no-deps",
                            "--dest",d,"nobodywho==6.0.0"],check=True)
            prepare(Path(d)/WHEEL)
