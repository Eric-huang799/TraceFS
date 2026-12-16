"""Rank with archived MATLAB hints. A script mentioning a file is not run evidence."""
from collections import Counter, defaultdict
from math import log
from pathlib import PurePosixPath
import hashlib
import re
from .. import store

_TOKENS=re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+",re.I)
_SAVE=re.compile(r"\b(?:saveas|exportgraphics|print|imwrite)\s*\([^\n;]*?['\"]([^'\"]+\.(?:png|gif|jpe?g|webp))['\"]",re.I)


def hints(repo,digest):
    path=store.object_path(repo,digest)
    try:
        store.reject_links(path)
        with path.open("rb") as stream:
            data=stream.read(256*1024+1)
        if len(data)>256*1024 or hashlib.sha256(data).hexdigest()!=digest:
            return None
    except (OSError,ValueError):
        return None
    return parse_script(data)


def parse_script(data):
    try:
        text=data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text=data.decode("gb18030",errors="replace")
    title=next((s.strip().lstrip("% ").strip()[:150] for s in text.splitlines()[:12]
                if s.lstrip().startswith("%") and s.strip().strip("% ")), "")
    body="\n".join(s for s in text.splitlines() if not s.lstrip().startswith("%"))
    return title,set(_SAVE.findall(body))


def context(db,repo,groups):
    folders={(v["snapshot"],str(PurePosixPath(v["path"]).parent)) for group in groups.values() for v in group}
    scripts=defaultdict(list)
    cache={}
    for sid,name,digest in db.execute("""SELECT v.snapshot,v.path,v.sha256 FROM versions v
          JOIN contents c USING(sha256) WHERE v.extension='m' AND c.archived=1 AND c.size<=262144"""):
        path=PurePosixPath(name)
        key=sid,str(path.parent)
        if key not in folders:
            continue
        if digest not in cache:
            cache[digest]=hints(repo,digest)
        if cache[digest]:
            title,outputs=cache[digest]
            scripts[key].append((path,title,outputs))
    return scripts


def match(scripts,item):
    path=PurePosixPath(item["path"])
    tokens=_TOKENS.findall(path.stem.casefold())
    best=(0,"")
    for source,title,names in scripts.get((item["snapshot"],str(path.parent)),()):
        parts=_TOKENS.findall(source.stem.casefold())
        common=0
        for left,right in zip(tokens,parts):
            if left!=right:
                break
            common+=1
        listed=path.name in names
        related=common>=2 or (common==1 and len(tokens[0])>=3 and tokens[0] not in {"plot","main","test","fig","image"})
        if listed or related:
            why="脚本提及" if listed else "文件名前缀相近"
            best=max(best,(int(listed)*2+int(related),f"MATLAB · {why} · {source.name} · {title}".rstrip(" ·")))
    return best[1]


def rerank(query,terms,hits):
    keys=terms|set(re.findall(r"[a-z][a-z0-9]{1,}",query.casefold()))
    if not keys or not hits:
        return
    counts=Counter()
    matches=[]
    for hit in hits:
        group=[]
        for v in hit["versions"]:
            path=v["path"].casefold()
            name=path+" "+("结果图" if re.search(r"\bresults?\b",path.replace("_"," ")) else "")
            text=name+" "+v["clue"].casefold()
            group.append(({t for t in keys if t in text},{t for t in keys if t in name}))
        # Compute document frequency once per distinct image and only in the visible scope.
        counts.update(set().union(*(m for m,_ in group)))
        matches.append(group)
    weights={t:log((len(hits)+1)/(n+0.5)) for t,n in counts.items()}
    scale=sum(weights.values())
    if not scale:
        return
    for hit,group in zip(hits,matches,strict=True):
        hit["rank_score"]+=max((0.60*sum(weights[t] for t in m)+0.16*sum(weights[t] for t in f))/scale
                               for m,f in group)
