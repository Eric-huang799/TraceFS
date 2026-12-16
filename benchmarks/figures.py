"""Five standalone quantitative charts for the TraceFS course report.

1. Compare indexed lookups with substring scans across four metadata volumes.
2. Show the file-count cost and the observable benefit of reusing objects.
3. Report paired WSL minus Windows differences to avoid conflating payloads.
4. Isolate deduplication effects for identical logical bytes and counts.
5. Separate hashing a query file from verifying its stored object.
All plotted masks and units are stated in the individual figure notes.
"""
import argparse
from pathlib import Path
import statistics as st
import sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.lines import Line2D
from matplotlib.ticker import NullLocator

from .analysis import Results, PAIRS, SCALES

NAVY, GRAY, LINE = "#142E49","#52647B","#DCE4EB"
BLUE, GREEN, ORANGE, VIOLET = "#2256B5","#007D74","#B35321","#74569D"
plt.rcParams.update({"font.family":"sans-serif", "font.sans-serif":["Microsoft YaHei","Arial","DejaVu Sans"],
    "font.size":8.5,"text.color":NAVY,"axes.labelcolor":GRAY,"xtick.color":GRAY,"ytick.color":GRAY,
    "svg.fonttype":"none","pdf.fonttype":42,"axes.spines.right":False,
    "axes.spines.top":False,"axes.spines.left":False,"axes.spines.bottom":False,
    "axes.linewidth":.75,"legend.frameon":False,"axes.unicode_minus":False,
    "figure.facecolor":"white","axes.facecolor":"white","savefig.facecolor":"white"})


def frame(number,category,title,note,rect):
    fig=plt.figure(figsize=(7.20472,4.56693),dpi=300)
    fig.text(.052,.924,f"TraceFS    /    {number:02d}     {category}",fontsize=8.5,color=BLUE,weight="bold")
    fig.text(.948,.924,"2026.12.15     WINDOWS 11",fontsize=7.6,ha="right",color=GRAY)
    fig.text(.05,.825,title,fontsize=14.3,weight="bold")
    fig.text(.052,.071,note,fontsize=7.25,color=GRAY,linespacing=1.65,va="center")
    ax=fig.add_axes(rect)
    ax.tick_params(length=0,pad=6)
    ax.set_axisbelow(True)
    return fig,ax


def legend(fig,series):
    handles=[Line2D([],[],color=c,marker=m,lw=0,markersize=5.5,label=s)
             for s,c,m in series]
    fig.legend(handles=handles,loc="center left",bbox_to_anchor=(.044,.755),
               ncol=len(series),borderaxespad=0,columnspacing=1.5,handletextpad=.25,fontsize=8)


def interval(ax,x,y,values,color,marker):
    low,high=min(values),max(values)
    ax.plot([low,high],[y,y],color=color,lw=1.4,solid_capstyle="round")
    ax.plot(x,y,marker=marker,mec=color,mfc=color,ms=4.5,ls="none")


def index_plot(r):
    fig,ax=frame(1,"索引检索","百万条合成记录中，按摘要反查的中位数低于 1 毫秒",
        "单次查询耗时（毫秒，对数轴）。点为中位数，竖线为最小至最大值。每个规模先预热 1 次。\n"
        "摘要查表与反查各 101 次，子串各 7 次。仅有合成索引，反查含运行关联，不含原文件与归档字节读取。",
        [.126,.205,.58,.52])
    ax.set_yscale("log")
    ax.set_ylim(.034,2100)
    ax.set_xlim(-.08,3.09)
    ax.set_xticks(range(4),["1 千条","1 万条","10 万条","100 万条"])
    ax.set_yticks([.1,1,10,100,1000],["0.1","1","10","100","1,000"])
    ax.yaxis.set_minor_locator(NullLocator())
    ax.grid(axis="y",color=LINE,lw=.65)
    for key,s,c,m in [("path","路径子串",ORANGE,"D"),("substring","文件名子串",VIOLET,"s"),
                      ("trace","按摘要反查",BLUE,"o"),("sha_lookup","仅摘要查表",GREEN,"^")]:
        y=[r.i(n,key) for n in SCALES]
        if min(y) <= 0:
            raise ValueError("Log values must be positive")
        ax.plot(range(4),y,marker=m,color=c,lw=1.6,ms=4.9,markeredgewidth=.5)
        for j,n in enumerate(SCALES):
            vals=r.index_ms[n,key]
            ax.plot([j,j],[min(vals),max(vals)],lw=1,color=c)
        ax.text(3.25,y[-1],s,va="center",ha="left",fontsize=8,color=c)
        ax.text(4.38,y[-1],f"{y[-1]:.3f}" if y[-1]<1 else f"{y[-1]:.1f}",
                va="center",ha="right",fontsize=8.3,color=c,weight="bold")
    return fig


def workload(r):
    fig,ax=frame(2,"文件归档","小文件越多，首次归档和整份恢复耗时越长",
        "横轴为秒，对数刻度。点为 3 个独立新库的中位数，线段为最小至最大值。全部为不同内容的 4 KiB 文件。\n"
        "重扫时修改约 5% 文件的末字节，仍对全目录计算摘要。整份恢复包括预检、复制与写后 SHA-256 校验。",
        [.19,.204,.682,.484])
    variants=[("首次归档",BLUE,"o"),("修改后重扫",GREEN,"s"),("整份恢复",ORANGE,"D")]
    legend(fig,variants)
    ax.set_xscale("log")
    ax.set_xlim(.068,42)
    ax.xaxis.set_minor_locator(NullLocator())
    ax.set_xticks([.1,.3,1,3,10,30],["0.1","0.3","1","3","10","30"])
    ax.set_ylim(-.47,2.49)
    ax.set_yticks([2,1,0],["128 个","1,024 个","4,096 个"])
    ax.grid(axis="x",color=LINE,lw=.65)
    for j,tag in enumerate(("tiny","small","many")):
        for k,key in enumerate(["first","update","restore"]):
            y=2-j+(.225*(1-k))
            vals=[v/1000 for v in r.disk_ms["Windows",tag,key]]
            val=st.median(vals)
            _,c,m=variants[k]
            interval(ax,val,y,vals,c,m)
            ax.text(1.115,y,f"{val:.2f} s",transform=ax.get_yaxis_transform(),
                    ha="right",va="center",fontsize=7.6,color=c)
    return fig


def paired(r):
    fig,ax=frame(3,"跨环境采集","WSL 与本地采集的差距随文件构成变化",
        "横轴为 WSL 减 Windows 的耗时差（毫秒）。每行 3 个点表示相同次序的配对差，短竖线为配对中位数。\n"
        "发行版已启动。两端初始文件清单和摘要一致，归档均写入 Windows。8 个大文件的更新量为 1 个文件。",
        [.235,.205,.665,.483])
    ax.set_xlim(-470,575)
    ax.set_ylim(-.5,2.5)
    ax.set_yticks([2,1,0],["1,024 × 4 KiB","128 × 1 MiB","8 × 16 MiB"])
    ax.set_xticks([-400,-200,0,200,400],["−400","−200","0","+200","+400"])
    ax.grid(axis="x",color=LINE,lw=.65)
    ax.axvline(0,color=GRAY,lw=.9)
    variants=[("首次归档",BLUE,"o"),("无变化重扫",VIOLET,"^"),("修改后重扫",GREEN,"s")]
    legend(fig,variants)
    for j,tag in enumerate(PAIRS):
        for k,key in enumerate(("first","rescan","update")):
            y=2-j+(.238*(1-k))
            vals=r.paired(tag,key)
            _,c,m=variants[k]
            ax.plot([min(vals),max(vals)],[y,y],color=c,alpha=.48,lw=.9)
            ax.scatter(vals,[y-.028,y,y+.028],color=c,s=11,marker=m)
            med=st.median(vals)
            ax.plot([med,med],[y-.073,y+.073],color=c,lw=1.15)
            ax.text(1.079,y,f"{med:+.0f}",transform=ax.get_yaxis_transform(),
                    ha="right",va="center",fontsize=7.6,color=c)
    return fig


def duplicate(r):
    fig,ax=frame(4,"内容去重","同为 1,024 个小文件，重复内容减少了首次归档耗时",
        "横轴为秒。条形为 3 次中位数，横线为最小至最大值。两组均为 1,024 个 4 KiB 文件，共 4 MiB。\n"
        "首次归档的内容对象分别为 4 MiB 和 1 MiB，不含数据库及文件系统开销。恢复时仍须写出 1,024 个独立文件。",
        [.209,.205,.701,.485])
    ax.set_xlim(0,4.45)
    ax.set_ylim(-.55,3.55)
    ax.set_xticks(range(5))
    ax.set_yticks([3,2,1,0],["首次归档","无变化重扫","修改后重扫","整份恢复"])
    ax.grid(axis="x",color=LINE,lw=.65)
    legend(fig,[("1,024 份不同内容",BLUE,"s"),("256 份不同内容，每份出现 4 次",GREEN,"s")])
    for j,key in enumerate(("first","rescan","update","restore")):
        for k,tag in enumerate(("small","copies")):
            c=(BLUE,GREEN)[k]
            vals=[v/1000 for v in r.disk_ms["Windows",tag,key]]
            y=3-j+(.175 if k==0 else -.175)
            ax.barh(y,st.median(vals),height=.25,color=c,alpha=.94)
            ax.plot([min(vals),max(vals)],[y,y],lw=1.2,color=NAVY,marker="|",ms=4)
            ax.text(1.067,y,f"{st.median(vals):.2f}",transform=ax.get_yaxis_transform(),
                    ha="right",fontsize=7.6,va="center",color=c)
    return fig


def trace_plot(r):
    fig,ax=frame(5,"读取与核验","反查 16 MiB 文件时，提供摘要可节省约一半时间",
        "横轴为毫秒。点为中位数，线段为最小至最大值。4 KiB 和 1 MiB 各 63 次，16 MiB 各 21 次。\n"
        "查询旧内容的两个历史版本，均复核归档对象。以文件查询时还需读入查询副本。三个样本库的文件数不同。",
        [.17,.205,.747,.485])
    ax.set_xlim(0,15.4)
    ax.set_ylim(-.55,2.55)
    ax.set_yticks([2,1,0],["4 KiB","1 MiB","16 MiB"])
    ax.set_xticks([0,3,6,9,12,15])
    ax.grid(axis="x",color=LINE,lw=.65)
    variants=[("提供 SHA-256",BLUE,"o"),("提供文件副本",ORANGE,"D")]
    legend(fig,variants)
    for j,tag in enumerate(PAIRS):
        for k,key in enumerate(("trace_sha","trace_file")):
            _,c,m=variants[k]
            vals=r.disk_ms["Windows",tag,key]
            y=2-j+(.149 if k==0 else -.149)
            interval(ax,st.median(vals),y,vals,c,m)
            ax.annotate(f"{st.median(vals):.2f}",(max(vals),y),xytext=(7,0),textcoords="offset points",
                        va="center",fontsize=8,color=c)
    return fig


def render(folder,out,qa=None):
    r=Results(folder)
    out.mkdir(parents=True,exist_ok=True)
    r.summary(out)
    if qa:
        sys.path.insert(0,str(qa))
        from audit_panel_alignment import require_matplotlib_panel_alignment
    with PdfPages(out/"TraceFS-performance.pdf",metadata={"Title":"TraceFS 性能实测"}) as bundle:
        for name,fn in [("01-index",index_plot),("02-files",workload),("03-wsl",paired),
                        ("04-dedup",duplicate),("05-trace",trace_plot)]:
            fig=fn(r)
            fig.canvas.draw()
            if qa:
                d=out/"audit"
                d.mkdir(exist_ok=True)
                require_matplotlib_panel_alignment(fig,json_out=str(d/(name+".alignment.json")),
                                                   tolerance_pt=1.5,gutter_tolerance_pt=1.5,strict=True)
            fig.savefig(out/(name+".pdf"),dpi=300)
            fig.savefig(out/(name+".svg"),dpi=300)
            fig.savefig(out/(name+".png"),dpi=300)
            bundle.savefig(fig)
            plt.close(fig)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("data",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--qa",type=Path)
    args=p.parse_args()
    render(args.data,args.out,args.qa)
