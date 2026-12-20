"""Private, single-owner visual retrieval process. Requests interleave with index batches."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import numpy as np
from PIL import Image, ImageOps

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
MAX_BYTES = 32*1024**2
SKIP_ATTRS = 0x400|0x1000|0x40000|0x400000
PAGE = 12
GPU_BATCH = 12
VISION_IDLE_SECONDS = 15
LANGUAGE_IDLE_SECONDS = 60
IMAGE_ERRORS = (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError, RuntimeError)


def check_path(p):
    if not p.is_absolute() or str(p).startswith("\\\\") or ".." in p.parts or ":" in str(p)[2:]:
        raise ValueError("请选择本机绝对路径")
    for item in (p,*p.parents):
        st = item.lstat()
        if item.is_symlink() or getattr(st,"st_file_attributes",0) & SKIP_ATTRS:
            raise ValueError("跳过链接、联接点和离线文件")


def stamp(p):
    st=p.stat()
    return st.st_size,st.st_mtime_ns


def read_image(p, expected=None):
    check_path(p)
    before=stamp(p)
    if p.suffix.lower() not in IMAGE_TYPES or not 0<before[0]<=MAX_BYTES:
        raise ValueError("参考图须为 32 MiB 以内的 PNG、JPEG、GIF 或 WebP")
    if expected and before!=expected:
        raise ValueError("文件已变化，请更新索引")
    with p.open("rb") as stream:
        data=stream.read(MAX_BYTES+1)
    if len(data)!=before[0] or stamp(p)!=before:
        raise ValueError("文件读取期间发生变化")
    return data


def decode(data):
    with Image.open(BytesIO(data),formats=("JPEG","PNG","GIF","WEBP")) as frame:
        if max(frame.size)>8192 or frame.width*frame.height>36_000_000 or max(frame.size)>100*min(frame.size):
            raise ValueError("图片过大或宽高比超限")
        im=ImageOps.exif_transpose(frame)
        if "A" in im.getbands() or "transparency" in im.info:
            rgba=im.convert("RGBA")
            im=Image.new("RGB",rgba.size,"white")
            im.paste(rgba,mask=rgba.getchannel("A"))
        return im.convert("RGB")


def preview(image, large=False):
    image.thumbnail((1440,940) if large else (314,200),Image.Resampling.LANCZOS)
    out=BytesIO()
    image.save(out,format="JPEG",quality=90 if large else 82)
    return "data:image/jpeg;base64,"+base64.b64encode(out.getvalue()).decode("ascii")


def index_image(data):
    frame=decode(data)
    frame.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    return frame


def tick(t):
    return round((time.perf_counter()-t)*1000,2)


class Gallery:
    def __init__(self, path, root, encoder, *, read_only=False):
        self.root=Path(root)
        check_path(self.root)
        if not self.root.is_dir():
            raise ValueError("图片目录不可用")
        self.encoder=encoder
        self.path=Path(path)
        self.read_only=read_only
        if read_only:
            self.db=sqlite3.connect(self.path.as_uri()+"?mode=ro",timeout=8,uri=True)
            self.db.execute("PRAGMA trusted_schema=OFF")
        else:
            self.db=sqlite3.connect(self.path,timeout=8)
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS meta(root TEXT PRIMARY KEY,completed INTEGER);
            CREATE TABLE IF NOT EXISTS vectors(id INTEGER PRIMARY KEY AUTOINCREMENT,sha BLOB UNIQUE,vec BLOB);
            CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY,size INTEGER,mtime INTEGER,
                ext TEXT,vid INTEGER REFERENCES vectors(id),seen INTEGER);
            CREATE INDEX IF NOT EXISTS by_vector ON files(vid);
            CREATE INDEX IF NOT EXISTS by_type ON files(ext,mtime);
        """)
        old=self.db.execute("SELECT root FROM meta").fetchone()
        if (not old and read_only) or (old and Path(old[0])!=self.root):
            self.db.close()
            raise ValueError("视觉库与目录不匹配")
        if not read_only:
            self.db.execute("INSERT OR IGNORE INTO meta VALUES(?,0)",(str(self.root),))
            self.db.commit()
        self.blocks=[]
        self.ranked=[]
        self.last_key=self.last_vector=None
        self.last_id=0
        self.last_search={}
        self.selection=None
        self.low_memory=getattr(encoder,"tier","")=="Dorian"
        self.threads=2 if self.low_memory else 3
        self.pool=ThreadPoolExecutor(max_workers=self.threads,thread_name_prefix="images")

    def set_threads(self,workers):
        workers=max(1,min(8,int(workers or 3)))
        if workers==self.threads:
            return
        old=self.pool
        self.threads=workers
        self.pool=ThreadPoolExecutor(max_workers=workers,thread_name_prefix="images")
        old.shutdown(wait=False)

    def close(self):
        self.pool.shutdown(wait=True,cancel_futures=True)
        self.db.close()

    def clear_view(self):
        self.blocks.clear()
        self.last_id=0
        self.selection=self.ids=None
        self.ranked=[]
        self.candidates=[]
        self.last_key=self.last_vector=None
        self.last_search={}

    def info(self):
        total=self.db.execute("SELECT count(*) FROM files").fetchone()[0]
        unique=self.db.execute("SELECT count(DISTINCT vid) FROM files").fetchone()[0]
        done=self.db.execute("SELECT completed FROM meta").fetchone()[0]
        return dict(total=total,unique=unique,completed=done)

    def entries(self,stats):
        stack=[self.root]
        while stack:
            folder=stack.pop()
            try:
                check_path(folder)
                with os.scandir(folder) as it:
                    for e in it:
                        try:
                            if e.is_symlink() or getattr(e.stat(follow_symlinks=False),"st_file_attributes",0)&SKIP_ATTRS:
                                if e.is_dir(follow_symlinks=False):
                                    stats["inaccessible"]+=1
                                elif Path(e.name).suffix.lower() in IMAGE_TYPES:
                                    stats["skipped"]+=1
                                continue
                            if e.is_dir(follow_symlinks=False):
                                p=Path(e.path)
                                if e.name.casefold()!=".tracefs" and p!=self.path.parent:
                                    stack.append(p)
                            elif e.is_file(follow_symlinks=False) and Path(e.name).suffix.lower() in IMAGE_TYPES:
                                yield Path(e.path)
                        except OSError:
                            stats["inaccessible"]+=1
            except (OSError,ValueError):
                if folder==self.root:
                    raise ValueError("图片目录不可用，已保留之前的索引")
                stats["inaccessible"]+=1
            yield None

    def commit_batch(self, pending, stats):
        if not pending:
            return
        valid=[]
        frames=[]
        for digest,(future,rows) in pending.items():
            try:
                frames.append(future.result())
                valid.append((digest,rows))
            except IMAGE_ERRORS:
                stats["skipped"]+=len(rows)
                self.db.executemany("DELETE FROM files WHERE path=?",((row[0],) for row in rows))
        pending.clear()
        if not valid:
            return
        vectors=getattr(self.encoder,"encode_batch",self.encoder.encode)(frames=frames)
        if vectors.shape!=(len(valid),self.encoder.width) or not np.isfinite(vectors).all():
            raise ValueError("视觉模型返回无效向量")
        for (digest,rows),vector in zip(valid,vectors,strict=True):
            vid=self.db.execute("INSERT INTO vectors(sha,vec) VALUES(?,?)",
                                (digest,vector.astype("<f2").tobytes())).lastrowid
            for row in rows:
                self.link(row,vid)
            stats["encoded"]+=1
            stats["reused"]+=len(rows)-1

    def link(self,row,vid):
        self.db.execute("INSERT OR REPLACE INTO files(path,size,mtime,ext,seen,vid) VALUES(?,?,?,?,?,?)",(*row,vid))

    def build(self, batch=GPU_BATCH):
        start=time.perf_counter()
        generation=time.time_ns()
        stats=dict(scanned=0,skipped=0,inaccessible=0,encoded=0,reused=0)
        pending={}
        self.db.execute("UPDATE meta SET completed=0")
        self.db.commit()
        last=start
        try:
            for p in self.entries(stats):
                if p is not None:
                    stats["scanned"]+=1
                    try:
                        size,mtime=stamp(p)
                        row=(str(p),size,mtime,p.suffix[1:].lower(),generation)
                        prev=self.db.execute("SELECT size,mtime,vid FROM files WHERE path=?",(str(p),)).fetchone()
                        if prev and prev[:2]==(size,mtime):
                            self.db.execute("UPDATE files SET seen=? WHERE path=?",(generation,str(p)))
                            stats["reused"]+=1
                        else:
                            data=read_image(p,(size,mtime))
                            digest=hashlib.sha256(data).digest()
                            known=self.db.execute("SELECT id FROM vectors WHERE sha=?",(digest,)).fetchone()
                            if known:
                                self.link(row,known[0])
                                stats["reused"]+=1
                            elif digest in pending:
                                pending[digest][1].append(row)
                            else:
                                pending[digest]=(self.pool.submit(index_image,data),[row])
                    except IMAGE_ERRORS:
                        stats["skipped"]+=1
                        self.db.execute("DELETE FROM files WHERE path=?",(str(p),))
                if len(pending)>=batch or time.perf_counter()-last>.35:
                    self.commit_batch(pending,stats)
                    self.db.commit()
                    batch=min(batch,int(getattr(self.encoder,"batch",batch)) or batch)
                    yield dict(stats,elapsed=tick(start))
                    last=time.perf_counter()
            self.commit_batch(pending,stats)
            # Remove stale paths even when an unrelated subfolder was inaccessible.
            self.db.execute("DELETE FROM files WHERE seen<>?",(generation,))
            self.db.execute("DELETE FROM vectors WHERE NOT EXISTS (SELECT 1 FROM files WHERE files.vid=vectors.id)")
            self.db.execute("UPDATE meta SET completed=?", (int(time.time()),))
            self.db.commit()
            self.blocks.clear()
            self.last_id=0
            yield dict(stats,elapsed=tick(start),finished=True,**self.info())
        finally:
            self.db.rollback()

    def scores(self, query):
        # Append newly committed vectors in blocks, without re-reading image files.
        # On integrated machines, score bounded blocks instead of retaining
        # up to 8 KiB of FP32 vectors per photo for the lifetime of the worker.
        if self.low_memory:
            maximum=self.db.execute("SELECT coalesce(max(id),0) FROM vectors").fetchone()[0]
            values=np.zeros(maximum+1,dtype=np.float32)
        cur=self.db.execute("SELECT id,vec FROM vectors WHERE id>? ORDER BY id",(self.last_id,))
        while rows:=cur.fetchmany(512 if self.low_memory else 8192):
            ids=np.asarray([r[0] for r in rows],dtype=np.int64)
            arr=np.frombuffer(b"".join(r[1] for r in rows),dtype="<f2").reshape(len(ids),self.encoder.width)
            matrix=arr.astype(np.float32)
            if not np.isfinite(matrix).all():
                raise ValueError("索引含损坏向量，请重建视觉库")
            matrix/=np.maximum(np.linalg.norm(matrix,axis=1,keepdims=True),1e-8)
            if self.low_memory:
                values[ids]=matrix@query
                continue
            self.blocks.append((ids,matrix))
            self.last_id=int(ids[-1])
        if self.low_memory:
            return values
        values=np.zeros(self.last_id+1,dtype=np.float32)
        for ids,matrix in self.blocks:
            values[ids]=matrix@query
        return values

    def search(self, text="",reference="",extensions=(),lo=None,hi=None,*,resume=None,offset=0):
        start=time.perf_counter()
        clauses=[]
        args=[]
        if extensions:
            clauses.append("ext IN ("+",".join("?" for _ in extensions)+")")
            args.extend(extensions)
        if lo is not None:
            clauses.append("mtime>=?")
            args.append(lo)
        if hi is not None:
            clauses.append("mtime<?")
            args.append(hi)
        selected=" WHERE "+" AND ".join(clauses) if clauses else ""
        sql="SELECT vid,min(path),count(*),size,mtime FROM files"+selected+" GROUP BY vid"
        selection=(sql,tuple(args),self.db.total_changes,self.db.execute("PRAGMA data_version").fetchone()[0])
        if selection!=self.selection:
            self.candidates=list(self.db.execute(sql,args))
            self.ids=np.fromiter((r[0] for r in self.candidates),dtype=np.int64,count=len(self.candidates))
            self.selection=selection
        candidates=self.candidates
        self.ranked=[]
        filter_ms=tick(start)
        query_ms=rank_ms=0
        if candidates:
            t=time.perf_counter()
            if self.read_only and reference and not Path(reference).is_relative_to(self.root):
                raise ValueError("参考图必须位于授权图库内")
            data=read_image(Path(reference)) if reference else None
            key=(text,hashlib.sha256(data).digest() if data else None)
            if resume:
                vector=np.frombuffer(base64.b64decode(resume,validate=True),dtype="<f4")
                if len(vector)!=self.encoder.width or not np.isfinite(vector).all():
                    raise ValueError("请重新搜索")
                self.last_key=None
                self.last_vector=vector
            elif key!=self.last_key:
                vector=None
                if data and not text:
                    cached=self.db.execute("SELECT vec FROM vectors WHERE sha=?",(key[1],)).fetchone()
                    if cached:
                        vector=np.frombuffer(cached[0],dtype="<f2").astype(np.float32)
                        vector/=np.linalg.norm(vector)
                if vector is None:
                    vector=self.encoder.encode(frames=[decode(data)] if data else [],text=text)[0]
                self.last_vector=vector
                self.last_key=key
            query_ms=tick(t)
            t=time.perf_counter()
            values=self.scores(self.last_vector)
            ids=self.ids
            order=np.argsort(-values[ids],kind="stable")
            self.ranked=list(zip(values[ids[order]].tolist(),map(candidates.__getitem__,order.tolist())))
            rank_ms=tick(t)
        self.last_search=dict(count=len(candidates),ms=tick(start),query_ms=query_ms,rank_ms=rank_ms,
                             filter_ms=filter_ms,formats=extensions)
        return self.page(offset)

    def resume_query(self, query):
        # Only retain the small query vector while a result set is visible.
        if not self.ranked or self.read_only:
            return None
        buf=self.last_vector.astype("<f4").tobytes()
        return dict(resume=base64.b64encode(buf).decode("ascii"),
                    extensions=query.get("extensions",()),lo=query.get("lo"),hi=query.get("hi"))

    def page(self,offset):
        if offset<0:
            raise ValueError("无效页码")
        if self.read_only:
            rows=[]
            for score,(vid,path,count,size,mtime) in self.ranked[offset:offset+PAGE]:
                p=Path(path)
                if not p.is_relative_to(self.root) or ".." in p.parts:
                    raise ValueError("索引路径超出目录")
                digest=self.db.execute("SELECT hex(sha) FROM vectors WHERE id=?",(vid,)).fetchone()
                if not digest:
                    continue
                rows.append(dict(path=p.relative_to(self.root).as_posix(),score=round(score,5),
                                 sha256=digest[0].lower(),copies=count,mtime=mtime//10**9))
            return dict(self.last_search,rows=rows,offset=offset,limit=PAGE)
        def tile(item):
            score,(_,path,count,size,mtime)=item
            p=Path(path)
            if not p.is_relative_to(self.root):
                raise ValueError("索引路径超出目录")
            try:
                thumb=preview(decode(read_image(p,(size,mtime))))
            except IMAGE_ERRORS:
                thumb=None
            return dict(path=path,name=p.name,copies=count,mtime=mtime//10**9,
                        score=round(score,5),thumb=thumb)
        rows=list(self.pool.map(tile,self.ranked[offset:offset+PAGE]))
        return dict(self.last_search,rows=rows,offset=offset,limit=PAGE)

    def zoom(self,path):
        p=Path(path)
        if not p.is_relative_to(self.root):
            raise ValueError("超出视觉库范围")
        row=self.db.execute("SELECT size,mtime FROM files WHERE path=?",(path,)).fetchone()
        if not row:
            raise ValueError("图片未收录")
        return preview(decode(read_image(p,row)),True)


def emit(**data):
    print(json.dumps(data,ensure_ascii=True,separators=(",",":"),allow_nan=False),flush=True)


class Commands:
    """Never leave a blocking CRT pipe read on a thread while loading Windows DLLs."""
    def __init__(self):
        self.fd=sys.stdin.fileno()
        self.pending=bytearray()
        if os.name=="nt":
            import ctypes,msvcrt
            handle=ctypes.c_void_p(msvcrt.get_osfhandle(self.fd))
            count=ctypes.c_ulong()
            peek=ctypes.windll.kernel32.PeekNamedPipe
            def available():
                if not peek(handle,None,0,None,ctypes.byref(count),None):
                    return -1
                return count.value
        else:
            import select
            def available():
                return 65536 if select.select([self.fd],[],[],0)[0] else 0
        self.available=available

    def get(self,wait):
        deadline=time.monotonic()+wait
        while b"\n" not in self.pending:
            size=self.available()
            if not size:
                if time.monotonic()>=deadline:
                    return None
                time.sleep(.015)
                continue
            data=os.read(self.fd,min(size,65536)) if size>0 else b""
            if not data:
                return {"action":"close"}
            self.pending.extend(data)
        line,_,self.pending=self.pending.partition(b"\n")
        return json.loads(line)


def serve():
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from visual_demand import OnDemand
    sys.path.pop(0)
    commands=Commands()
    job=gallery=encoder=None
    last=0
    background=False
    touched=time.monotonic()
    vision_blocked=False
    tier="Development"

    def complete(**message):
        # CPU allocators can hold several GiB even after gc.collect(). End
        # the process after the final reply, leaving pagination in the host.
        retire=bool(encoder and job is None and encoder.release_after_use())
        if retire:
            message.update(retired=True,idle=True,loaded=False,stage="index",device="CPU",
                           profile={},allocation_mib=0,busy=False,searching=False)
        emit(**message)
        return retire

    while True:
        now=time.monotonic()
        language_idle={"Lydian":900,"Ionian":30,"Dorian":15}.get(tier,LANGUAGE_IDLE_SECONDS)
        deadline=touched+language_idle
        vision=encoder is not None and encoder.stage in ("vision","standard")
        if vision and tier!="Lydian" and not vision_blocked and encoder.can_trim():
            deadline=min(deadline,encoder.last_visual+VISION_IDLE_SECONDS)
        if background and (vision or encoder is None or encoder.stage=="index"):
            deadline=now
        cmd=commands.get(0 if job else max(0,deadline-now))
        if cmd is None:
            if job is None:
                if vision and time.monotonic()<touched+language_idle:
                    try:
                        if encoder.trim():
                            continue
                    except (RuntimeError,ValueError,AttributeError,OSError):
                        pass
                    # CPU and non-BF16 CUDA cannot release only the vision weights.
                    # When the window is closed there is nothing left to serve:
                    # exit immediately instead of spinning until the language
                    # idle deadline.  Only a foreground window gets the longer
                    # grace period.
                    if background:
                        emit(idle=True)
                        break
                    vision_blocked=True
                    continue
                emit(idle=True)
                break
            try:
                stats=next(job)
                if stats.get("finished"):
                    job.close()
                    job=None
                    if complete(progress=stats,busy=False,phase="本次更新完成",info=gallery.info()):
                        break
                elif time.monotonic()-last>.25:
                    emit(progress=stats,phase="正在读取图片")
                    last=time.monotonic()
            except Exception as e:
                if job is not None:
                    job.close()
                job=None
                if complete(busy=False,error="索引中断，已保留完成的批次。"+str(e)[:250],info=gallery.info()):
                    break
            touched=time.monotonic()
            continue
        action=cmd["action"]
        try:
            if action=="close":
                break
            if action in ("foreground","background"):
                background=action=="background"
                if background and gallery:
                    gallery.clear_view()
                if not background:
                    vision_blocked=False
                continue
            if action=="pause":
                if job is not None:
                    job.close()
                    job=None
                    if complete(busy=False,phase="已暂停，可继续更新",info=gallery.info()):
                        break
                continue
            if action=="open":
                if job:
                    raise ValueError("请先暂停当前索引")
                if not encoder:
                    tier=cmd.get("tier","Development")
                    encoder=OnDemand(cmd["model"],emit,tier=tier)
                if gallery:
                    gallery.close()
                gallery=Gallery(cmd["db"],cmd["root"],encoder,read_only=cmd.get("read_only",False))
                emit(device="",loaded=True,stage="index",load_ms=0,info=gallery.info(),phase="索引就绪")
            elif action=="preload":
                if not job:
                    encoder.preload()
            elif action=="build":
                if job is None:
                    encoder.prepare_build()
                    profile=getattr(encoder,"profile",{}) or {}
                    gallery.set_threads(profile.get("threads",2 if tier=="Dorian" else 3))
                    job=gallery.build(encoder.batch if encoder.device=="cuda" else 1)
                    emit(phase="正在检查目录")
            elif action=="search":
                t=time.perf_counter()
                data=gallery.search(**cmd["query"])
                data["with_preview_ms"]=tick(t)
                data["stage"]=encoder.stage
                if complete(result=data,searching=False,resume=gallery.resume_query(cmd["query"])):
                    break
            elif action=="page":
                if not gallery.ranked and cmd.get("resume"):
                    result=gallery.search(**cmd["resume"],offset=cmd["offset"])
                else:
                    result=gallery.page(cmd["offset"])
                emit(result=result,searching=False)
            elif action=="zoom":
                emit(full=gallery.zoom(cmd["path"]),searching=False)
        except Exception as exc:
            if complete(error=str(exc)[:350],searching=False,busy=job is not None):
                break
            if action=="open":
                break
        finally:
            if action not in ("background","close"):
                touched=time.monotonic()
    if job:
        job.close()
    if gallery:
        gallery.close()


if __name__=="__main__":
    try:
        serve()
    except Exception as err:
        emit(error=str(err)[:350],busy=False,searching=False)
        raise SystemExit(1)
