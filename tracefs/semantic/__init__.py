"""Explicit local image search. No model import, requests or writes on ordinary searches."""
from collections import defaultdict
from datetime import date, datetime
import hashlib
from pathlib import Path

from .. import catalog, search, store
from ..picture_formats import EXTENSIONS, picture_filter
from .provider import EmbeddingProvider, ModelKey, SemanticUnavailable
from .native import NativeProvider
from .index import SemanticIndex, Space, SQLiteIndex, unit, similarity
from .metadata import taken_date
from . import project, ranking


def eligible(db,expression="",label=None,latest=False,environment=None,extensions=EXTENSIONS):
    predicates,params=search.filters(expression)
    if latest:
        predicates.append(search.LATEST)
    for column,value in (("s.label",label),("s.environment",environment)):
        if value is not None:
            predicates.append(column+"=?")
            params.append(value)
    predicates.append("v.extension IN ("+",".join("?" for _ in extensions)+")")
    params.extend(extensions)
    db.create_function("fold_path",1,lambda s:s.casefold(),deterministic=True)
    timed=db.execute("SELECT 1 FROM sqlite_master WHERE name='version_times' AND type='table'").fetchone()
    stamp="t.mtime_ns" if timed else "NULL"
    join="LEFT JOIN version_times t ON t.snapshot=v.snapshot AND t.path=v.path" if timed else ""
    sql=f"""SELECT s.id AS snapshot,s.label,s.environment,s.root,s.created,v.path,v.sha256,c.size,c.archived,
           {stamp} AS mtime_ns
           FROM versions v JOIN snapshots s ON s.id=v.snapshot JOIN contents c ON c.sha256=v.sha256
           {join}
           WHERE """+" AND ".join(predicates)+" ORDER BY v.snapshot DESC,v.path"
    return db.execute(sql,params)


def outputs(db):
    result=defaultdict(list)
    obs=db.execute("SELECT 1 FROM sqlite_master WHERE name='observations'").fetchone()
    for r in db.execute("SELECT r.id, r.environment,r.run, f.snapshot,f.path,"+
                        ("o.finished" if obs else "NULL")+" AS finished FROM runs r JOIN run_files f ON f.run_id=r.id "+
                        (" LEFT JOIN observations o ON o.run_id=r.id " if obs else "")+
                        " WHERE r.status='success' AND f.role='output' ORDER BY r.id"):
        result[r["snapshot"],r["path"]].append(dict(id=r["id"],environment=r["environment"],
                                                   run=r["run"],finished=r["finished"]))
    return result


def local_day(stamp):
    return datetime.fromisoformat(stamp).astimezone().date().isoformat()


class LocalSearch:
    def __init__(self,repo,provider:EmbeddingProvider=None,index:SemanticIndex=None):
        self.repo=Path(repo)
        self.index=index or SQLiteIndex(self.repo)
        self.provider=provider or NativeProvider()
        with catalog.catalog(self.repo) as db:
            self.space=Space(catalog.library_id(db,self.repo),self.provider.key)

    def groups(self,expression="",label=None,latest=False,environment=None,with_runs=True,extensions=EXTENSIONS):
        groups=defaultdict(list)
        with catalog.catalog(self.repo) as db:
            db.execute("BEGIN")
            if self.space.library!=catalog.library_id(db,self.repo):
                raise ValueError("库已变化，请重新打开")
            associations=outputs(db) if with_runs else {}
            for row in eligible(db,expression,label,latest,environment,extensions):
                key=row["snapshot"],row["path"]
                groups[row["sha256"]].append(dict(row,runs=associations.get(key,[])))
            if with_runs:
                scripts=project.context(db,self.repo,groups)
                for versions in groups.values():
                    for item in versions:
                        item["clue"]=project.match(scripts,item)
        return groups

    def build(self,limit=32,label=None,skip=(),scan_only=False):
        from ..workbench import dimensions
        if type(limit)!=int or not 1<=limit<=1000:
            raise ValueError("建库批量范围为 1 至 1000")
        groups=self.groups(label=label,with_runs=False)
        done=(self.index.keys(self.space,groups) if hasattr(self.index,"keys")
              else {d for d,*_ in self.index.items(self.space,groups)})
        skipped=encoded=0
        failures=[]
        ignored=set(skip)
        for digest,versions in groups.items():
            if digest in done:
                continue
            item=versions[0]
            if not item["archived"] or not 0<item["size"]<=4*store.BLOCK:
                skipped+=1
                continue
            if scan_only or digest in ignored or encoded+len(failures)>=limit:
                continue
            try:
                obj=store.object_path(self.repo,digest)
                store.reject_links(obj)
                with obj.open("rb") as f:
                    data=f.read(4*store.BLOCK+1)
                if len(data)!=item["size"] or hashlib.sha256(data).hexdigest()!=digest:
                    raise ValueError("归档字节与摘要不符")
                mime,w,h=dimensions(data)
                if not mime or not (0<w<=4096 and 0<h<=4096):
                    raise ValueError("不支持的图片格式或尺寸")
                caption,vector=self.provider.encode_image(data)
                self.index.save(self.space,digest,caption,vector,taken_date(data))
                encoded+=1
            except SemanticUnavailable:
                raise
            except (ValueError,OSError) as exc:
                failures.append(dict(sha256=digest,error=str(exc)))
        ready=len(done)+encoded
        return dict(versions=sum(map(len,groups.values())),unique=len(groups),ready=ready,
                    encoded=encoded,skipped=skipped,failed=len(failures),errors=failures,
                    remaining=max(0,len(groups)-ready-skipped-len(failures)-len(ignored)),
                    model=self.space.model.model_id)

    def clear(self):
        self.index.clear()

    def query(self,text,expression="",label=None,environment=None,latest=False,
              time_field="modified_on",start=None,end=None,strict=False,limit=10,offset=0,extension=""):
        if (not text.strip() and not extension) or len(text)>1000 or type(limit)!=int or not 1<=limit<=100 or type(offset)!=int or offset<0:
            raise ValueError("请填写不超过 1000 字的描述，每页 1 至 100 项")
        if time_field not in ("modified_on","taken_on","run_on","snapshot_on"):
            raise ValueError("无效时间类型")
        start=date.fromisoformat(start).isoformat() if start else None
        end=date.fromisoformat(end).isoformat() if end else None
        if start and end and start>end:
            raise ValueError("起始日期晚于结束日期")
        extensions,text=picture_filter(text,extension)
        groups=self.groups(expression,label,latest,environment,extensions=extensions)
        terms=ranking.query_terms(text)
        vector=None
        ranked=[]
        indexed=0
        unknown=0
        for digest,caption,blob,taken in self.index.items(self.space,groups):
            indexed+=1
            versions=[]
            runs={}
            preferred=False
            for item in groups[digest]:
                ns=item.pop("mtime_ns")
                modified=date.fromtimestamp(ns//1_000_000_000).isoformat() if ns is not None else None
                times={"modified_on":[modified],"taken_on":[taken],"snapshot_on":[local_day(item["created"])],
                       "run_on":[local_day(r["finished"]) for r in item["runs"] if r["finished"]]}[time_field]
                dates=[t for t in times if t]
                if (start or end) and not dates:
                    unknown+=1
                fits=any((not start or t>=start) and (not end or t<=end) for t in dates)
                if (start or end) and strict and not fits:
                    continue
                preferred|=bool((start or end) and fits)
                for run in item["runs"]:
                    runs[run["id"]]=run
                versions.append(dict(item,dates=dates,modified_on=modified))
            if not versions:
                continue
            if text and vector is None:
                vector=unit(self.provider.encode_text(text),self.space.model.dimension)
            score=similarity(blob,vector) if text else 0.0
            ranked.append(dict(sha256=digest,caption=caption,versions=versions,runs=list(runs.values()),
                               similarity=score,rank_score=ranking.score(score,terms,caption,preferred and not strict),
                               match_kind="semantic_candidate" if text else "extension",taken_on=taken))
        project.rerank(text,terms,ranked)
        ranked.sort(key=lambda x:(-x["rank_score"],x["sha256"]))
        status="ok" if ranked else ("index_not_ready" if groups and not indexed else "no_match")
        return dict(hits=ranked[offset:offset+limit],total=len(ranked),unique=len(groups),
                    ready=indexed,status=status,offset=offset,model=self.space.model.model_id,
                    unknown_dates=unknown,time_field=time_field,formats=extensions if extensions!=EXTENSIONS else ())


def dispatch(repo,action,provider=None,**args):
    if action=="clear":
        SQLiteIndex(repo).clear()
        return dict(status="cleared")
    engine=None
    try:
        engine=LocalSearch(repo,provider)
        if action=="build":
            return engine.build(**args)
        if action=="status":
            return engine.build(scan_only=True,**args)
        if action=="query":
            return engine.query(**args)
        raise ValueError("不支持的语义操作")
    except SemanticUnavailable as exc:
        return dict(status="semantic_unavailable",error=str(exc))
    finally:
        if engine and provider is None:
            engine.provider.close()
