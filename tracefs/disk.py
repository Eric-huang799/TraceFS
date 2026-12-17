"""TraceFS adapter to the local ev-* engine. Metadata and archives stay separate."""
import base64
import ctypes
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path, PurePosixPath
import queue
import re
import subprocess
import sys
import threading
import time
from . import store
from .picture_formats import EXTENSIONS, picture_filter


def fixed_roots():
    kernel=ctypes.windll.kernel32
    mask=kernel.GetLogicalDrives()
    return [Path(root) for i in range(26) if mask & (1<<i)
            and kernel.GetDriveTypeW(root:=chr(65+i)+":\\")==3]


def epoch(day, after=False):
    if not day:
        return 2**62 if after else -2**62
    return int((datetime.strptime(day,"%Y-%m-%d")+timedelta(days=int(after))).timestamp())


class DiskIndex:
    READ_TIMEOUT = 20
    def __init__(self,profile,roots=None):
        self.roots=fixed_roots() if roots is None else list(map(Path,roots))
        if not self.roots:
            raise ValueError("未发现可用的本地固定磁盘")
        key=hashlib.sha256("\n".join(map(str,self.roots)).encode()).hexdigest()[:16]
        self.cache=Path(profile)/"diskindex"/(key+".bin")
        self.child=None
        self.question=None
        self.allowed=set()
        self.lines=None

    def close(self):
        proc,self.child=self.child,None
        if proc:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait()
            proc.stdout.close()

    @staticmethod
    def _read_lines(proc,out):
        try:
            for line in proc.stdout:
                out.put(line)
        except (OSError,ValueError):
            pass
        finally:
            out.put(None)

    def _send(self,line):
        if not self.child or self.child.poll() is not None:
            self.close()
            base=Path(getattr(sys,"_MEIPASS",Path(__file__).resolve().parents[1]))
            tool=base/"runtime"/"tracefs-disk.exe"
            if not tool.is_file():
                raise ValueError("缺少全磁盘引擎，请编译 disk-rs 并放入 runtime")
            store.reject_links(self.cache)
            self.cache.parent.mkdir(exist_ok=True,parents=True)
            self.child=subprocess.Popen([tool,self.cache,*self.roots],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            self.lines=queue.Queue()
            threading.Thread(target=self._read_lines,args=(self.child,self.lines),
                             daemon=True,name="tracefs-disk-lines").start()
        proc=self.child
        deadline=time.monotonic()+self.READ_TIMEOUT
        def read():
            remaining=deadline-time.monotonic()
            try:
                if remaining<=0:
                    raise queue.Empty()
                buf=self.lines.get(timeout=remaining)
            except queue.Empty:
                self.close()
                raise ValueError("全磁盘引擎响应超时，请稍后重试或刷新") from None
            if buf is None:
                self.close()
                raise ValueError("全磁盘引擎已退出，请点刷新重试")
            return buf.rstrip(b"\r\n").decode().split("\t")
        proc.stdin.write((line+"\n").encode())
        proc.stdin.flush()
        head=read()
        if head[0]=="ERR":
            raise ValueError(head[1])
        fields="count skipped generation ready watching lost cached progress total".split()
        status=dict(zip(fields,map(int,head[1:-1]),strict=True))
        rows=[]
        for _ in range(int(head[-1])):
            path,size,mtime,folder=read()
            p=Path(path)
            rows.append(dict(path=path,name=p.name,parent=str(p.parent),size=int(size),
                             mtime=int(mtime),folder=bool(int(folder))))
        return dict(status,roots=list(map(str,self.roots)),rows=rows)

    def status(self):
        return self._send("s")

    def query(self,text="",limit=50,offset=0,order="time",desc=None,start="",end="",mode=""):
        if desc is None:
            desc=order=="time"
        if order not in ("name","path","size","time") or mode not in ("","matlab"):
            raise ValueError("无效的排序或范围")
        if not 0<=int(offset)<=50000 or not 1<=int(limit)<=4096:
            raise ValueError("请缩小搜索范围后继续翻页")
        text=" ".join(text.splitlines()).replace("\t"," ").strip()
        if any(ord(c)<32 for c in text):
            raise ValueError("请移除控制字符")
        if re.match(r"^[a-zA-Z]:[\\/]",text):
            text='path:"'+text.replace("/","\\").strip('"')+'"'
        lo,hi=epoch(start),epoch(end,True)
        if lo>=hi:
            raise ValueError("起始日期应早于或等于结束日期")
        zone=int(datetime.now().astimezone().utcoffset().total_seconds())
        return self._send("\t".join(map(str,("q",int(offset),int(limit),order,int(bool(desc)),
                                              lo,hi,zone,mode,text))))

    def _path(self,path):
        p=Path(path)
        if (not p.is_absolute() or str(p).startswith("\\\\") or ".." in p.parts or ":" in str(p)[2:]
                or not any(p.is_relative_to(root) for root in self.roots) or p.is_reserved()):
            raise ValueError("路径超出本机搜索范围")
        for item in (p,*p.parents):
            if item.lstat().st_file_attributes & (0x400|0x1000|0x40000|0x400000):
                raise ValueError("跳过链接、联接点和离线文件")
        return p

    def reveal(self,path):
        p=self._path(path)
        subprocess.Popen([str(Path(os.environ["WINDIR"])/"explorer.exe"),"/select,",str(p)])
        return True

    def _image(self,p):
        from .workbench import dimensions
        if p.suffix[1:].lower() not in EXTENSIONS or p.stat().st_size>4*store.BLOCK:
            return
        with p.open("rb") as f:
            data=f.read(4*store.BLOCK+1)
        mime,w,h=dimensions(data)
        if mime and len(data)<=4*store.BLOCK and 0<w<=4096 and 0<h<=4096:
            return data,mime,w,h

    def preview(self,path):
        from .workbench import TEXT
        p=self._path(path)
        if p.is_file():
            image=self._image(p)
            if image:
                data,mime,w,h=image
                return dict(image=f"data:image/{mime};base64,"+base64.b64encode(data).decode(),w=w,h=h)
            if p.suffix[1:].lower() in TEXT:
                with p.open("rb") as f:
                    data=f.read(24001)
                if b"\0" not in data:
                    return dict(text=data[:24000].decode("utf-8-sig","replace"),cut=len(data)>24000)
        return {}

    def pictures(self,text,start="",end="",extension=""):
        from .semantic import project,ranking
        self.allowed.clear()
        text=text.strip()
        if (not text and not extension) or len(text)>512:
            raise ValueError("请用 1 至 512 个字符描述图片")
        extensions,text=picture_filter(text,extension)
        matlab="matlab" in text.casefold() or ".m脚本" in text
        result=self.query("file: ext:"+";".join(extensions),limit=4096,start=start,end=end,
                          mode="matlab" if matlab else "")
        folders={}
        hits=[]
        checked=0
        for row in result["rows"]:
            p=Path(row["path"])
            if matlab and p.parent not in folders:
                scripts=folders[p.parent]=[]
                if checked<256:
                    try:
                        for script in self._path(p.parent).glob("*.m"):
                            if checked>=256:
                                break
                            checked+=1
                            try:
                                with self._path(script).open("rb") as stream:
                                    body=stream.read(262145)
                                if len(body)<=262144:
                                    scripts.append((PurePosixPath(script.name),*project.parse_script(body)))
                            except (OSError,ValueError):
                                continue
                    except (OSError,ValueError):
                        pass
            clue=project.match({(0,"."):folders.get(p.parent,())},{"snapshot":0,"path":p.name})
            row.update(clue=clue)
            hits.append(dict(rank_score=0.0,versions=[row]))
        project.rerank(text,ranking.query_terms(text),hits)
        for row,hit in zip(result["rows"],hits,strict=True):
            row["score"]=round(hit["rank_score"],6)
        result["rows"].sort(key=lambda r:-r["score"])
        result.update(considered=len(hits),scripts=checked,matlab=matlab,
                      formats=extensions if extensions!=EXTENSIONS else ())
        # Only read a small shortlist, and only on an explicit picture search.
        unique=[]
        by_digest={}
        for i,row in enumerate(result["rows"][:100]):
            if i<32:
                try:
                    image=self._image(self._path(row["path"]))
                except (OSError,ValueError):
                    image=None
                if image:
                    digest=hashlib.sha256(image[0]).digest()
                    if digest in by_digest:
                        by_digest[digest]["copies"].append(row)
                        continue
                    by_digest[digest]=row
            row["copies"]=[]
            unique.append(row)
        result["rows"]=unique
        self.allowed={r["path"] for r in result["rows"][:8]}
        return result

    def analyze(self,provider,path,text):
        from .semantic.index import unit
        if path not in self.allowed or not 0<len(text)<=512:
            raise ValueError("请先搜索图片")
        extensions,text=picture_filter(text)
        if Path(path).suffix[1:].lower() not in extensions:
            raise ValueError("图片与指定后缀不符，请重新查找")
        text=text or "图片"
        image=self._image(self._path(path))
        if not image:
            return {}
        if self.question!=(text,provider.key):
            self.vector=unit(provider.encode_text(text),1024)
            self.question=(text,provider.key)
        caption,vec=provider.encode_image(image[0])
        return dict(caption=caption,cosine=sum(a*b for a,b in zip(self.vector,unit(vec,1024),strict=True)))
