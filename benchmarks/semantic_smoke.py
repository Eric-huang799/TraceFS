"""A synthetic chart smoke test with real local inference, never an accuracy benchmark."""
import argparse
import json
from pathlib import Path
import time

from tracefs.catalog import snapshot


def charts(src):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    labels=[
        "绿色的折线总体下降，中间有波动", "红色折线持续向上增长",
        "蓝色柱状图", "彩色饼图", "紫色散点图",
        "橙色的波浪形曲线", "红蓝相间的热力图", "黑色的水平直线"]
    for i in range(len(labels)):
        figure,ax=plt.subplots(figsize=(5,3),dpi=110)
        if i==0: ax.plot([9,6,7,3,4,1],color="green",marker="o",linewidth=3)
        if i==1: ax.plot([1,2,3,4,5,6,7],color="red",linewidth=4)
        if i==2: ax.bar(range(6),[3,2,5,4,7,6],color="#1675f9")
        if i==3: ax.pie([5,3,2,6],colors=["#ffa600","#17ac8f","#476dec","#e45464"])
        if i==4: ax.scatter([1,5,3,3,2,6,7,6,2,4,3],[5,6,7,4,3,6,1,2,2,6,5],s=126,c="#9232d1")
        if i==5:
            import math
            ax.plot([math.sin(x/10) for x in range(184)],color="darkorange",linewidth=3)
        if i==6: ax.imshow([[(-1)**(x+y) for x in range(8)] for y in range(6)],cmap="bwr")
        if i==7: ax.plot([1]*6,color="black",linewidth=5)
        figure.tight_layout()
        figure.savefig(src/f"{i}.png")
        plt.close(figure)
    return labels


def trends(src):
    """Challenge set where color alone cannot distinguish the target."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    items=[
        ("蓝色曲线先下降再上升，像一个 V", "royalblue",[9,7,5,3,1,3,5,7,9]),
        ("蓝色线条先升后降，像一座山", "royalblue",[1,3,5,7,9,7,5,3,1]),
        ("蓝色的水平线，数值从头到尾不变", "royalblue",[5]*9),
        ("蓝色折线逐步升高，像楼梯", "royalblue",[1,3,3,5,5,7,7,9,9]),
        ("红色线条一开始迅速下降，接着变平", "crimson",[10,4,2,1.5,1.2,1.1,1.06,1.01,1]),
        ("红色曲线越升越快，最后陡然冲高", "crimson",[1,1.01,1.06,1.1,1.2,1.5,2,4,10]),
        ("只有中间一个红色尖峰，其他位置接近零", "crimson",[0,0,0,0,10,0,0,0,0]),
        ("红色的锯齿，反复上下震荡", "crimson",[1,9,1,9,1,9,1,9,1])]
    for i,(_,color,points) in enumerate(items):
        fig,ax=plt.subplots(figsize=(5,3),dpi=110)
        ax.plot(points,color=color,linewidth=4,drawstyle="steps-post" if i==3 else "default")
        ax.set_ylim(-1,11)
        fig.tight_layout()
        fig.savefig(src/f"{i}.png")
        plt.close(fig)
    return [x[0] for x in items]


def run(folder,challenge=False):
    folder.mkdir(parents=True,exist_ok=True)
    src,repo=folder/"charts",folder/"archive"
    src.mkdir()
    labels=trends(src) if challenge else charts(src)
    snapshot(repo,src,"A")
    snapshot(repo,src,"B")
    from tracefs.semantic import LocalSearch
    engine=LocalSearch(repo)
    t=time.perf_counter()
    built=engine.build()
    elapsed=time.perf_counter()-t
    reused=engine.build()
    print("Index",built,"seconds",elapsed,"reuse",reused,flush=True)
    rows=[]
    for i,q in enumerate(labels):
        start=time.perf_counter()
        matches=engine.query(q,limit=8)["hits"]
        ms=(time.perf_counter()-start)*1000
        names=[m["versions"][0]["path"] for m in matches]
        rank=names.index(f"{i}.png")+1
        raw=sorted(matches,key=lambda h:(-h["similarity"],h["sha256"]))
        raw_names=[m["versions"][0]["path"] for m in raw]
        raw_rank=raw_names.index(f"{i}.png")+1
        rows.append(dict(query=q,expected=i,rank=rank,latency_ms=ms,ranking=names,
                         cosine_rank=raw_rank,cosine_ranking=raw_names))
        print(q,raw_rank,"->",rank,round(ms,1),flush=True)
    result=dict(built=built,elapsed_s=elapsed,reused=reused,queries=rows,
                suite="trends" if challenge else "charts",model_revision=engine.space.model.revision,
                top1=sum(r["rank"]==1 for r in rows),top3=sum(r["rank"]<=3 for r in rows),
                captions={h["versions"][0]["path"]:h["caption"] for h in matches})
    engine.provider.close()
    (folder/"result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    p.add_argument("--challenge",action="store_true")
    args=p.parse_args()
    run(args.folder.resolve(),args.challenge)
