"""Matched end-to-end timings of a real plotting script, with and without TraceFS."""
import argparse
from contextlib import nullcontext
import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from demo_wsl import prepare, linux_sample, hashes
from .disk import ROOT, check, MiB
from tracefs.catalog import catalog, snapshot
from tracefs.restore import restore
from tracefs.trace import trace


def timed(cmd, cwd):
    t = time.perf_counter_ns()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=60)
    ms = (time.perf_counter_ns()-t)/1e6
    check(p.returncode==0,(p.stdout,p.stderr))
    return ms,p.stdout


def costs(base, distro, count, writer):
    with (linux_sample(distro) if distro else nullcontext((None,None))) as (info, ask):
        if distro:
            src=info["root"]
            cmd=["wsl.exe","-d",distro,"--cd",src,"--exec","python3","-B","-X","utf8","plot.py"]
        else:
            src=base/"plot"
            prepare(src,1)
            cmd=[sys.executable,"-B","-X","utf8","plot.py"]
        expected=None
        for trial in range(count+1):
            repo=base/("lib"+str(trial))
            for mode in (["record","script"] if trial%2==0 else ["script","record"]):
                # Both arms start without a previous output. A timestamp-only rewrite
                # cannot be used as evidence of a newly produced file.
                if distro:
                    ask("reset_output")
                else:
                    (src/"loss.png").unlink(missing_ok=True)
                if mode=="script":
                    ms,_=timed(cmd,ROOT if distro else src)
                else:
                    cli=[sys.executable,"-B","-S","-X","utf8","-m","tracefs","--repo",repo,"--json",
                         "run",src,"--label","U1","--run","A","--script","plot.py",
                         "--input","scores.csv","--config","settings.json","--output","loss.png"]
                    if distro:
                        cli.extend(["--wsl",distro])
                    ms,payload=timed(cli,ROOT)
                    result=json.loads(payload)
                    check(result["verified_inputs"]==3 and result["objects"]==4,result)
                actual=ask("inspect")["hashes"] if distro else hashes(src)
                if expected is None:
                    expected=actual
                check(actual==expected,"Declared files changed")
                if mode=="record":
                    with catalog(repo) as db:
                        hit=trace(db,repo,actual["loss.png"])
                        check(hit["runs"][0]["evidence"]=="observed",hit)
                if trial:
                    writer.writerow(["WSL" if distro else "Windows",trial,mode,ms,actual["loss.png"]])


def boundary(folder):
    src=folder/"limit"
    src.mkdir()
    for size in [64*MiB,64*MiB+1]:
        with (src/str(size)).open("wb") as f:
            f.seek(size-1)
            f.write(b"z")
    (src/"notes.txt").write_bytes(b"original")
    repo=folder/"boundary"
    snap=snapshot(repo,src,"cap")
    check(snap["index_only"]==1 and snap["objects"]==2, snap)
    (src/"notes.txt").unlink()
    with catalog(repo) as db:
        dest=folder/"recovered"
        report=restore(db,repo,"cap",dest)
        check(not dest.exists() and [(x["path"],x["problem"]) for x in report["issues"]]
              == [(str(64*MiB+1),"index_only")],report)
        restored=restore(db,repo,"cap",dest,file="notes.txt")
        check((dest/"notes.txt").read_bytes()==b"original", restored)
        return dict(archived_objects=snap["objects"],index_only_bytes=64*MiB+1,
                    whole_blocked=True,verified_single=restored["verified"])


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--smoke",action="store_true")
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--distro")
    args=p.parse_args()
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/"run.csv").open("x",newline="",encoding="utf-8") as f:
        writer=csv.writer(f)
        writer.writerow(["source","trial","mode","ms","sha256"])
        for d in ([None,args.distro] if args.distro else [None]):
            with TemporaryDirectory(dir=out) as temp:
                costs(Path(temp),d,1 if args.smoke else 8,writer)
    if not args.smoke:
        with TemporaryDirectory(dir=out) as temp:
            (out/"boundary.json").write_text(json.dumps(boundary(Path(temp)),indent=2),encoding="utf-8")
    print("run cost checks passed")


if __name__=="__main__":
    main()
