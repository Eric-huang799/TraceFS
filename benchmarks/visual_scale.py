"""Storage/score cost only. Seeded random vectors, no real image or model throughput claims."""
import os
os.environ.update(OPENBLAS_NUM_THREADS="2",MKL_NUM_THREADS="2",OMP_NUM_THREADS="4")
from pathlib import Path
import json
import statistics
import tempfile
import numpy as np
from tracefs.visual_worker import Gallery


class Stub:
    width=2048
    def encode(self,frames=(),text=""):
        return self.vector


def measure(n):
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        path=folder/"data.sqlite3"
        stub=Stub()
        index=Gallery(path,folder,stub)
        rng=np.random.default_rng(7054)
        try:
            with index.db:
                for start in range(0,n,1024):
                    v=rng.standard_normal((min(1024,n-start),stub.width),dtype=np.float32)
                    v/=np.linalg.norm(v,axis=1,keepdims=True)
                    stub.vector=v[-1:].copy()
                    index.db.executemany("INSERT INTO vectors(sha,vec) VALUES(?,?)",
                        ((int(start+j).to_bytes(32,"little"),row.tobytes()) for j,row in enumerate(v.astype("<f2"))))
                index.db.executemany("INSERT INTO files VALUES(?,?,?,?,?,?)",
                    ((str(folder/str(i)),1,0,"webp" if i%4==0 else "png",i,1) for i in range(1,n+1)))
            index.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            index.page=lambda offset:index.last_search
            cold=index.search("synthetic")
            assert index.ranked[0][1][0]==n
            runs=[index.search("synthetic")["ms"] for _ in range(7)]
            return dict(vectors=n,width=stub.width,sqlite_mib=round(path.stat().st_size/2**20,2),
                        matrix_mib=round(sum(a.nbytes for _,a in index.blocks)/2**20,2),
                        first_read_ms=cold["ms"],median_warm_ms=statistics.median(runs),warm_ms=runs)
        finally:
            index.close()


if __name__=="__main__":
    print(json.dumps([measure(n) for n in (10000,100000)],indent=2))
