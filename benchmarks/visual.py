"""A reproducible offline retrieval exercise with synthetic, opaque image names."""
from pathlib import Path
import json
import math
import os
import random
import statistics
import tempfile
import time

os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
                  TOKENIZERS_PARALLELISM="false",OPENBLAS_NUM_THREADS="2",MKL_NUM_THREADS="2",OMP_NUM_THREADS="4")
from PIL import Image, ImageDraw
from tracefs.visual import runtime
from tracefs.visual_qwen import Qwen
from tracefs.visual_worker import Gallery, tick, GPU_BATCH

QUESTIONS=[
    "白底红色空心三角形", "深蓝色背景一颗黄色五角星",
    "绿色柱状图，从左到右越来越高", "蓝色折线一路下降，中间小幅反弹",
    "橙色和紫色组成的饼图", "黑白相间的棋盘格",
    "白色背景上的红色十字", "一个绿色的圆环，白色背景",
]


def fixtures(root):
    rng=random.Random(5759)
    paths=[]
    for i in range(136):
        im=Image.new("RGB",(480,352),"#0b2260" if i==1 else "white")
        draw=ImageDraw.Draw(im)
        if i==0:
            draw.polygon([(240,34),(80,310),(400,310)],outline="red",width=15)
        elif i==1:
            angles=[math.pi*j/5-math.pi/2 for j in range(10)]
            draw.polygon([(240+r*math.cos(a),176+r*math.sin(a))
                          for a,r in zip(angles,[154,62]*5)],fill="#ffda00")
        elif i==2:
            for j in range(6):
                draw.rectangle((42+j*68,280-46*j,91+j*68,313),fill="#159452")
        elif i==3:
            draw.line([(28,20),(28,319),(456,319)],fill="gray",width=3)
            draw.line([(30,32),(133,103),(201,147),(290,108),(332,191),(441,285)],fill="#1865db",width=9)
        elif i==4:
            draw.ellipse((91,27,389,325),fill="#6f2cc0")
            draw.pieslice((91,27,389,325),-90,30,fill="orange")
        elif i==5:
            for j in range(8):
                for k in range(8):
                    if (j+k)%2:
                        draw.rectangle((64+44*j,k*44,107+44*j,k*44+43),fill="black")
        elif i==6:
            draw.rectangle((196,33,284,319),fill="red")
            draw.rectangle((97,132,383,220),fill="red")
        elif i==7:
            draw.ellipse((100,36,380,316),outline="#139544",width=32)
        else:
            color=rng.choice(["#1988d3","#6633ba","#149056","#de5b23","#bd263e","#222534"])
            points=[(rng.randint(30,449),rng.randint(30,321)) for _ in range(rng.randint(3,16))]
            if i%4==0:
                draw.line(sorted(points),fill=color,width=6)
            elif i%4==1:
                for j in range(7):
                    draw.rectangle((32+j*59,rng.randint(30,292),76+j*59,310),fill=color)
            else:
                for x,y in points:
                    shape=draw.rectangle if i%4==2 else draw.ellipse
                    shape((x-24,y-24,x+24,y+24),fill=color)
        ext=("webp","png","jpg","png")[i%4]
        path=root/f"{rng.getrandbits(56):014x}.{ext}"
        im.save(path)
        when=1700000000+i*120
        os.utime(path,(when,when))
        paths.append(path)
    return paths


def main():
    with tempfile.TemporaryDirectory() as tmp:
        src=Path(tmp)/"images"
        src.mkdir()
        paths=fixtures(src)
        encoder=Qwen(runtime()[1])
        db=Gallery(src.parent/"idx.sqlite3",src,encoder)
        try:
            build=list(db.build())[-1]
            assert build["encoded"]==build["unique"]==136
            results=[]
            for i,q in enumerate(QUESTIONS):
                t=time.perf_counter()
                result=db.search(text=q)
                elapsed=tick(t)
                rank=next(j+1 for j,(_,r) in enumerate(db.ranked) if r[1]==str(paths[i]))
                results.append(dict(question=q,filename=paths[i].name,old_time_rank=len(paths)-i,
                                    rank=rank,ms=result["ms"],query_ms=result["query_ms"],
                                    rank_ms=result["rank_ms"],with_thumbnails_ms=elapsed))
            reference=Path(tmp)/"ref.png"
            with Image.open(paths[0]) as im:
                im.resize((282,208)).save(reference)
            ref=db.search(reference=str(reference))
            ref_rank=next(j+1 for j,(_,r) in enumerate(db.ranked) if r[1]==str(paths[0]))
            webp=db.search(text=QUESTIONS[0],extensions=["webp"])
            assert all(Path(r[1]).suffix==".webp" for _,r in db.ranked)
            again=list(db.build())[-1]
            assert again["encoded"]==0 and again["reused"]==136
            report=dict(model="Qwen3-VL-Embedding-2B",device=encoder.label,load_ms=encoder.load_ms,
                        peak_cuda_MiB=round(encoder.torch.cuda.max_memory_allocated()/2**20,2) if encoder.device=="cuda" else None,
                        batch=GPU_BATCH,build=build,images_per_s=round(136000/build["elapsed"],2),repeat=again,
                        top1=sum(x["rank"]==1 for x in results),top3=sum(x["rank"]<=3 for x in results),
                        median_ms=statistics.median(x["ms"] for x in results),
                        median_with_thumbnails_ms=statistics.median(x["with_thumbnails_ms"] for x in results),
                        reference_rank=ref_rank,reference_ms=ref["ms"],webp_only=webp["count"],queries=results)
            print(json.dumps(report,ensure_ascii=False,indent=2))
        finally:
            db.close()


if __name__=="__main__":
    main()
