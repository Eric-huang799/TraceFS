"""A disposable, per-library SQLite sidecar with exact cosine retrieval."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import fsum, hypot, isfinite
import json
import sqlite3
import struct
from typing import Protocol

from .. import store
from .provider import ModelKey


def unit(vector, width):
    if len(vector)!=width or not all(isfinite(x) for x in vector):
        raise ValueError("无效的向量维度或数值")
    norm=hypot(*vector)
    if not isfinite(norm) or not norm:
        raise ValueError("无法归一化向量")
    return tuple(x/norm for x in vector)


@dataclass(frozen=True)
class Space:
    library: str
    model: ModelKey

    @property
    def key(self):
        return sha256(json.dumps(asdict(self),sort_keys=True).encode()).hexdigest()


class SemanticIndex(Protocol):
    def items(self,space,allowed): ...
    def save(self,space,digest,caption,vector,taken_on): ...
    def clear(self): ...


class SQLiteIndex:
    def __init__(self,repo):
        self.path=repo/"semantic.sqlite3"

    @contextmanager
    def db(self,create=False):
        store.reject_links(self.path)
        if not create and not self.path.exists():
            yield None
            return
        con=sqlite3.connect(self.path)
        try:
            with con:
                if create:
                    con.execute("""CREATE TABLE IF NOT EXISTS embeddings (
                      space TEXT, digest TEXT, description TEXT NOT NULL, vector BLOB NOT NULL,
                      taken_on TEXT, PRIMARY KEY(space,digest))""")
                yield con
        finally:
            con.close()

    def keys(self,space,allowed):
        with self.db() as db:
            if db is None:
                return set()
            return {d for (d,) in db.execute(
                "SELECT digest FROM embeddings WHERE space=? AND length(vector)=?",
                (space.key,space.model.dimension*4)) if d in allowed}

    def items(self,space,allowed):
        with self.db() as db:
            if db is None:
                return
            for digest,caption,blob,taken in db.execute(
                    "SELECT digest,description,vector,taken_on FROM embeddings WHERE space=?", (space.key,)):
                if digest in allowed and len(blob)==space.model.dimension*4:
                    yield digest,caption,blob,taken

    def save(self,space,digest,caption,vector,taken_on):
        vector=unit(vector,space.model.dimension)
        with self.db(True) as db:
            db.execute("INSERT OR REPLACE INTO embeddings VALUES(?,?,?,?,?)",
                       (space.key,digest,caption,struct.pack(f"<{len(vector)}f",*vector),taken_on))

    def clear(self):
        with self.db() as db:
            if db is not None:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("DELETE FROM embeddings")


def similarity(blob,query):
    values=struct.unpack(f"<{len(query)}f",blob)
    score=fsum(x*y for x,y in zip(values,query,strict=True))
    if not isfinite(score):
        raise ValueError("索引数据不可用，请清除后重建")
    return min(1.0,max(-1.0,score))
