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

from . import edition, store
from .disk import epoch
from .picture_formats import EXTENSIONS, picture_filter
from .visual_install import PROBE_TIMEOUT, model_files_present, probe, remember_verification, runtime_state


def local(path):
    p=Path(path)
    if (not p.is_absolute() or str(p).startswith("\\\\") or ".." in p.parts or ":" in str(p)[2:]
            or (os.name=="nt" and ctypes.windll.kernel32.GetDriveTypeW(p.anchor)!=3)):
        raise ValueError("请选择本机固定磁盘上的目录或图片")
    store.reject_links(p)
    return p


def runtime(home=None):
    state=runtime_state(home)
    return state["python"],state["models"]


class VisualSession:
    def __init__(self,home,*,gallery=None,build_only=False):
        self.limits=edition.require_visual()
        self.home=Path(home)
        self.base=self.home/"visual-qwen2b-v1"
        self.config=self.base/"directories.json"
        self.build_only=bool(build_only)
        if self.build_only and gallery is None:
            raise ValueError("建库需要明确指定本机图库路径")
        self.read_only=gallery is not None and not self.build_only
        if gallery is not None:
            self.roots=[str(local(gallery))]
        else:
            store.reject_links(self.config)
            self.roots=json.loads(self.config.read_text(encoding="utf8")) if self.config.exists() else []
        self.proc=None
        self.lock=threading.RLock()
        self.data=dict(busy=False,searching=False,loaded=False,phase="",progress={},info={},error="",profile={})
        self.setup=dict(busy=False,stage="",message="",done=0,total=0,error="",source="")
        self.setup_cancel=None
        self._verify_generation=0
        self._verifying=False
        self.stderr_tail=""
        self.stderr_thread=None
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

    def status(self, force=False):
        limits=edition.require_visual()
        state=runtime_state(self.home, force=force)
        py,weights=state["python"],state["models"]
        python_ok=py.is_absolute() and py.is_file()
        model_ok=model_files_present(weights)
        verified=bool(state.get("verified"))
        grace=bool(state.get("grace"))
        if (python_ok and model_ok and not verified and (grace or state.get("checked") is False)
                and not self.setup.get("busy")):
            self._start_verify(py)
        with self.lock:
            verifying=bool(self._verifying)
            verify_error=state.get("verify_error","")
            if verifying and not verified:
                missing=""
            elif not python_ok and not model_ok:
                missing="both"
            elif not python_ok:
                missing="python"
            elif not model_ok:
                missing="model"
            elif not verified:
                missing="env"
            else:
                missing=""
            return dict(self.data,root=self.root,roots=self.roots,loading=bool(self.proc and not self.data["loaded"]),
                        available=python_ok and model_ok and (verified or grace),missing=missing,
                        verifying=verifying,verify_error=verify_error,
                        runtime=dict(source=state["source"],python=str(py) if python_ok else "",
                                     models=str(weights),verified=verified,grace=grace),
                        setup=dict(self.setup),model="Qwen3-VL-Embedding-2B",
                        edition=limits["edition"],tier=limits["tier"],reason=limits["reason"],
                        qwen_download=limits["qwen_download"],preload=limits["preload"])

    def _start_verify(self, python):
        with self.lock:
            if self._verifying:
                return
            self._verifying=True
            generation=self._verify_generation
        def run():
            try:
                info=probe(python,timeout=PROBE_TIMEOUT,temp=self.home/"tmp")
                if self._verify_generation==generation:
                    remember_verification(self.home,python,info)
            except Exception as exc:
                try:
                    if self._verify_generation==generation:
                        remember_verification(self.home,python,{"ok":False,"error":str(exc)[:200]})
                except Exception:
                    pass
            finally:
                with self.lock:
                    self._verifying=False
        threading.Thread(target=run,daemon=True,name="tracefs-visual-verify").start()

    def read(self,proc):
        idle=False
        thread=self.stderr_thread
        try:
            for line in proc.stdout:
                msg=json.loads(line)
                retired=msg.pop("retired",False)
                if retired:
                    # Publish completion only after the OS reclaimed CPU model
                    # pages. The UI can keep polling throughout process exit.
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait()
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
                    if retired:
                        self.proc=None
                        break
        finally:
            base="视觉进程已退出，请检查 Python、PyTorch 和 Transformers 环境；可点击底部「环境配置」重新检测"
            exited=False
            with self.lock:
                if self.proc is proc:
                    self.proc=None
                    if not idle and not self.data["error"]:
                        self.data["error"]=base
                        exited=True
                    self.data.update(loaded=False,busy=False,searching=False,phase="已释放模型",stage="off",
                                     device="",profile={})
            proc.stdout.close()
            proc.stdin.close()
            proc.wait()
            if thread is not None and thread.is_alive():
                thread.join(timeout=2)
            if proc.stderr is not None:
                proc.stderr.close()
            if exited and self.stderr_tail:
                tail=self.stderr_tail.strip().splitlines()[-1][:240]
                with self.lock:
                    if self.data.get("error")==base:
                        self.data["error"]=base+"（"+tail+"）"

    def drain_stderr(self,proc):
        try:
            for line in proc.stderr:
                text=line.decode("utf-8","replace").strip()
                if text:
                    with self.lock:
                        self.stderr_tail=(self.stderr_tail+text+"\n")[-1200:]
        except (OSError,ValueError):
            pass

    def send(self,action,**args):
        msg=json.dumps(dict(action=action,**args),ensure_ascii=True).encode()+b"\n"
        try:
            self.proc.stdin.write(msg)
            self.proc.stdin.flush()
        except (OSError,ValueError):
            if action not in ("foreground","background","pause"):
                raise

    def start(self):
        limits=edition.require_visual()
        if self.proc:
            return
        if not self.root:
            raise ValueError("请先选择图片文件夹")
        p=local(self.root)
        if not p.is_dir():
            raise ValueError("目录不可用")
        state=runtime_state(self.home)
        py,model=state["python"],state["models"]
        if not py.is_absolute() or not py.is_file():
            raise ValueError("缺少可用的视觉运行环境，请在视觉搜图中点击「环境配置」重新检测")
        model=local(model)
        if not model_files_present(model):
            if not limits["qwen_download"]:
                raise ValueError("未找到已有本地视觉模型，当前档位不支持在线配置")
            raise ValueError("缺少视觉模型，请在视觉搜图中点击「环境配置」并下载")
        if not (state.get("verified") or state.get("grace")):
            raise ValueError("视觉运行环境尚未通过验证，请在视觉搜图中点击「重新验证」")
        if self.read_only:
            if not self.db_path().is_file():
                raise ValueError("请先在视觉搜图中为此文件夹建立索引")
        else:
            self.base.mkdir(exist_ok=True,parents=True)
        script=Path(__file__).with_name("visual_worker.py")
        env=dict(os.environ,HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
                 TOKENIZERS_PARALLELISM="false",OPENBLAS_NUM_THREADS="2",MKL_NUM_THREADS="2",
                 OMP_NUM_THREADS="4",PYTHONUTF8="1")
        tier=limits["tier"]
        if tier=="Dorian":
            # On Windows an empty value can leave CUDA and torch's device count inconsistent.
            env.update(CUDA_VISIBLE_DEVICES="-1",OMP_NUM_THREADS="2",NUMEXPR_NUM_THREADS="2")
        elif tier=="Lydian":
            env.update(OMP_NUM_THREADS="6")
        for key in ("PYTHONHOME","PYTHONPATH"):
            env.pop(key,None)
        temporary=self.home/"tmp"
        temporary.mkdir(parents=True,exist_ok=True)
        env["TEMP"]=env["TMP"]=str(temporary)
        frozen=getattr(sys,"frozen",False) and os.name=="nt"
        if frozen:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
            env["PATH"]=os.pathsep.join(str(py.parent/d) for d in ("","Library/bin","DLLs"))+os.pathsep+env["PATH"]
        self.stderr_tail=""
        try:
            self.proc=subprocess.Popen([str(py),"-B","-P","-X","utf8","-u",str(script)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),cwd=script.parent)
        finally:
            if frozen:
                ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))
        self.stderr_thread=threading.Thread(target=self.drain_stderr,args=(self.proc,),daemon=True,
                                            name="tracefs-visual-stderr")
        self.stderr_thread.start()
        self.data.update(phase="正在启动视觉进程",error="")
        threading.Thread(target=self.read,args=(self.proc,),daemon=True).start()
        self.send("open",model=str(model),root=self.root,db=str(self.db_path()),
                  read_only=self.read_only,tier=tier)

    def _start_setup(self):
        edition.require_download()
        with self.lock:
            if self.setup.get("busy"):
                return
            self._verify_generation+=1
            cancel=threading.Event()
            self.setup_cancel=cancel
            self.setup=dict(busy=True,stage="checking",message="正在检测本机的视觉运行环境…",
                            done=0,total=0,error="",source="")
        threading.Thread(target=self._run_setup,args=(cancel,),daemon=True,
                         name="tracefs-visual-setup").start()

    def _run_setup(self,cancel):
        from . import visual_install
        def report(stage,message,done=0,total=0):
            with self.lock:
                if self.setup_cancel is cancel:
                    self.setup.update(busy=True,stage=stage,message=message,done=int(done),
                                      total=int(total),error="")
        try:
            result=visual_install.install(self.home,report=report,cancel=cancel)
            with self.lock:
                if self.setup_cancel is cancel:
                    self.setup.update(busy=False,stage="done",message="视觉环境已就绪",
                                      done=0,total=0,error="",source=result.get("source",""))
                    self.data.update(error="",phase="")
            self.inspect()
        except visual_install.SetupCancelled:
            with self.lock:
                if self.setup_cancel is cancel:
                    self.setup.update(busy=False,stage="cancelled",message="已取消，可稍后继续下载",
                                      done=0,total=0,error="")
        except Exception as exc:
            with self.lock:
                if self.setup_cancel is cancel:
                    self.setup.update(busy=False,stage="error",message="配置失败",
                                      error=str(exc)[:500],done=0,total=0)

    def close(self):
        with self.lock:
            proc,self.proc=self.proc,None
            loading=not self.data["loaded"] or self.data.get("stage")=="loading"
            self.data.update(loaded=False,searching=False,busy=False,phase="已释放模型",stage="off",
                             device="",profile={})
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
            if self.build_only and action not in ("status","build","pause","release"):
                raise ValueError("仅允许为指定图库建立或暂停索引")
            if self.read_only and action not in ("status","search","page","result","release"):
                raise ValueError("此图库仅供查询")
            if action=="status":
                return self.status()
            if action=="verify":
                return self.status(force=True)
            if action=="setup":
                self._start_setup()
                return self.status()
            if action=="cancelSetup":
                if self.setup_cancel:
                    self.setup_cancel.set()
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
                if (self.limits["preload"] and self.root and self.data["info"].get("total") and self.status()["available"]
                        and not self.data["busy"] and not self.data["searching"]):
                    self.start()
                    self.send("preload")
                return self.status()
            if action=="warm":
                if (self.limits["preload"] and not self.proc and self.root and self.data["info"].get("total")
                        and self.status()["available"] and not self.data["error"]):
                    self.start()
                    if self.limits["resident"]:
                        self.send("preload")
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
            if action in ("search","page","zoom") and self.data["busy"] and (
                    self.limits["tier"]=="Dorian" or self.data.get("device")=="CPU"):
                raise ValueError("请等待 CPU 建库完成或先暂停索引")
            if self.setup.get("busy") and action in ("build","search","page","zoom"):
                raise ValueError("正在配置视觉环境，请稍候")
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
                self.data.update(phase="",error="",device="",profile={})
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
