"""Scoped queries and explicitly authorized snapshot creation for the Agent."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time

from . import bundled, record, search, store
from .disk import DiskIndex
from .visual import VisualSession, local

CHARACTER_LIMIT = 24000
QUERY_TIMEOUT = 50


def directory(value: str | Path) -> Path:
    path = local(value)
    if not path.is_dir():
        raise ValueError("请在启动参数中指定已有的本机目录")
    return path.resolve(strict=True)


def relative_path(root: Path, value: str) -> str:
    p = Path(value)
    if p.anchor or ".." in p.parts or ":" in value or p.is_reserved():
        raise ValueError("请使用授权图库内的相对路径")
    path = local(root / p)
    if not path.is_file() or not path.resolve(strict=True).is_relative_to(root):
        raise ValueError("授权图库中找不到该参考图")
    return str(path)


def page(items: list, total: int, offset: int) -> dict:
    while items and len(json.dumps(items, ensure_ascii=False)) > CHARACTER_LIMIT:
        items.pop()
    if not items and offset < total:
        raise ValueError("单条记录过长或索引已变更，请缩小查询范围")
    end = offset + len(items)
    return {"total": total, "offset": offset, "items": items,
            "next_offset": end if end < total else None}


class AgentScope:
    def __init__(self, *, folder=None, gallery=None, repo=None, home=None,
                 allow_snapshot=False):
        if not (folder or gallery or repo):
            raise ValueError("至少需要指定 --folder、--gallery 或 --repo 中的一项")
        self.folder = directory(folder) if folder else None
        self.gallery = directory(gallery) if gallery else None
        self.repo = directory(repo) if repo else None
        self.home = home or bundled.profile()
        if self.repo and not (self.repo / "catalog.sqlite3").is_file():
            raise ValueError("--repo 需要指向包含 catalog.sqlite3 的归档库")
        self.allow_snapshot = bool(allow_snapshot)
        if self.allow_snapshot and not (self.folder and self.repo):
            raise ValueError("允许建立快照需要同时授权 --folder 和 --repo")
        self.temp = self.disk = self.visual = None
        self._disk_lock = threading.Lock()
        self._visual_lock = threading.Lock()

    def close(self):
        with self._disk_lock, self._visual_lock:
            if self.visual:
                self.visual.close()
            if self.disk:
                self.disk.close()
            if self.temp:
                self.temp.cleanup()
            self.visual = self.disk = self.temp = None

    def files(self, query: str, offset: int, limit: int) -> dict:
        if not self.folder:
            raise ValueError("未授权文件搜索")
        directory(self.folder)
        if not self.disk:
            temporary = tempfile.TemporaryDirectory(prefix="tracefs-agent-")
            try:
                disk = DiskIndex(Path(temporary.name), [self.folder])
            except Exception:
                temporary.cleanup()
                raise
            self.temp, self.disk = temporary, disk
        until = time.monotonic() + 8
        while not self.disk.status()["ready"] and time.monotonic() < until:
            time.sleep(.08)
        data = self.disk.query(query, offset=offset, limit=limit)
        rows = []
        for row in data["rows"]:
            path = Path(row["path"]).relative_to(self.folder)
            if ".." in path.parts:
                raise ValueError("索引路径异常，请重新启动")
            rows.append(dict(path=path.as_posix(), size=row["size"],
                             mtime=row["mtime"], folder=row["folder"]))
        return dict(page(rows, data["total"], offset), complete=bool(data["ready"]))

    def images(self, query: str, reference: str, offset: int) -> dict:
        if not self.gallery:
            raise ValueError("未授权图库")
        directory(self.gallery)
        ref = relative_path(self.gallery, reference) if reference else ""
        if not self.visual:
            self.visual = VisualSession(self.home, gallery=self.gallery)
        session = self.visual
        if not session.db_path().is_file():
            raise ValueError("请先在桌面版中为授权图库建立视觉索引")
        until = time.monotonic() + 180
        while True:
            state = session.status()
            if state["available"]:
                break
            if state["verify_error"] and not state["verifying"]:
                raise ValueError("视觉运行环境未通过验证：" + state["verify_error"])
            if time.monotonic() >= until:
                session.close()
                if self.visual is session:
                    self.visual = None
                raise ValueError("视觉运行环境验证超时，请检查本机模型配置")
            time.sleep(.1)
        session.dispatch("search", text=query, reference=ref, offset=offset)
        until = time.monotonic() + 180
        while (state := session.status())["searching"]:
            if time.monotonic() >= until:
                session.close()
                if self.visual is session:
                    self.visual = None
                raise ValueError("视觉搜索超时，请检查本机模型配置")
            time.sleep(.05)
        result = session.dispatch("result")
        if state["error"] or result is None:
            raise ValueError("视觉搜索失败，请检查本机索引、模型和参考图")
        return dict(page(result["rows"], result["count"], offset),
                    complete=bool(state["info"].get("completed")))

    @contextmanager
    def catalog(self, query_timeout=0):
        if not self.repo:
            raise ValueError("未授权归档库")
        file = self.repo / "catalog.sqlite3"
        for suffix in ("", "-shm", "-wal", "-journal"):
            store.reject_links(Path(str(file) + suffix))
        db = sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=3)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if query_timeout:
                deadline = time.monotonic() + query_timeout
                db.set_progress_handler(
                    lambda: 1 if time.monotonic() >= deadline else 0, 10000)
            yield db
        finally:
            db.close()

    def snapshot(self, label="", best_effort=True, progress=None, cancel=None) -> dict:
        if not self.allow_snapshot:
            raise ValueError("未授权建立快照")
        if not (self.folder and self.repo):
            raise ValueError("建立快照需要同时授权 --folder 和 --repo")
        from .snapshot_service import create_snapshot
        result = create_snapshot(self.folder, self.repo, label, home=self.home,
                                 best_effort=best_effort, progress=progress, cancel=cancel)
        for key in ("root", "source", "repo"):
            result.pop(key, None)
        return result

    def archive(self, query: str, latest: bool, offset: int, limit: int) -> dict:
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            total = search.search(db, query, latest=latest, count=True)["count"]
            rows = search.search(db, query, latest=latest, limit=limit, offset=offset)["candidates"]
        for row in rows:
            row.pop("root", None)
        return page(rows, total, offset)

    def origins(self, sha256: str, offset: int, limit: int) -> dict:
        if not store.SHA.fullmatch(sha256):
            raise ValueError("请提供完整 SHA-256")
        digest = sha256.lower()
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            runs = record.sources(db, digest)
            rows = [dict(r) for r in db.execute(
                "SELECT s.label, s.environment, v.path FROM versions v "
                "JOIN snapshots s ON v.snapshot=s.id WHERE v.sha256=? ORDER BY s.id,v.path",
                (digest,))]
        entries = [dict(kind="version", **r) for r in rows]
        for r in runs:
            r.pop("root", None)
            entries.append(dict(kind="run", **r))
        return dict(page(entries[offset:offset+limit], len(entries), offset),
                    sha256=digest, versions=len(rows), successful_runs=len(runs))

    def invoke(self, operation, **kwargs):
        name = getattr(operation, "__name__", "")
        lock = (self._disk_lock if name == "files"
                else self._visual_lock if name == "images" else None)
        if lock is None:
            return operation(**kwargs)
        with lock:
            return operation(**kwargs)
