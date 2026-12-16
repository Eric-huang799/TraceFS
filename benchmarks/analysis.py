"""Audit benchmark evidence before summarizing or plotting any results."""
from collections import defaultdict
from pathlib import Path
import csv
import json
import math
import statistics as stats


def read_csv(path):
    with path.open(encoding="utf-8",newline="") as fh:
        return list(csv.DictReader(fh))


def check(cond, detail):
    if not cond:
        raise ValueError(str(detail))


def describe(values):
    x = sorted(values)
    return dict(n=len(x), minimum=min(x), median=stats.median(x),
                p95=x[math.ceil(len(x)*0.95)-1], maximum=max(x))


TAGS = ["tiny", "small", "copies", "many", "medium", "large"]
SCALES = [1000,10000,100000,1000000]
NAMES = ["128 × 4 KiB", "1,024 × 4 KiB", "1,024 × 4 KiB · 75% 重复",
         "4,096 × 4 KiB", "128 × 1 MiB", "8 × 16 MiB"]
TITLE = dict(zip(TAGS,NAMES))
PAIRS = ["small","medium","large"]


class Results:
    def __init__(self, folder):
        self.root = Path(folder)
        for name in ("disk","index","accuracy"):
            setattr(self,name,json.loads((self.root / (name+".json")).read_text(encoding="utf-8")))
        check(self.disk["complete"] and self.index["complete"], "run incomplete")
        check(self.disk["repeats"]==3, "full run required")
        check(len(self.accuracy)==24 and len({i["case"] for i in self.accuracy})==24, "case count")
        check(all(i["expected"]==i["trace"] for i in self.accuracy), "incorrect attribution")
        self.manifest = {}
        self.disk_ms, self.index_ms = defaultdict(list),defaultdict(list)
        self.full_files, self.full_bytes, self.single = 0,0,0
        self.new = {}
        self.disk_rows = read_csv(self.root/"disk.csv")
        self.index_rows = read_csv(self.root/"index.csv")
        self.trials = {}
        seen=set()
        for r in self.disk_rows:
            src, tag, phase = r["source"], r["case"], r["phase"]
            k = (src,tag,phase)
            config = tuple(int(r[x]) for x in ("n","size","unique","changed"))
            n,size,uniq,change = config
            check(self.manifest.setdefault(tag,config)==config, "mismatched workload")
            trial = int(r["trial"])
            sample = int(r["sample"])
            key = (*k,trial,sample)
            check(1<=trial<=3 and key not in seen and float(r["ms"])>0, key)
            seen.add(key)
            if phase in ("first","rescan","update","index_only"):
                expect = dict(first=uniq,rescan=0,update=change,index_only=0)[phase]*size
                check(int(r["added"])==expect,key)
                check(int(r["objects"])==dict(first=uniq,rescan=uniq,update=uniq+change,index_only=0)[phase],key)
                self.new[k]=expect
            if phase=="restore":
                check(int(r["verified"])==n,key)
                self.full_files+=n
                self.full_bytes+=size*n
            if phase=="single":
                check(int(r["verified"])==1,key)
                self.single+=1
            self.disk_ms[k].append(float(r["ms"]))
            self.trials[key]=float(r["ms"])
        for tag in TAGS:
            for src in (["Windows","WSL"] if tag in PAIRS else ["Windows"]):
                if src=="WSL":
                    h=self.disk["manifests"]
                    check(h["WSL/"+tag]==h["Windows/"+tag],tag)
                for phase in ("first","rescan","update","preview","restore","single","index_only",
                              "trace_sha","trace_file","live" if src=="WSL" else "hash_scan"):
                    n=5 if phase=="live" else (7 if tag=="large" else 21) if phase.startswith("trace") else 1
                    for trial in (1,2,3):
                        for sample in range(1,n+1):
                            seen.remove((src,tag,phase,trial,sample))
        check(not seen,seen)
        self.dbsize={}
        for r in self.index_rows:
            k=int(r["n"]),r["phase"]
            check(float(r["ms"])>0 and int(r["sample"])==len(self.index_ms[k])+1,r)
            self.index_ms[k].append(float(r["ms"]))
            self.dbsize[k[0]]=int(r["db_bytes"])
        expected={"build":1,"sha_lookup":101,"name":101,"trace":101,"run":101,"ext":11,
                  "substring":7,"path":7,"page":7,"cli":11}
        check({k:len(v) for k,v in self.index_ms.items()} ==
              {(n,phase):cnt for n in SCALES for phase,cnt in expected.items()},"index coverage")

    def d(self,tag,phase,source="Windows"):
        return stats.median(self.disk_ms[source,tag,phase])

    def i(self,n,phase):
        return stats.median(self.index_ms[n,phase])

    def paired(self,tag,phase):
        return [self.trials["WSL",tag,phase,j,1]-self.trials["Windows",tag,phase,j,1]
                for j in range(1,4)]

    def summary(self,out):
        with (out/"summary.csv").open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(["suite","source","workload","phase","repeats","min_ms",
                             "median_ms","nearest_rank_p95_ms","max_ms"])
            for suite,groups in [("disk",self.disk_ms),("index",self.index_ms)]:
                for k,v in groups.items():
                    keys=k if suite=="disk" else ("Windows",*k)
                    writer.writerow([suite,*keys,*describe(v).values()])


if __name__=="__main__":
    import sys
    r=Results(sys.argv[1])
    print(len(r.disk_rows),len(r.index_rows),r.full_files,r.full_bytes,r.single)
    for tag in PAIRS:
        print(tag, r.paired(tag,"first"))
