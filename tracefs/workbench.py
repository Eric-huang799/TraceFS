"""Repository session for the WebView2 desktop. No network listener."""
import base64
import csv
import io
from itertools import islice
from collections import Counter
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import struct
import threading
import time

from . import bundled, catalog, collect, mcp_setup, search, store, ui_model
from .ops import OperationCancelled
from .version import VERSION
from .picture_formats import EXTENSIONS, webp_size

KINDS = {
    "images": "png jpg jpeg webp gif bmp heic tif tiff avif svg",
    "code": "py pyw js jsx ts tsx m c cpp cs rs java go sh r ipynb html css h hpp",
    "data": "csv tsv txt json jsonl xml toml yml yaml ini db sqlite3 xls xlsx npz npy dat mat",
    "docs": "md tex doc docx pdf ppt pptx rtf",
}
TEXT = set("py pyw js jsx ts tsx m c cpp cs rs java go sh r html css h hpp csv tsv txt json jsonl xml toml yml yaml ini md tex log".split())
ORDER = {"name":"v.name_key", "time":"s.id", "size":"c.size", "snap":"s.label"}


def dimensions(body):
    if body.startswith(b"RIFF"):
        size=webp_size(body)
        return ("webp",*size) if size else (None,0,0)
    if body.startswith(b"\x89PNG\r\n\x1a\n") and len(body)>=24:
        return "png", *struct.unpack(">II",body[16:24])
    if body.startswith((b"GIF87a",b"GIF89a")) and len(body)>=10:
        return "gif", *struct.unpack("<HH",body[6:10])
    if body.startswith(b"\xff\xd8"):
        pos=2
        while pos+9<=len(body) and body[pos]==255:
            mark=body[pos+1]
            if mark in (192,193,194):
                h,w=struct.unpack(">HH",body[pos+5:pos+9])
                return "jpeg",w,h
            if mark in (217,218):
                break
            pos+=2+int.from_bytes(body[pos+2:pos+4],"big")
    return None,0,0


def preview(repo, item):
    if item["size"] > 4 * store.BLOCK:
        return
    obj = store.object_path(repo, item["sha256"])
    store.reject_links(obj)
    with obj.open("rb") as stream:
        body=stream.read(4*store.BLOCK+1)
    if len(body)!=item["size"] or hashlib.sha256(body).hexdigest()!=item["sha256"]:
        return
    ext = item["path"].rpartition(".")[2].lower()
    mime,w,h=dimensions(body)
    if mime and 0<w<=4096 and 0<h<=4096:
        return dict(image=f"data:image/{mime};base64,"+base64.b64encode(body).decode(),w=w,h=h)
    if ext in TEXT and b"\0" not in body:
        result=dict(text=body[:24000].decode("utf-8-sig","replace"), cut=len(body)>24000)
        if ext in ("csv","tsv"):
            rows=csv.reader(io.StringIO(result["text"]),delimiter="," if ext=="csv" else "\t")
            result["table"]=[row[:12] for row in islice(rows,100)]
        return result


class Session:
    def __init__(self, home, initial=None, assets=None):
        self.home=Path(home)
        self.initial, self.assets=initial, assets
        self.demo_dir=self.home/"work"/"desktop-demo"
        self.config=self.home/"desktop-library.txt"
        self.repo=self.ticket=None
        self.provider=None
        self.disks=None
        self.visual_session=None
        self.visual_test=False
        self.task=None
        self.task_cancel=None
        self.task_lock=threading.RLock()

    def visual(self,action,**args):
        if action=="testRoot":
            return str(self.assets) if self.visual_test else ""
        if self.visual_session is None:
            from .visual import VisualSession
            self.visual_session=VisualSession(self.home)
        return self.visual_session.dispatch(action,**args)

    def release(self):
        if self.provider:
            self.provider.close()
            self.provider=None

    def start(self):
        if self.initial:
            return dict(self.open(self.initial),explicit=True)
        default=self.home/".tracefs"
        choices=[default]
        if self.config.is_file():
            saved=Path(self.config.read_text(encoding="utf-8").strip())
            if saved.is_absolute() and bundled.default_library(self.home,saved)==saved:
                choices.insert(0,saved)
        for last in choices:
            if (last/"catalog.sqlite3").is_file():
                try:
                    return self.open(last)
                except (ValueError, OSError, sqlite3.Error):
                    pass
        self.repo=self.ticket=None
        return dict(version=VERSION,repo="",default=str(default),snaps=[],counts={},total=0)

    def demo(self):
        if self.assets is None:
            raise ValueError("请打开归档库或新建快照")
        return self.open(bundled.prepare(self.demo_dir,self.assets))

    def open(self, path):
        self.release()
        if not str(path).strip():
            raise ValueError("请选择归档库")
        repo=collect.absolute(path)
        if not (repo/"catalog.sqlite3").is_file():
            repo=repo/".tracefs"
        if not (repo/"catalog.sqlite3").is_file():
            raise ValueError("此目录中没有归档库，请选择含 catalog.sqlite3 的目录")
        with catalog.catalog(repo) as db:
            snaps=catalog.snapshots(db)["snapshots"]
            counts=Counter()
            for row in db.execute("SELECT extension,count(*) FROM versions GROUP BY extension"):
                for name, extensions in KINDS.items():
                    if row[0] in extensions.split():
                        counts[name]+=row[1]
                        break
        self.home.mkdir(parents=True,exist_ok=True)
        store.reject_links(self.config)
        self.config.write_text(str(repo),encoding="utf-8")
        self.repo,self.ticket=repo,None
        return dict(version=VERSION,repo=str(repo),demo=repo==self.demo_dir/".tracefs",
                    default=str(bundled.default_library(self.home,repo)),
                    snaps=snaps[::-1], counts=dict(counts),total=sum(s["files"] for s in snaps))

    def find(self, text="", kind="all", label=None, order="name", desc=False, page=0, file=False):
        if self.repo is None:
            return dict(rows=[],total=0,page=0)
        if kind not in (*KINDS,"all","latest") or order not in ORDER or type(page)!=int or page<0:
            raise ValueError("无效的筛选条件")
        text=text.strip()
        path=Path(text[1:-1] if len(text)>1 and text[0]==text[-1]=='"' else text)
        if file or (path.is_absolute() and path.is_file()):
            if not path.is_file():
                raise ValueError("未找到所选文件")
            text=store.sha256(path)
        if store.SHA.fullmatch(text):
            clauses,params=["v.sha256=?"],[text.lower()]
        else:
            clauses,params=search.filters(text)
        if label is not None:
            clauses.append("s.label=?")
            params.append(label)
        if kind=="latest":
            clauses.append(search.LATEST)
        elif kind in KINDS:
            exts=KINDS[kind].split()
            clauses.append("v.extension IN ("+",".join("?" for _ in exts)+")")
            params.extend(exts)
        base=" FROM versions v JOIN snapshots s ON v.snapshot=s.id"
        where=" WHERE "+" AND ".join(clauses) if clauses else ""
        columns="SELECT s.label,s.environment,s.created,s.root,v.path,v.sha256,c.size,c.archived"
        sort=" ORDER BY "+ORDER[order]+(" DESC" if desc else " ASC")+",v.name_key,v.path,s.id DESC"
        with catalog.catalog(self.repo) as db:
            db.create_function("fold_path",1,lambda s:s.casefold(),deterministic=True)
            total=db.execute("SELECT count(*)"+base+where,params).fetchone()[0]
            sql=columns+base+" JOIN contents c ON c.sha256=v.sha256"+where+sort+" LIMIT 50 OFFSET ?"
            rows=[dict(r) for r in db.execute(sql, [*params,page*50])]
        return dict(rows=rows,total=total,page=page)

    def inspect(self, item, live=False):
        result=ui_model.details(self.repo,item["sha256"], live=live)
        match=next((r for r in result["matches"] if r["label"]==item["label"]
                    and r["path"]==item["path"]), None)
        if not match:
            raise ValueError("此版本已变化，请重新查询")
        return dict(state=match["state"], archive=result["archive"], runs=result["runs"],
                    matches=len(result["matches"]),
                    preview=preview(self.repo,match) if result["archive"]=="verified" else None)

    def plan(self, item, target, whole, label=None, progress=None, cancel=None):
        self.ticket=None
        if not target.strip() or not Path(target).is_absolute():
            raise ValueError("请选择新目录的绝对路径")
        if label is not None and item is None:
            report=ui_model.recover_snapshot(self.repo,label,target,preview=True,
                                             progress=progress,cancel=cancel)
        else:
            report=ui_model.recover(self.repo,item,target,whole,preview=True,
                                    progress=progress,cancel=cancel)
        token=None
        if not report["issues"]:
            token=secrets.token_hex(16)
            self.ticket=token,(dict(item) if item is not None else None),target,whole,report["manifest_key"],label
        return dict(token=token,count=len(report["paths"]),paths=report["paths"][:100],
                    issues=report["issues"][:100],issueCount=len(report["issues"]))

    def apply(self, token, progress=None, cancel=None):
        saved,self.ticket=self.ticket,None
        if not saved or not secrets.compare_digest(saved[0], token):
            raise ValueError("请重新预检")
        _,item,target,whole,stamp,label=saved
        if label is not None and item is None:
            result=ui_model.recover_snapshot(self.repo,label,target,preview=False,expected=stamp,
                                             progress=progress,cancel=cancel)
        else:
            result=ui_model.recover(self.repo,item,target,whole,preview=False,expected=stamp,
                                    progress=progress,cancel=cancel)
        if result["issues"]:
            raise ValueError("归档内容已变化，请重新预检")
        return dict(target=result["target"], verified=result["verified"])

    def restorePlanAsync(self, item, target, whole, label=None):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        if not target.strip() or not Path(target).is_absolute():
            raise ValueError("请选择新目录的绝对路径")

        def work(cancel, progress):
            return self.plan(item,target,whole,label,progress=progress,cancel=cancel)

        return self._start_task("restorePlan",self.repo,work)

    def restoreApplyAsync(self, token):
        if self.repo is None:
            raise ValueError("请先打开归档库")

        def work(cancel, progress):
            return self.apply(token,progress=progress,cancel=cancel)

        return self._start_task("restore",self.repo,work)

    def create(self, repo, source, label, distro="", only=False, bestEffort=False):
        if not all(s.strip() for s in (repo,source,label)) or not Path(repo).is_absolute():
            raise ValueError("请填写源目录、归档库绝对路径和快照名称")
        if not distro and not Path(source).is_absolute():
            raise ValueError("请选择源目录绝对路径")
        if collect.absolute(repo)==self.demo_dir/".tracefs":
            raise ValueError("请选择其他归档目录")
        created=ui_model.snapshot(repo,source,label,distro,only,best_effort=bestEffort)
        data=self.open(repo)
        data["created"]=created
        return data

    def snapshotInfo(self, label):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        with catalog.catalog(self.repo) as db:
            return catalog.snapshot_info(db, label)

    def renameSnapshot(self, label, name):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        with catalog.catalog(self.repo) as db:
            return catalog.rename_snapshot(db, label, name, repo=self.repo)

    def deleteSnapshot(self, label, dryRun=False, keepObjects=False, vacuum=False):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        result=catalog.delete_snapshot(self.repo,label,dry_run=dryRun,
                                      keep_objects=keepObjects,vacuum=vacuum)
        return result

    def gc(self, dryRun=False):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        return catalog.gc(self.repo,dry_run=dryRun)

    def _start_task(self, kind, repo, work):
        with self.task_lock:
            if self.task and self.task.get("busy"):
                raise ValueError("已有整理任务正在进行，请等待完成或取消")
            cancel=threading.Event()
            self.task=dict(busy=True,kind=kind,message="正在准备…",done=0,total=0,
                           error="",cancelled=False,result=None,repo=str(repo) if repo else "")
            self.task_cancel=cancel

        def progress(stage, message, done=0, total=0):
            with self.task_lock:
                if self.task_cancel is cancel and self.task is not None:
                    self.task.update(stage=stage,message=message,done=int(done),total=int(total))

        def run():
            try:
                result=work(cancel,progress)
                with self.task_lock:
                    if self.task_cancel is cancel and self.task is not None:
                        cancelled=bool(isinstance(result,dict) and result.get("cancelled"))
                        self.task.update(busy=False,message="已取消" if cancelled else "已完成",
                                         result=result,cancelled=cancelled,done=0,total=0)
            except OperationCancelled as exc:
                with self.task_lock:
                    if self.task_cancel is cancel and self.task is not None:
                        self.task.update(busy=False,message="已取消",cancelled=True,
                                         error="",result=getattr(exc,"partial",None),done=0,total=0)
            except Exception as exc:
                with self.task_lock:
                    if self.task_cancel is cancel and self.task is not None:
                        self.task.update(busy=False,message="操作失败",error=str(exc)[:500],
                                         done=0,total=0)

        threading.Thread(target=run,daemon=True,name="tracefs-"+kind).start()
        return self.taskStatus()

    def taskStatus(self):
        with self.task_lock:
            if self.task is None:
                return dict(busy=False,kind="",message="",stage="",done=0,total=0,error="",
                            cancelled=False,result=None,repo="")
            return dict(self.task)

    def cancelTask(self):
        with self.task_lock:
            if self.task_cancel is not None:
                self.task_cancel.set()
                if self.task and self.task.get("busy") and not self.task.get("cancelled"):
                    self.task["message"]="正在取消…"
            return self.taskStatus()

    def createAsync(self, repo, source, label, distro="", only=False, bestEffort=False):
        if not all(s.strip() for s in (repo,source,label)) or not Path(repo).is_absolute():
            raise ValueError("请填写源目录、归档库绝对路径和快照名称")
        if not distro and not Path(source).is_absolute():
            raise ValueError("请选择源目录绝对路径")
        if collect.absolute(repo)==self.demo_dir/".tracefs":
            raise ValueError("请选择其他归档目录")

        def work(cancel, progress):
            return ui_model.snapshot(repo,source,label,distro,only,best_effort=bestEffort,
                                     progress=progress,cancel=cancel)

        return self._start_task("create",repo,work)

    def deleteSnapshotAsync(self, label, keepObjects=False, vacuum=False):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        repo=self.repo

        def work(cancel, progress):
            return catalog.delete_snapshot(repo,label,keep_objects=keepObjects,vacuum=vacuum,
                                           progress=progress,cancel=cancel)

        return self._start_task("delete",repo,work)

    def gcAsync(self):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        repo=self.repo

        def work(cancel, progress):
            return catalog.gc(repo,progress=progress,cancel=cancel)

        return self._start_task("gc",repo,work)

    def gcPreviewAsync(self):
        if self.repo is None:
            raise ValueError("请先打开归档库")
        repo=self.repo

        def work(cancel, progress):
            return catalog.gc(repo,dry_run=True,progress=progress,cancel=cancel)

        return self._start_task("gcPreview",repo,work)

    def mcp(self, action, **args):
        if action == "status":
            return mcp_setup.status(self.home)
        if action == "save":
            return mcp_setup.save(
                self.home,
                enabled=bool(args.get("enabled")),
                folder=args.get("folder", ""),
                gallery=args.get("gallery", ""),
                repo=args.get("repo", ""),
            )
        raise ValueError("不支持该 Agent 接入操作")

    def ai(self,action,**args):
        if action=="release":
            self.release()
            return dict(status="released")
        if self.repo is None:
            raise ValueError("请先打开归档库")
        if action=="thumbnail":
            with catalog.catalog(self.repo) as db:
                row=db.execute("""SELECT v.path,v.sha256,c.size FROM versions v
                    JOIN contents c ON c.sha256=v.sha256 WHERE v.snapshot=? AND v.path=?
                    AND v.sha256=? AND c.archived=1 AND v.extension IN ("""+
                    ",".join("?" for _ in EXTENSIONS)+")",
                    (args["snapshot"],args["path"],args["sha256"],*EXTENSIONS)).fetchone()
            if row:
                try:
                    return (preview(self.repo,row) or {}).get("image")
                except (OSError, ValueError):
                    pass
            return None
        from .semantic import dispatch,NativeProvider,SemanticUnavailable
        if action=="clear":
            self.release()
            return dispatch(self.repo,action)
        try:
            if not self.provider:
                self.provider=NativeProvider()
            result=dispatch(self.repo,action,provider=self.provider,**args)
            if result.get("status")=="semantic_unavailable":
                self.release()
            return result
        except SemanticUnavailable as exc:
            return dict(status="semantic_unavailable",error=str(exc))

    def disk(self,action,**args):
        from .disk import DiskIndex
        if self.disks is None:
            self.disks=DiskIndex(self.home)
        if action=="refresh":
            self.disks.close()
            return self.disks.status()
        if action=="analyze":
            from .semantic import NativeProvider
            if not self.provider:
                self.provider=NativeProvider()
            return self.disks.analyze(self.provider,**args)
        if action not in ("status","query","preview","pictures","reveal"):
            raise ValueError("不支持该磁盘操作")
        return getattr(self.disks,action)(**args)

    def respond(self, line):
        key=None
        try:
            msg=json.loads(line)
            key=msg["id"]
            if msg["op"] not in ("start","demo","open","find","inspect","plan","apply","create","ai","disk","visual",
                                 "snapshotInfo","renameSnapshot","deleteSnapshot","gc",
                                 "createAsync","deleteSnapshotAsync","gcAsync","gcPreviewAsync",
                                 "taskStatus","cancelTask","restorePlanAsync","restoreApplyAsync","mcp"):
                raise ValueError("不支持该操作")
            data=getattr(self,msg["op"])(**msg.get("args",{}))
            return dict(id=key,data=data)
        except Exception as exc:
            return dict(id=key,error=str(exc) or "操作失败")
