"""Build a self-contained Chinese HTML performance report from the raw logs."""
import argparse
import base64
from html import escape
import json
from pathlib import Path
from statistics import median

from .analysis import PAIRS, SCALES, TAGS, TITLE, Results, check, describe, read_csv

CSS = """
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:#f1f4f8;color:#152d45;font:16px/1.8 'Microsoft YaHei UI','PingFang SC',sans-serif;font-variant-numeric:tabular-nums}
main,header>div,nav>div{max-width:1060px;margin:auto;padding:0 28px}
header{background:#102b47;color:#fff;padding:46px 0 41px}small,.eyebrow{font-size:13px;color:#60dfcd;font-weight:700;letter-spacing:.12em}
h1{font-size:clamp(27px,4vw,39px);margin:7px 0 12px;line-height:1.4}h2{margin:7px 0 11px;font-size:25px;line-height:1.42}
h3{margin:24px 0 4px;font-size:17px}p{margin:9px 0 16px}header p{color:#d0e4f1;max-width:860px}
.metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin-top:31px}
.metrics div{border-top:1px solid #50718e;padding-top:16px;color:#bad2e4;font-size:14px}
.metrics b{display:block;font-size:28px;color:white;line-height:1.35;margin-bottom:4px}
nav{position:sticky;top:0;background:white;z-index:1;border-bottom:1px solid #d9e1eb}nav div{display:flex;gap:28px;overflow:auto}
a{padding:12px 0;color:#224b7a;text-decoration:none;font-size:14px;white-space:nowrap}a:hover{color:#006962;text-decoration:underline}
section{background:white;border:1px solid #dde6ee;border-radius:13px;padding:30px 38px;margin:24px 0;scroll-margin-top:64px}
.eyebrow{color:#1666a4}figure{margin:20px auto 8px;max-width:870px}img{width:100%;height:auto;display:block}
.wrap{overflow:auto;margin:14px 0}table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
th,td{text-align:right;padding:9px 11px;border-bottom:1px solid #e1eaf2}th:first-child,td:first-child{text-align:left}
th{background:#edf4fa;color:#3d556d}tr:hover td{background:#f3f9fe}
.note,footer{font-size:14px;color:#50677d}summary{cursor:pointer;color:#194f96;font-size:15px;font-weight:bold}details{margin:16px 0 5px}
aside{background:#eaf7f4;color:#15554e;border-left:4px solid #158377;padding:12px 18px;margin:20px 0 0}
footer{padding:4px 0 48px}code{font:14px Consolas,monospace;background:#e9eff7;padding:2px 5px;border-radius:3px}li{margin-bottom:9px}
@media(max-width:700px){main,header>div,nav>div{padding:0 13px}header{padding:27px 0}.metrics{grid-template-columns:1fr;gap:8px}
.metrics b{font-size:21px}.metrics div{padding:9px 0}section{padding:19px 15px}h2{font-size:21px}nav div{gap:18px}}
@media print{body{background:#fff;font-size:10pt}nav{display:none}header{background:white;color:#102b47;padding:0}
header p,.metrics b,.metrics div,small{color:#153354}section{border:none;margin:0;padding:1em 0;break-inside:auto}
table,figure,.metrics,tr,aside{break-inside:avoid}figure{max-width:160mm}h2,h3{break-after:avoid}summary{display:none}table{font-size:8pt}}
"""


def table(columns, rows):
    def row(values,tag):
        return "<tr>"+"".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values)+"</tr>"
    return '<div class="wrap"><table><thead>'+row(columns,"th")+'</thead><tbody>'+''.join(
        row(x,"td") for x in rows)+'</tbody></table></div>'


def build(folder,figs,target):
    r=Results(folder)
    m=10**6
    f=r.d("many","first")/1000
    small=r.d("small","first")
    update=r.d("small","update")
    cost=read_csv(folder/"run.csv")
    cap=json.loads((folder/"boundary.json").read_text())
    check(cap==dict(archived_objects=2,index_only_bytes=67108865,whole_blocked=True,
                    verified_single=1), "boundary")
    check(len(cost)==32 and len({x["sha256"] for x in cost})==1,"plot digest")
    def picture(key,alt):
        path=next(figs.glob(f"{key:02d}-*.png"))
        encoded=base64.b64encode(path.read_bytes()).decode()
        return f'<figure><img alt="{alt}" width="2161" height="1370" src="data:image/png;base64,{encoded}"></figure>'
    doc=[f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>TraceFS 跨环境性能实测</title>
<style>{CSS}</style></head><body><header id="top"><div>
<small>TRACEFS　 /　 本机实测　·　2026.12.15</small>
<h1>从一张旧图找回实验，需要多久？</h1>
<p>摘要可以很快定位到旧版本。用户实际等待的时间还取决于读取文件、启动进程和校验归档。对这台电脑而言，最耗时的工作是把大量小文件逐个保存和恢复。</p>
<div class="metrics"><div><b>{r.i(m,"trace"):.3f} ms</b>百万条合成记录，按摘要反查中位数</div>
<div><b>{f:.2f} s</b>4,096 个 4 KiB 文件首次归档中位数</div>
<div><b>{r.full_files:,} / {r.full_files:,}</b>27 次整份恢复后独立校验通过的文件</div></div></div></header>
<nav><div>"""]
    sections=["检索","归档","跨环境","去重","核验","运行记录","归因","方法与边界"]
    doc.extend(f'<a href="#s{i}">{i:02d} {t}</a>' for i,t in enumerate(sections,1))
    doc.append("</div></nav><main>")
    def start(i,title):
        doc.append(f'<section id="s{i}"><div class="eyebrow">{i:02d}　{sections[i-1]}</div><h2>{title}</h2>')
    def note(text):
        doc.append('<p class="note">'+text+'</p>')
    def end():
        doc.append("</section>")
    start(1,"有摘要时，直接反查最省时间")
    doc.append(f"""<p>在 100 万条记录上，仅从 SQLite 按 SHA-256 取回路径的中位数为 {r.i(m,'sha_lookup'):.3f} ms。
加入版本定位和运行证据，反查中位数为 {r.i(m,'trace'):.3f} ms，P95 为 {describe(r.index_ms[m,'trace'])['p95']:.3f} ms。
每次另起 Python 进程执行同一查询，中位数升至 {r.i(m,'cli'):.2f} ms。</p>""")
    doc.append(picture(1,"四种查询随索引条数的变化"))
    rows=[]
    phases=[("sha_lookup","摘要查表"),("name","精确文件名"),("trace","摘要反查与证据"),
            ("run","运行编号查输出"),("ext","扩展名计数"),("substring","文件名子串"),
            ("page","扩展名筛选并取前 50 条"),("path","路径子串"),("cli","新进程反查")]
    for key,label in phases:
        a=r.index_ms[m,key]
        rows.append([label,len(a),*[f"{r.i(n,key):.3f}" for n in SCALES],
                     f"{describe(a)['p95']:.3f}" if len(a)>=20 else "—"])
    doc.append(table(["查询（ms）","每档次数","1 千条","1 万条","10 万条","100 万条","百万条 P95"],rows))
    note("每种查询先预热一次，表中为中位数。P95 取升序最近秩，少于 20 次不列。生成 100 万条合成记录，未创建 100 万个磁盘文件。索引只记摘要，源目录不可用，不包含文件读取和对象复核。名称和路径子串均使用能唯一定位文件的完整检索词。")
    doc.append('<details><summary>展开元数据建库耗时与空间</summary>')
    doc.append(table(["合成记录数","建库秒数","数据库 MiB"],[[f"{n:,}",f"{r.i(n,'build')/1000:.3f}",
                        f"{r.dbsize[n]/2**20:.2f}"] for n in SCALES]))
    note("各规模独立建立一次，计时包含 Python 生成路径与摘要、SQLite 写入和提交。容量按追加 103 条运行记录后的数据库文件长度计算。")
    doc.append('</details><aside>使用建议　优先用文件或摘要反查。若只记得文件名，先缩小到特定快照或扩展名。路径子串需要逐行拼接和匹配，在此处增长最快。</aside>')
    end()
    start(2,"修改少量文件后，重扫仍要读取整个目录")
    doc.append(f"""<p>1,024 个不同的 4 KiB 文件首次归档需 {small/1000:.2f} s。修改 51 个文件的最后一个字节后重扫需 {update/1000:.2f} s，
比首次少 {(1-update/small)*100:.1f}%。原始文件均会重新计算摘要。已存在的内容复用归档对象，不按修改时间跳过读取。</p>""")
    doc.append(picture(2,"不同数量小文件的归档、重扫与恢复时间"))
    doc.append(table(["Windows 文件集","只记摘要","首次","无变化","修改后","预检","整份恢复"],
                     [[TITLE[t],*[f"{r.d(t,k)/1000:.3f}" for k in ("index_only","first","rescan","update","preview","restore")]] for t in TAGS]))
    note("单位为秒，每项取 3 次中位数。预检不写入文件。整份恢复另行执行，包含预检、临时写入、逐文件 SHA-256 核对以及发布到新目录。")
    doc.append('<details><summary>展开吞吐率、原始扫描基线和内容变化量</summary>')
    rows=[]
    for tag in TAGS:
        n,b,_,delta=r.manifest[tag]
        rows.append([TITLE[tag],f"{r.d(tag,'hash_scan'):.1f}",f"{n*1000/r.d(tag,'first'):.1f}",
                     f"{n*b/2**20*1000/r.d(tag,'first'):.1f}",f"{n*b/2**20*1000/r.d(tag,'restore'):.1f}",
                     delta,f"{delta*b/2**20:.3f}"])
    doc.append(table(["文件集","遍历与哈希 ms","首次 文件/s","首次 MiB/s","恢复 MiB/s","改动数","新增 MiB"],rows))
    note("吞吐率用逻辑数据量除以中位耗时，包含应用层操作。原始扫描用 pathlib 枚举文件并计算摘要，未写入 SQLite 或归档。没有测量磁盘物理带宽。")
    doc.append('</details>')
    end()
    start(3,"WSL 采集的开销随工作负载变化")
    doc.append("""<p>小文件组中，WSL 端一次枚举并传送数据，首次归档耗时较短。两个 128 MiB 组则以 Windows 本地采集较快。这里只能说明这台机器上三组负载的表现，尚未单独分离文件系统缓存、进程启动和传输的影响。</p>""")
    doc.append(picture(3,"每组配对试验中 WSL 与 Windows 的采集时间差"))
    doc.append(table(["WSL 文件集","首次","无变化","修改后","只记摘要","在线核对","配对首次差"],
                     [[TITLE[t],*[f"{r.d(t,k,'WSL'):.1f}" for k in ("first","rescan","update","index_only","live")],
                       f"{median(r.paired(t,'first')):+.1f}"] for t in PAIRS]))
    note("单位为毫秒。每种文件集先运行 Windows，再以相同初始内容运行 Ubuntu，各 3 次。配对首次差取相同序号差值的中位数。在线核对每组 15 次，含检测发行版、启动采集进程、重新哈希当前文件和检查归档。发行版已运行，不计冷启动。两端归档及恢复目标均在 Windows。")
    end()
    start(4,"去重节省的空间，取决于相同字节出现多少次")
    doc.append(picture(4,"1,024 个文件在两种重复率下的四项耗时"))
    doc.append(f"""<p>在 75% 重复组中，首次对象字节减少 75%，耗时从 {small/1000:.2f} s 降至 {r.d('copies','first')/1000:.2f} s。无变化重扫两组都新增 0 字节。
第二次重扫各修改 51 个文件，对象都新增 204 KiB，仍需核对全部文件。重复组在这一步没有显示出同样的时间优势。</p>""")
    note("只统计有内容的归档对象。文件系统分配单元、SQLite、临时文件均不算入对象字节。共用同一内容的文件仍各自保留位置。")
    end()
    start(5,"已知摘要可以省去读取查询副本")
    doc.append(picture(5,"提供摘要或提供文件的反查耗时"))
    doc.append(table(["Windows 文件集","摘要反查","文件反查","单文件恢复","整份恢复"],[
        [TITLE[t],*[f"{r.d(t,k):,.2f}" for k in ("trace_sha","trace_file","single","restore")]] for t in TAGS]))
    note("单位为毫秒。查询首个被改写文件的旧内容，使用打开的数据库连接，文件副本来自恢复结果。非重复组有两条历史记录，重复组还有其他同内容路径。单文件恢复和整份恢复各 3 次。")
    doc.append(f"""<aside>27 次整份恢复的 {r.full_files:,} 个输出文件共 {r.full_bytes/2**20:,.2f} MiB，另有 {r.single} 次单文件恢复。均以独立目录枚举和哈希逐项复核，路径与字节全部一致。计时不含这轮额外复核。</aside>""")
    end()
    start(6,"记录一次绘图实验，需要多长时间？")
    rows=[]
    for src in ("Windows","WSL"):
        groups={k:{int(x["trial"]):float(x["ms"]) for x in cost if x["source"]==src and x["mode"]==k}
                for k in ("script","record")}
        x,y=groups["script"],groups["record"]
        check(set(x)==set(y)==set(range(1,9)),"incomplete runs")
        dif=[y[i]-x[i] for i in x]
        rows.append([src,f"{median(x.values()):.1f}",f"{median(y.values()):.1f}",f"{median(dif):+.1f}",
                     f"{min(dif):.1f} – {max(dif):.1f}"])
    doc.append(table(["执行环境","仅运行脚本","自动记录","配对增量","增量范围"],rows))
    note("毫秒。每端各预热 1 对，再测 8 对，交替先后顺序。命令行总耗时包含进程启动。每个记录组均使用新库，包含脚本执行、前后核对、4 文件归档及登记。每次比对脚本、配置、输入和 PNG 摘要。配对增量按每轮相减后取中位数。")
    doc.append("<p>这项实验只覆盖轻量绘图任务。大型训练的时间占比需要另测。自动记录依赖显式声明的角色，能核对观察到的版本，不能证明程序真正读取过每个声明文件。</p>")
    end()
    start(7,"证据不足时，保留多个候选或返回未知")
    methods=["name","newest","trace"]
    rows=[]
    for g,lab in [("unique","原名唯一，另有失败记录"),("renamed","复制改名"),("overwritten","原位置被覆盖"),
                  ("duplicate","两次输出相同字节"),("edited","同名文件被编辑"),("unrecorded","无运行记录"),(None,"全部样例")]:
        group=[x for x in r.accuracy if not g or x["group"]==g]
        rows.append([lab,*[f"{sum(x[k]==x['expected'] for x in group)} / {len(group)}" for k in methods]])
    rows.append(["误报唯一来源次数",*[sum(len(x[k])==1 and x[k]!=x["expected"] for x in r.accuracy) for k in methods]])
    doc.append(table(["正确候选集合","同名全部","同名取最新快照","按内容关联成功输出"],rows))
    note("6 类各 4 个构造用例，使用事先定义的成功运行清单。比较候选集合是否与预期完全相同。真实多解、未知或单一来源不符时，若仍给出一个错误候选，计入误报唯一来源。样例结果不能推断真实人群的准确率。")
    doc.append("<aside>边界复查通过。64 MiB 的文件能完整归档，64 MiB 加 1 字节只记摘要。缺少原始字节时整份恢复不写入目标，但 notes.txt 可以单独恢复。</aside>")
    end()
    start(8,"测量范围与复验方法")
    doc.append(f"""<p>{r.disk['cpu']}，{r.disk['logical']} 个逻辑处理器，系统可用物理内存总量 {r.disk['ram_bytes']/2**30:.1f} GiB。Windows 11，Python {r.disk['python']}，SQLite {r.disk['sqlite']}。WSL 2 {r.disk['distro']}，Python {r.disk['linux_python']}。</p>
<ul><li>使用 Python 单调高分辨率计时器。文件阶段计入打开数据库、生成摘要、写入对象和事务提交。每组独立建库 3 次，依次执行首次归档、无变化重扫、修改后重扫、恢复原始快照，并用另一新库测只记摘要。</li>
<li>数据用 SHAKE-256 确定性生成。每组修改约 5% 文件，至少 1 个，改动保持文件大小不变。运行期间未清空操作系统缓存，未关闭后台程序，数据均为单机观测。小样本用中位数与极差描述，不推断显著性。</li>
<li>两次基准主进程的 Windows 峰值工作集分别为 {r.disk['peak_bytes']/2**20:.1f} MiB（文件）和 {r.index['peak_bytes']/2**20:.1f} MiB（索引）。未合并 WSL、子进程及操作系统缓存。独立命令行用 Python 的 -B -S 模式，包含进程启动和 JSON 输出。</li>
<li>共核对 {len(r.disk_rows):,} 条文件计时、{len(r.index_rows):,} 条索引计时及 {len(cost)} 条绘图计时，未剔除慢样本。性能包附原始表、校验结果及重跑脚本。未测试全盘服务、多机并发、Rust 或 Everything 的实际速度。</li></ul>""")
    end()
    doc.append('<footer>TraceFS　·　跨环境文件逆向检索与版本溯源　　<a href="#top">回到顶部 ↑</a></footer></main></body></html>')
    target.write_text("".join(doc),encoding="utf-8")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for name in ["data","figures","target"]:
        p.add_argument(name,type=Path)
    args=p.parse_args()
    build(args.data,args.figures,args.target)
