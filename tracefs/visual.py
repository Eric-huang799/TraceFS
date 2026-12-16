"""Local visual index controller. The UI never waits on a model forward pass."""
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

from . import store
from .disk import epoch
from .picture_formats import EXTENSIONS, picture_filter


def local(path):
    p=Path(path)
    if (not p.is_absolute() or str(p).startswith("\\\\") or ".." in p.parts or ":" in str(p)[2:]
            or (os.name=="nt" and ctypes.windll.kernel32.GetDriveTypeW(p.anchor)!=3)):
        raise ValueError("请选择本机固定磁盘上的目录或图片")
    store.reject_links(p)
    return p


def runtime():
    base=Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parents[1]
    py=Path(os.environ.get("TRACEFS_VISUAL_PYTHON") or (
        Path(os.environ.get("ProgramData",r"C:\ProgramData"))/"anaconda3"/"python.exe"
        if getattr(sys,"frozen",False) else sys.executable))
    weights=Path(os.environ.get("TRACEFS_VL_DIR") or Path(os.environ.get("TRACEFS_MODELS") or base/"models")/
                 "Qwen3-VL-Embedding-2B")
    return py,weights


class VisualSession:
    def __init__(self,home,*,gallery=None):
        self.base=Path(home)/"visual-qwen2b-v1"
        self.config=self.base/"directories.json"
        store.reject_links(self.config)
        self.read_only=gallery is not None
        if self.read_only:
            self.roots=[str(local(gallery))]
        else:
            self.roots=json.loads(self.config.read_text(encoding="utf8")) if self.config.exists() else []
        self.proc=None
        self.lock=threading.RLock()
        self.data=dict(busy=False,searching=False,loaded=False,phase="",progress={},info={},error="")
        self.root=self.roots[0] if self.roots else ""
        self.result=self.full=self.resume=None
        if self.root:
            self.inspect()

    def db_path(self):
        tag=sha256(os.path.normcase(self.root).encode()).hexdigest()
        path=self.base/(tag+".sqlite3")
        for name in (str(path),str(path)+"-shm",str(path)+"-wal"):
            store.reject_links(Path(name))
        return path

    def inspect(self):
        self.data.update(info={},progress={})
        path=self.db_path()
        if path.is_file():
            try:
                db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)
                try:
                    n,u=db.execute("SELECT count(*),count(DISTINCT vid) FROM files").fetchone()
                    done=db.execute("SELECT completed FROM meta").fetchone()[0]
                    self.data["info"]=dict(total=n,unique=u,completed=done)
                finally:
                    db.close()
            except (sqlite3.Error,TypeError):
                self.data["error"]="索引读取失败，请检查视觉库"

    def status(self):
        py,weights=runtime()
        with self.lock:
            return dict(self.data,root=self.root,roots=self.roots,loading=bool(self.proc and not self.data["loaded"]),
                        available=py.is_file() and
                        (weights/"model.safetensors").is_file(),model="Qwen3-VL-Embedding-2B")

    def read(self,proc):
        idle=False
        try:
            for line in proc.stdout:
                msg=json.loads(line)
                with self.lock:
                    if self.proc is not proc:
                        return
                    if "resume" in msg:
                        self.resume=msg.pop("resume")
                    if "result" in msg:
                        self.result=msg.pop("result")
                    if "full" in msg:
                        self.full=msg.pop("full")
                    idle=msg.pop("idle",False)
                    self.data.update(msg)
        finally:
            with self.lock:
                if self.proc is proc:
                    self.proc=None
                    if not idle and not self.data["error"]:
                        self.data["error"]="视觉进程已退出，请检查 Python、PyTorch 和 Transformers 环境"
                    self.data.update(loaded=False,busy=False,searching=False,phase="已释放模型",stage="off")
            proc.stdout.close()
            proc.stdin.close()
            proc.wait()

    def send(self,action,**args):
        msg=json.dumps(dict(action=action,**args),ensure_ascii=True).encode()+b"\n"
        self.proc.stdin.write(msg)
        self.proc.stdin.flush()

    def start(self):
        if self.proc:
            return
        if not self.root:
            raise ValueError("请先选择图片文件夹")
        p=local(self.root)
        if not p.is_dir():
            raise ValueError("目录不可用")
        py,model=runtime()
        if not py.is_absolute() or not py.is_file():
            raise ValueError("请配置 TRACEFS_VISUAL_PYTHON 指向本机 Python")
        if not (local(model)/"model.safetensors").is_file():
            raise ValueError("缺少 Qwen3-VL-Embedding-2B，请检查模型目录")
        if self.read_only:
            if not self.db_path().is_file():
                raise ValueError("请先在视觉搜图中为此文件夹建立索引")
        else:
            self.base.mkdir(exist_ok=True,parents=True)
        script=Path(__file__).with_name("visual_worker.py")
        env=dict(os.environ,HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
                 TOKENIZERS_PARALLELISM="false",OPENBLAS_NUM_THREADS="2",MKL_NUM_THREADS="2",
                 OMP_NUM_THREADS="4",PYTHONUTF8="1")
        for key in ("PYTHONHOME","PYTHONPATH"):
            env.pop(key,None)
        frozen=getattr(sys,"frozen",False) and os.name=="nt"
        if frozen:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
            env["PATH"]=os.pathsep.join(str(py.parent/d) for d in ("","Library/bin","DLLs"))+os.pathsep+env["PATH"]
        try:
            self.proc=subprocess.Popen([str(py),"-B","-P","-X","utf8","-u",str(script)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),cwd=script.parent)
        finally:
            if frozen:
                ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))
        self.data.update(phase="正在启动视觉进程",error="")
        threading.Thread(target=self.read,args=(self.proc,),daemon=True).start()
        self.send("open",model=str(model),root=self.root,db=str(self.db_path()),read_only=self.read_only)

    def close(self):
        with self.lock:
            proc,self.proc=self.proc,None
            loading=not self.data["loaded"] or self.data.get("stage")=="loading"
            self.data.update(loaded=False,searching=False,busy=False,phase="已释放模型",stage="off")
        if proc:
            try:
                if loading:
                    proc.terminate()
                    proc.wait()
                    return
                proc.stdin.write(b'{"action":"close"}\n')
                proc.stdin.flush()
                proc.wait(timeout=2)
            except (OSError,ValueError,subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait()

    def dispatch(self,action,**args):
        with self.lock:
            if self.read_only and action not in ("status","search","page","result","release"):
                raise ValueError("此图库仅供查询")
            if action=="status":
                return self.status()
            if action=="foreground":
                if self.proc:
                    self.send("foreground")
                return self.status()
            if action=="dismiss":
                self.result=self.full=self.resume=None
                if self.proc:
                    self.send("background")
                return self.status()
            if action=="preload":
                if (self.root and self.data["info"].get("total") and self.status()["available"]
                        and not self.data["busy"] and not self.data["searching"]):
                    self.start()
                    self.send("preload")
                return self.status()
            if action=="warm":
                if (not self.proc and self.root and self.data["info"].get("total")
                        and self.status()["available"] and not self.data["error"]):
                    self.start()
                return self.status()
            if action=="result":
                return self.result
            if action=="full":
                return self.full
            if action=="pause":
                if self.proc and self.data["busy"]:
                    if self.data["loaded"] and self.data.get("stage")!="loading":
                        self.send("pause")
                    else:
                        self.close()
                        self.data.update(phase="已暂停，可继续更新")
                return self.status()
            if self.data["searching"]:
                raise ValueError("视觉查询尚未完成")
            if action in ("select","release","forget"):
                if self.data["busy"]:
                    raise ValueError("请先暂停索引")
                if action=="select":
                    p=local(args["path"])
                    if not p.is_dir():
                        raise ValueError("请选择图片文件夹")
                self.close()
                if action=="release":
                    return self.status()
                if action=="forget":
                    if not self.root or args.get("path")!=self.root:
                        raise ValueError("视觉库已切换，请重新确认")
                    db=self.db_path()
                    for file in (db,Path(str(db)+"-shm"),Path(str(db)+"-wal")):
                        file.unlink(missing_ok=True)
                    self.roots=[r for r in self.roots if r!=self.root]
                else:
                    self.roots=[str(p)]+[r for r in self.roots if Path(r)!=p]
                self.root=self.roots[0] if self.roots else ""
                self.base.mkdir(exist_ok=True,parents=True)
                temp=self.config.with_suffix(".tmp")
                store.reject_links(temp)
                temp.write_text(json.dumps(self.roots),encoding="utf8")
                temp.replace(self.config)
                self.result=self.full=self.resume=None
                self.data.update(phase="",error="",device="")
                self.inspect()
                return self.status()
            if action=="build":
                if not self.data["busy"]:
                    self.start()
                    self.data.update(busy=True,error="",progress={})
                    self.send("build")
                return self.status()
            if action=="search":
                raw=args.get("text","").strip()
                if len(raw)>512:
                    raise ValueError("描述不能超过 512 字")
                extensions,text=picture_filter(raw,args.get("extension",""))
                ref=args.get("reference","")
                if ref:
                    ref=str(local(ref))
                    if self.read_only and not Path(ref).is_relative_to(self.root):
                        raise ValueError("参考图必须位于授权图库内")
                if not text and not ref:
                    raise ValueError("请输入画面描述或选一张参考图。只查后缀可使用普通搜索。")
                lo=epoch(args.get("start")) if args.get("start") else None
                hi=epoch(args.get("end"),True) if args.get("end") else None
                if lo is not None and hi is not None and lo>=hi:
                    raise ValueError("起始日期晚于结束日期")
                query=dict(text=text,reference=ref,extensions=extensions if extensions!=EXTENSIONS else (),
                           lo=lo*10**9 if lo is not None else None,hi=hi*10**9 if hi is not None else None)
                self.start()
                if self.read_only:
                    query["offset"]=int(args.get("offset",0))
                self.result=self.resume=None
                self.send("search",query=query)
            elif action=="page" and (self.proc or self.resume):
                self.start()
                self.send(action,offset=int(args["offset"]),resume=self.resume)
            elif action=="zoom":
                if not self.result or not any(row["path"]==args["path"] for row in self.result["rows"]):
                    raise ValueError("请选择本页中的图片")
                self.start()
                self.full=None
                self.send(action,path=str(local(args["path"])))
            else:
                raise ValueError("请重新执行视觉查询")
            self.data.update(searching=True,error="")
            return self.status()
