"""TraceFS desktop. Read evidence first, then explicitly preview and restore."""
import argparse
import hashlib
import math
import struct
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from . import bundled, collect, store, ui_model as model
from .cli import STATUS

FROZEN = getattr(sys, "frozen", False)
HOME = bundled.profile() if FROZEN else Path(__file__).resolve().parents[1]
INK, MUTED, BLUE, TEAL = "#142D47", "#516982", "#225BD1", "#00786F"
BG, LINE, WHITE, DARK = "#F1F5FA", "#D7E1EE", "#FFFFFF", "#102943"
FONT = "Microsoft YaHei UI"


def window():
    try:
        from tkinterdnd2 import TkinterDnD
        return TkinterDnD.Tk()
    except (ImportError, RuntimeError, tk.TclError):
        return tk.Tk()


def label(parent, text, size=13, color=INK, bold=False, **options):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=color, anchor="w", bd=0,
                    font=(FONT, -size, "bold" if bold else "normal"), **options)


def button(parent, text, command, primary=False, **kwargs):
    return tk.Button(parent, text=text, command=command, cursor="hand2", bd=0,
                     highlightthickness=0, padx=14, pady=7, relief="flat",
                     font=(FONT, -13, "bold"), fg=WHITE if primary else BLUE,
                     bg=BLUE if primary else "#EAF1FF",
                     activeforeground=WHITE, activebackground="#244DA1",
                     disabledforeground="#92A8CA", **kwargs)


def field(parent, var):
    return tk.Entry(parent, textvariable=var, bg=WHITE, font=(FONT, -14), fg=INK, relief="flat",
                    insertbackground=BLUE, highlightthickness=1, highlightbackground=LINE,
                    highlightcolor=BLUE, width=12)


def bar(parent, bg=None, padx=0, pady=0, **pack):
    row = tk.Frame(parent, bg=bg or parent["bg"], padx=padx, pady=pady)
    row.pack(fill="x", **pack)
    return row


def fmt_time(stamp):
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d  %H:%M:%S")


def shorten(value, length=58):
    return value if len(value) <= length else "…" + value[-length:]


class App:
    def __init__(self, root, repo=None):
        self.root = root
        if FROZEN:
            root.iconbitmap(default=str(Path(__file__).resolve().parents[1]/"TraceFS.ico"))
        root.title("TraceFS   ·   文件版本与来源")
        root.configure(bg=BG)
        root.geometry(f"{min(root.winfo_screenwidth()-30,1190)}x{min(root.winfo_screenheight()-80,862)}")
        root.minsize(990, 695)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.chosen = self.hit = self.plan = self.results = self.repo = None
        self.query, self.destination, self.status = (tk.StringVar(root) for _ in range(3))
        self.whole = tk.BooleanVar(root)
        self.nav = []
        self.build()
        self.whole.trace_add("write", self.invalidate)
        self.destination.trace_add("write", self.invalidate)
        root.bind("<Control-f>", lambda e: self.entry.focus_set())
        root.bind("<Control-o>", lambda e: self.browse_file())
        root.protocol("WM_DELETE_WINDOW", self.close)
        if repo:
            self.open_repo(repo)
        else:
            self.empty("打开已有归档库，或用自带样例开始")
            self.status.set("选择包含 catalog.sqlite3 的目录，也可以为测试目录新建快照。")

    def close(self):
        if self.busy:
            self.status.set("正在核对数据，完成后请再次关闭窗口。")
            return
        self.pool.shutdown(wait=False)
        self.root.destroy()

    def build(self):
        top = bar(self.root, DARK, 24, 14)
        logo = tk.Canvas(top, width=40, height=36, bg=DARK, highlightthickness=0)
        logo.pack(side="left")
        for y, color in [(15,"#5498F8"), (9,"#85C5FA"), (3,"#58D9C4")]:
            logo.create_polygon(1,y+8,17,y,33,y+8,17,y+16,fill=color,outline=DARK,width=2)
        label(top, "TraceFS", 23, WHITE, True).pack(side="left")
        label(top, "   /   版本溯源", 14, "#BCCDE2").pack(side="left")
        for text, func in [("新建快照", self.new_snapshot), ("打开归档库", self.browse_repo),
                           ("演示样例", self.demo)]:
            b = button(top, text, func, text=="新建快照")
            if text != "新建快照":
                b.configure(bg="#223F5D", fg=WHITE)
            b.pack(side="right", padx=(8,0))
        self.location = label(top, "尚未打开归档库", 12, "#AEC8E5")
        self.location.pack(side="right", padx=12)

        bottom = bar(self.root, WHITE, 24, 10, side="bottom")
        label(bottom, "●  本地运行", 12, TEAL, True).pack(side="right")
        label(bottom, "", 12, MUTED, textvariable=self.status).pack(fill="x", padx=(0,8))

        head = bar(self.root, BG, 24, 15)
        label(head,"反查文件",22,INK,True).pack(side="left")
        dnd = hasattr(self.root, "drop_target_register")
        tip = "拖入文件，或" if dnd else ""
        label(head, tip+"输入名称、搜索表达式或 SHA-256",13,MUTED).pack(side="left",padx=14)
        for expr in ("run:L07", "ext:png", "loss"):
            b = button(head,expr,lambda value=expr: self.shortcut(value))
            b.configure(bg=BG, pady=2, padx=9)
            b.pack(side="right")
        label(head, "快捷查询",12,MUTED).pack(side="right")

        query = bar(self.root, BG, 24)
        button(query, "选择文件", self.browse_file).pack(side="right", padx=(10,0),ipady=3)
        button(query, "    查询    ", self.search, True).pack(side="right", padx=(10,0),ipady=3)
        self.entry = field(query, self.query)
        self.entry.pack(fill="x", ipady=10)
        self.entry.bind("<Return>", lambda e:self.search())
        if dnd:
            self.root.drop_target_register("DND_Files")
            self.root.dnd_bind("<<Drop>>", lambda e:self.select_file(self.root.tk.splitlist(e.data)[0]))

        area = tk.Frame(self.root, bg=BG)
        area.pack(fill="both", expand=True, padx=24, pady=18)
        area.columnconfigure(0, weight=11, uniform="sides")
        area.columnconfigure(1, weight=10, uniform="sides")
        area.rowconfigure(0, weight=1)
        left, right = [tk.Frame(area, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
                       for _ in range(2)]
        left.grid(row=0, column=0, sticky="nsew", padx=(0,8))
        right.grid(row=0, column=1, sticky="nsew", padx=(8,0))
        title = bar(left, WHITE, 16, 13)
        self.title = label(title,"文件版本",16,INK,True)
        self.title.pack(side="left")
        self.page_info = label(title,"",12,MUTED)
        self.page_info.pack(side="right")

        pager = bar(left, WHITE, 13, 10, side="bottom")
        for text, delta in [("下一页",1), ("上一页",-1)]:
            b = button(pager,text,lambda d=delta: self.move(d))
            b.pack(side="right",padx=(5,0))
            self.nav.append(b)
        label(pager,"选择一行查看证据",12,MUTED).pack(side="left")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Treeview", rowheight=38, background=WHITE, fieldbackground=WHITE,
                        font=(FONT, -13), borderwidth=0, foreground=INK)
        style.configure("Treeview.Heading", font=(FONT,-12,"bold"), background="#EDF3FA",
                        foreground=MUTED, borderwidth=0, relief="flat", padding=(10,8))
        style.map("Treeview", background=[("selected","#DBE9FF")],foreground=[("selected","#12489A")])
        self.media = tk.Frame(left, bg="#F7FAFE", padx=10, pady=6)
        self.caption = label(self.media,"",12,MUTED,True)
        self.caption.pack(fill="x",padx=4)
        self.thumb = tk.Label(self.media,bg=self.media["bg"],bd=0)
        self.thumb.pack(pady=(4,2))
        self.image = None
        self.grid = ttk.Treeview(left, columns=("path","label","env","digest"), show="headings",
                                 selectmode="browse",height=5)
        for name, title, width in [("path","文件 / 相对路径",148),("label","快照",65),("env","环境",128),
                                   ("digest","摘要前缀",94)]:
            self.grid.heading(name,text=title,anchor="w")
            self.grid.column(name,width=width,anchor="w",minwidth=55,stretch=name!="label")
        self.grid.tag_configure("stripe",background="#F8FAFD")
        scroll = ttk.Scrollbar(left,command=self.grid.yview)
        self.grid.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.grid.pack(fill="both",expand=True)
        self.grid.bind("<<TreeviewSelect>>",self.selected)

        evidence = bar(right,WHITE,16,10)
        label(evidence,"版本与来源",16,INK,True).pack(side="left")
        self.live = button(evidence,"在线核对",lambda:self.show_item(True))
        self.live.pack(side="right")
        self.back = button(evidence,"返回证据",self.show_item)
        self.copy = button(evidence,"复制摘要",self.copy_sha)
        self.copy.pack(side="right",padx=6)
        divider = bar(right,LINE)
        divider.configure(height=1)
        rec = bar(right,"#F7FAFE",15,11,side="bottom")
        options = bar(rec)
        label(options,"恢复到新目录",14,INK,True).pack(side="left")
        for name, value in [("整份快照",True),("单个文件",False)]:
            tk.Radiobutton(options, text=name, variable=self.whole, value=value,
                           bg=rec["bg"], fg=INK, font=(FONT,-12), activebackground=rec["bg"]
                           ).pack(side="right")
        dest = bar(rec, pady=7)
        button(dest,"选父目录",self.browse_target).pack(side="right",padx=(6,0))
        field(dest,self.destination).pack(fill="x",ipady=6)
        actions = bar(rec)
        self.apply = button(actions, "确认恢复", self.confirm,True)
        self.apply.pack(side="right")
        self.preview_btn = button(actions,"预览并校验",self.preview)
        self.preview_btn.pack(side="right",padx=6)
        self.plan_info = label(actions,"请先预览",12,MUTED)
        self.plan_info.pack(side="left")
        body = tk.Frame(right,bg=WHITE,padx=15,pady=5)
        body.pack(fill="both",expand=True)
        self.text = tk.Text(body, bg=WHITE, wrap="char", bd=0, highlightthickness=0,
                            height=3,width=8, padx=2,pady=3, cursor="arrow",font=(FONT,-13),
                            spacing1=1,spacing3=2, fg=INK)
        sb = ttk.Scrollbar(body,command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set,tabs=(52,239))
        sb.pack(side="right",fill="y")
        self.text.pack(fill="both",expand=True)
        for tag, color, size, weight in [("title",INK,18,"bold"),("accent",TEAL,13,"bold"),
                                        ("note",MUTED,12,"normal"), ("run",BLUE,14,"bold"),
                                        ("warn","#9A5209",13,"bold"),("hash",MUTED,12,"normal")]:
            self.text.tag_configure(tag, foreground=color,
                                    font=("Consolas" if tag=="hash" else FONT,-size,weight),
                                    spacing1=6 if tag in ("run","title","warn") else 1)
        self.invalidate()

    def job(self, caption, work, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(caption)
        task = self.pool.submit(work)
        def poll():
            if not task.done():
                self.root.after(30,poll)
                return
            self.busy = False
            try:
                done(task.result())
            except Exception as exc:
                if self.results is None or self.hit is None:
                    self.render([("操作未完成","warn"),(str(exc),"note")])
                self.status.set(str(exc).replace("\n"," ")[:115])
                self.invalidate()
        self.root.after(10,poll)

    def render(self, lines):
        self.text.configure(state="normal")
        self.text.delete("1.0","end")
        for line, tag in lines:
            self.text.insert("end",line+"\n",tag)
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def empty(self, reason):
        self.back.pack_forget()
        self.chosen = self.hit = self.results = None
        self.media.pack_forget()
        self.image = None
        self.grid.delete(*self.grid.get_children())
        self.page_info.configure(text="")
        self.render([(reason,"title"),("文件名仅用于筛选。按内容反查可找到改名后的文件。","note")])
        self.copy.configure(state="disabled")
        self.live.configure(state="disabled")
        for b in self.nav:
            b.configure(state="disabled")
        self.invalidate()

    def open_repo(self, repo):
        if self.busy:
            return
        self.repo = collect.absolute(repo)
        self.location.configure(text=shorten(str(self.repo),36))
        self.query.set("")
        self.search()

    def browse_repo(self):
        if not self.busy:
            folder = filedialog.askdirectory(title="选择包含 catalog.sqlite3 的目录")
            if folder:
                path = Path(folder)
                if not (path/"catalog.sqlite3").is_file() and (path/".tracefs"/"catalog.sqlite3").is_file():
                    path = path/".tracefs"
                if (path/"catalog.sqlite3").is_file():
                    self.open_repo(path)
                else:
                    self.status.set("此目录中没有归档库。可点击“新建快照”创建。")

    def demo(self):
        if self.busy:
            return
        demo = HOME/"work"/"desktop-demo"
        def create():
            if FROZEN:
                return bundled.prepare(demo)
            if not (demo/".tracefs"/"catalog.sqlite3").is_file():
                subprocess.run([sys.executable,"-B","-S","-X","utf8","demo.py","--dir",str(demo)],
                               cwd=HOME, capture_output=True,check=True)
            return demo/".tracefs"
        self.job("正在本地生成演示样本…",create,lambda repo:self.open_demo(repo))

    def open_demo(self, repo):
        self.repo = collect.absolute(repo)
        self.location.configure(text=shorten(str(self.repo),36))
        self.shortcut("loss ext:png")

    def browse_file(self):
        if not self.busy:
            path = filedialog.askopenfilename(title="选择要按内容反查的文件")
            if path:
                self.select_file(path)

    def select_file(self, path):
        if not self.busy:
            self.query.set(path)
            self.search(file=True)

    def shortcut(self, expr):
        if not self.busy:
            self.query.set(expr)
            self.search()

    def search(self, page=0, file=False):
        if self.busy:
            return
        if not self.repo:
            self.status.set("请先打开归档库或加载演示样例。")
            return
        self.empty("正在查询…")
        text, repo = self.query.get(), self.repo
        self.last = (text,file)
        self.job("查询本地索引…", lambda:model.lookup(repo,text,page,file=file),self.listed)

    def move(self, delta):
        if self.results and not self.busy:
            self.query.set(self.last[0])
            self.search(self.results["page"]+delta,self.last[1])

    def listed(self, result):
        rows, total, page = result["rows"],result["total"],result["page"]
        self.title.configure(text="内容匹配" if result["hit"] else "文件版本")
        if not rows:
            self.empty("没有匹配版本")
            self.status.set("未命中。请核对归档库、查询条件或文件内容。")
            return
        self.results = result
        self.page_info.configure(text=f"{page*50+1} – {page*50+len(rows)}   /   {total:,} 条")
        for b,enabled in zip(self.nav,((page+1)*50<total,page>0)):
            b.configure(state="normal" if enabled else "disabled")
        for i,row in enumerate(rows):
            self.grid.insert("","end",iid=str(i), values=("  "+shorten(row["path"],28),
                              row["label"],row["environment"],row["sha256"][:10]),
                              tags=("stripe",) if i%2 else ())
        self.grid.selection_set("0")
        self.grid.focus("0")

    def selected(self, event=None):
        ids = self.grid.selection()
        if not ids or not self.results:
            return
        if self.busy:
            if self.chosen is not None and self.chosen is not self.results["rows"][int(ids[0])]:
                self.grid.selection_set(str(self.results["rows"].index(self.chosen)))
            return
        self.chosen = self.results["rows"][int(ids[0])]
        self.destination.set("")
        self.whole.set(False)
        self.show_item()

    def show_item(self, live=False):
        if self.busy or not self.chosen:
            return
        self.hit = None
        self.invalidate()
        self.copy.configure(state="normal")
        self.live.configure(state="disabled")
        self.render([("正在核对内容…","note")])
        sha = self.chosen["sha256"]
        if self.results["hit"] and not live:
            self.present(self.results["hit"])
        else:
            self.job("核对文件版本与运行清单…",lambda:model.details(self.repo,sha,live),self.present)

    def show_preview(self, match, verified):
        self.media.pack_forget()
        self.image = None
        if not (verified and match["path"].lower().endswith(".png") and match["size"] <= 4*1024**2):
            return
        try:
            obj = store.object_path(self.repo, match["sha256"])
            store.reject_links(obj)
            with obj.open("rb") as f:
                data = f.read(4*1024**2+1)
            if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data)<24:
                return
            w,h = struct.unpack(">II",data[16:24])
            if not (0<w<=4096 and 0<h<=4096) or hashlib.sha256(data).hexdigest()!=match["sha256"]:
                return
            img = tk.PhotoImage(master=self.root,data=data,format="png")
            scale = math.ceil(max(w/480,h/240))
            self.image = img.subsample(scale) if scale>1 else img
            self.thumb.configure(image=self.image)
            self.caption.configure(text=f"归档图像    /    {match['label']}     ·     {w} × {h} px")
            self.media.pack(side="bottom",fill="x",before=self.grid)
        except (tk.TclError,OSError,ValueError):
            return

    def present(self, hit):
        self.back.pack_forget()
        self.hit = hit
        item = self.chosen
        match = next(m for m in hit["matches"] if m["label"]==item["label"] and m["path"]==item["path"])
        whether = hit["archive"]=="verified"
        self.show_preview(match,whether)
        lines = [(f"{item['label']}   /   {item['path']}","title"),
                 (f"{STATUS[match['state']]}   ·   {match['size']:,} 字节   ·   采集于 {fmt_time(match['created'])}","note"),
                 (f"{match['environment']}    {match['root']}","note"),
                 (hit["sha256"],"hash"),
                 ("该文件归档已校验" if whether else STATUS[hit["archive"]],"accent" if whether else "warn")]
        runs = hit["runs"]
        title = ("未找到关联的成功运行" if not runs else "找到一条运行记录，复制来源未证实"
                 if len(runs)==1 else f"{len(runs)} 条运行记录内容相同，无法唯一归因")
        lines.append((title,"warn" if len(runs)!=1 else "accent"))
        for r in runs:
            evidence = "自动记录" if r["evidence"]=="observed" else "人工补录"
            lines.append((f"{r['run']}   ·   {r['environment']}   /   {r['label']}   ·   {evidence}","run"))
            for f in r["files"]:
                role = {"script":"脚本","config":"配置","input":"输入","output":"输出"}[f["role"]]
                kind=r.get("changes",{}).get(f["path"])
                note={"created":"新建","changed":"内容变化","replaced":"同内容替换"}.get(kind,"")
                lines.append((f"{role}\t{shorten(f['path'],20)}\t{f['sha256'][:16]}…  {note}",""))
        self.render(lines)
        online = any(m["environment"].startswith("wsl:") and m["state"]!="history" for m in hit["matches"])
        self.live.configure(state="normal" if online else "disabled")
        self.invalidate()
        self.status.set(f"相同内容共 {len(hit['matches'])} 条版本记录   ·   恢复以左侧选中的 {item['label']} 为准")

    def copy_sha(self):
        if self.chosen:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.chosen["sha256"])
            self.status.set("已复制完整 SHA-256。")

    def invalidate(self, *_):
        if self.plan and self.hit and self.chosen:
            self.render([("恢复条件已变更","title"),("请再次预览以核对目标与文件清单。","note")])
        self.plan = None
        self.plan_info.configure(text="请先预览",fg=MUTED)
        self.apply.configure(state="disabled")
        self.preview_btn.configure(state="normal" if self.chosen and self.hit else "disabled")

    def browse_target(self):
        if not self.busy and self.chosen:
            folder = filedialog.askdirectory(title="选择父目录，恢复文件将写入新建的子目录")
            if folder:
                self.destination.set(str(Path(folder)/("TraceFS-"+datetime.now().strftime("%Y%m%d-%H%M%S"))))

    def key(self):
        return self.repo,self.chosen,self.destination.get().strip(),self.whole.get()

    def preview(self):
        if self.busy or not self.chosen:
            return
        if not self.destination.get().strip():
            self.browse_target()
        if not self.destination.get().strip():
            return
        self.invalidate()
        key = self.key()
        def done(res):
            if self.key()!=key:
                self.status.set("选择已变化，请重新预览。")
                return
            self.back.pack(side="right",padx=2)
            issues = res["issues"]
            lines=[("恢复预览   /   "+res["label"],"title"),(res["target"],"note")]
            if issues:
                lines += [(f"{i['path']}   {STATUS[i['problem']]}","warn") for i in issues[:100]]
                self.status.set(f"{len(issues)} 项无法恢复，未写入目标目录。可单独选择已归档文件。")
                self.plan_info.configure(text=f"{len(issues)} 项异常",fg="#9A5209")
            else:
                self.plan = key
                self.manifest_key = res["manifest_key"]
                self.apply.configure(state="normal")
                self.plan_info.configure(text=f"{len(res['paths']):,} 项通过",fg=TEAL)
                lines += [("预检通过，尚未写入","accent")] + [(x,"") for x in res["paths"][:100]]
                self.status.set("检查目标和文件清单后点击“确认恢复”。")
            if len(issues or res["paths"])>100:
                lines.append(("仅列前 100 项","note"))
            self.render(lines)
        self.job("预检路径与归档对象…",lambda:model.recover(*key,preview=True),done)

    def confirm(self):
        if self.busy or not self.plan or self.plan!=self.key():
            return
        key = self.plan
        expected = self.manifest_key
        self.plan = None
        self.invalidate()
        def done(res):
            if res["issues"]:
                self.status.set("归档状态变化，未恢复，请重新预检。")
                return
            self.render([("已恢复并逐项核验","title"),(res["target"],"note"),
                         (f"{res['verified']:,} 个文件通过 SHA-256 校验","accent")])
            self.status.set("恢复完成。原目录保持不变。")
        self.job("正在恢复并校验…",lambda:model.recover(*key,preview=False,expected=expected),done)

    def new_snapshot(self):
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("新建快照")
        dialog.configure(bg=WHITE,padx=22,pady=18)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("580x455")
        dialog.resizable(False,False)
        values = []
        for i,(title, value) in enumerate([
            ("源目录  ·  本地目录或 Linux 绝对路径",""),
            ("归档库  ·  与源目录分开", str(bundled.default_library(HOME, self.repo))),
            ("快照名",datetime.now().strftime("S%Y%m%d-%H%M%S")),
            ("WSL 发行版  ·  本地采集请留空","")]):
            label(dialog,title,13,INK,True).pack(fill="x",pady=(7,3))
            row = bar(dialog)
            var = tk.StringVar(dialog,value)
            values.append(var)
            def choose(v=var):
                d = filedialog.askdirectory(parent=dialog)
                if d:
                    v.set(d)
            if i<2:
                button(row,"浏览",choose).pack(side="right",padx=(8,0))
            field(row,var).pack(fill="x",ipady=6)
        only = tk.BooleanVar(dialog)
        tk.Checkbutton(dialog,text="只建摘要索引，不归档文件内容",variable=only,bg=WHITE,
                       font=(FONT,-13),fg=INK).pack(anchor="w",pady=7)
        msg=label(dialog,"默认保存不超过 64 MiB 的文件。快照会扫描整个选定目录。",12,MUTED)
        msg.pack(fill="x",pady=6)
        def submit():
            src, repo, name, distro = (v.get().strip() for v in values)
            if not all((src,repo,name)):
                msg.configure(text="请填写源目录、归档库和快照名。",fg="#A04012")
                return
            index = only.get()
            dialog.destroy()
            self.job("正在采集并校验…",lambda:model.snapshot(repo,src,name,distro,index),
                     lambda result:self.open_repo(repo))
        button(dialog,"创建快照",submit,True).pack(side="right")
        button(dialog,"取消",dialog.destroy).pack(side="right",padx=10)


def main():
    parser=argparse.ArgumentParser(description="TraceFS 桌面查询与恢复")
    parser.add_argument("--repo")
    args=parser.parse_args()
    root=window()
    app=App(root)
    if args.repo:
        app.open_repo(args.repo)
    elif (HOME/".tracefs"/"catalog.sqlite3").is_file():
        app.open_repo(HOME/".tracefs")
    else:
        for demo in ("ubuntu-stage2","desktop-demo","classroom"):
            repo=HOME/"work"/demo/".tracefs"
            if (repo/"catalog.sqlite3").is_file():
                app.open_demo(repo)
                break
    root.mainloop()


if __name__=="__main__":
    main()
