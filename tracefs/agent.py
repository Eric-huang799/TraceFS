"""Scoped queries and explicitly authorized snapshot creation for the Agent."""
from contextlib import contextmanager
import json
from pathlib import Path, PureWindowsPath
import sqlite3
import tempfile
import threading
import time

from . import bundled, edition, history, lineage, record, search, store
from .disk import DiskIndex
from .version import VERSION
from .visual import VisualSession, local

CHARACTER_LIMIT = 24000
QUERY_TIMEOUT = 50
ARCHIVE_TOOLS = ("tracefs_search_archive", "tracefs_trace_output", "tracefs_compare_snapshots",
                 "tracefs_file_history", "tracefs_get_lineage")


def edition_info(scope=None) -> dict:
    """Describe the installed policy and the granted subset without exposing machine paths."""
    policy = edition.current()
    if scope is not None:
        scope.check_access()
    names = ["tracefs_find_files", *ARCHIVE_TOOLS, "tracefs_snapshot_create"]
    if policy["visual"]:
        names.append("tracefs_search_images")
    granted = []
    if scope is not None:
        if scope.folder:
            granted.append("tracefs_find_files")
        if scope.repo:
            granted.extend(ARCHIVE_TOOLS)
        if scope.allow_snapshot:
            granted.append("tracefs_snapshot_create")
        if scope.gallery and policy["visual"]:
            granted.append("tracefs_search_images")
    download = policy["qwen_download"] and policy["tier"] in ("Lydian", "Ionian")
    fields = ("edition", "tier", "recommended", "agent", "visual", "reason")
    return dict({key: policy[key] for key in fields}, version=VERSION, qwen_download=download,
                available_tools=names, tools=granted,
                access="none" if scope is None else "managed" if scope.managed else "explicit")


def wait_visual(session):
    """Wait only for offline verification. No search or index request installs a model."""
    until = time.monotonic() + 180
    while True:
        state = session.status()
        if state["available"]:
            return
        if state.get("missing") in ("both", "python", "model"):
            raise ValueError("缺少本地视觉运行环境或模型，请检查已有配置")
        if state["verify_error"] and not state["verifying"]:
            raise ValueError("视觉运行环境未通过验证，请检查本机配置")
        if time.monotonic() >= until:
            raise ValueError("视觉运行环境验证超时，请检查本机模型配置")
        time.sleep(.1)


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


def _audit_limit(limit):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("每页应为 1 到 50 项")


def _audit_identifier(text, *, path=False):
    if (not isinstance(text, str) or not text.strip() or "\x00" in text
            or PureWindowsPath(text.strip()).anchor
            or (path and ".." in PureWindowsPath(text).parts)):
        raise ValueError("请使用有效的归档标识或相对路径")


def _audit_page(data, rows, fields):
    """Expose only selected metadata and re-page after enforcing the payload cap."""
    items = []
    for row in rows:
        item = {field: row[field] for field in fields}
        for field, value in item.items():
            if field in ("path", "old_path", "source_path", "target_path") and value:
                _audit_identifier(value, path=True)
            if field in ("label", "run", "environment"):
                _audit_identifier(value)
        items.append(item)
    return page(items, data["total"], data["offset"])


class AgentScope:
    def __init__(self, *, folder=None, gallery=None, repo=None, home=None,
                 allow_snapshot=False, managed=None):
        self.home = Path(home) if home is not None else bundled.profile()
        self.managed = managed
        if managed is not None:
            from .mcp_setup import managed_scopes
            if any(arg is not None for arg in (folder, gallery, repo)) or allow_snapshot:
                raise ValueError("受管模式不允许同时指定目录或快照参数")
            consent = managed_scopes(self.home, managed)
            folder, gallery, repo = (consent.get(k) for k in ("folder", "gallery", "repo"))
            allow_snapshot = consent["allow_snapshot"]
        if not (folder or gallery or repo):
            raise ValueError("至少需要指定 --folder、--gallery 或 --repo 中的一项")
        self.folder = directory(folder) if folder else None
        self.gallery = directory(gallery) if gallery else None
        self.repo = directory(repo) if repo else None
        if self.repo and not (self.repo / "catalog.sqlite3").is_file():
            raise ValueError("--repo 需要指向包含 catalog.sqlite3 的归档库")
        self.allow_snapshot = bool(allow_snapshot)
        if self.allow_snapshot and not (self.folder and self.repo):
            raise ValueError("允许建立快照需要同时授权 --folder 和 --repo")
        self.temp = self.disk = self.visual = None
        self._disk_lock = threading.Lock()
        self._visual_lock = threading.Lock()
        self._revoked = threading.Event()

    def check_access(self, *, snapshot=False):
        """Resolve managed permissions at use time, including long-lived stdio sessions."""
        if self.managed is None:
            return
        from .mcp_setup import DENIED, SCOPE_KEYS, managed_scopes
        if self._revoked.is_set():
            raise ValueError(DENIED)
        try:
            current = managed_scopes(self.home, self.managed)
            for key in SCOPE_KEYS:
                expected = getattr(self, key)
                if current.get(key) != (str(expected) if expected else None):
                    raise ValueError(DENIED)
                if expected:
                    store.reject_links(expected)
        except (ValueError, OSError):
            self._revoked.set()
            raise ValueError(DENIED) from None
        if snapshot and not current["allow_snapshot"]:
            raise ValueError("建立快照的授权已撤销")

    def close(self):
        with self._disk_lock, self._visual_lock:
            if self.visual:
                self.visual.close()
            if self.disk:
                self.disk.close()
            if self.temp:
                self.temp.cleanup()
            self.visual = self.disk = self.temp = None

    def files(self, query: str, offset: int, limit: int, *, wait_seconds=8) -> dict:
        self.check_access()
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
        until = time.monotonic() + wait_seconds
        while not self.disk.status()["ready"] and time.monotonic() < until:
            time.sleep(.08)
        data = self.disk.query(query, offset=offset, limit=limit)
        rows = []
        for row in data["rows"]:
            path = Path(row["path"])
            if not path.is_relative_to(self.folder) or ".." in path.parts:
                raise ValueError("索引路径异常，请重新启动")
            path = path.relative_to(self.folder)
            rows.append(dict(path=path.as_posix(), size=row["size"],
                             mtime=row["mtime"], folder=row["folder"]))
        return dict(page(rows, data["total"], offset), complete=bool(data["ready"]))

    def images(self, query: str, reference: str, offset: int) -> dict:
        self.check_access()
        if not self.gallery:
            raise ValueError("未授权图库")
        edition.require_visual()
        directory(self.gallery)
        ref = relative_path(self.gallery, reference) if reference else ""
        if not self.visual:
            self.visual = VisualSession(self.home, gallery=self.gallery)
        session = self.visual
        release = edition.current()["tier"] == "Dorian"
        try:
            if not session.db_path().is_file():
                raise ValueError("请先在本机通过 CLI index-images 或桌面版为授权图库建立视觉索引")
            wait_visual(session)
            session.dispatch("search", text=query, reference=ref, offset=offset)
            until = time.monotonic() + 180
            while (state := session.status())["searching"]:
                if time.monotonic() >= until:
                    release = True
                    raise ValueError("视觉搜索超时，请检查本机模型配置")
                time.sleep(.05)
            result = session.dispatch("result")
            if state["error"] or result is None:
                raise ValueError("视觉搜索失败，请检查本机索引、模型和参考图")
            data = {"total": result["count"], "offset": offset}
            data = _audit_page(data, result["rows"], ("path", "score", "sha256", "copies", "mtime"))
            return dict(data, complete=bool(state["info"].get("completed")))
        finally:
            if release:
                session.close()
                if self.visual is session:
                    self.visual = None

    @contextmanager
    def catalog(self, query_timeout=0):
        self.check_access()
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
        self.check_access(snapshot=True)
        if not self.allow_snapshot:
            raise ValueError("未授权建立快照")
        if not (self.folder and self.repo):
            raise ValueError("建立快照需要同时授权 --folder 和 --repo")
        if label:
            _audit_identifier(label)
        if len(label) > 64:
            raise ValueError("快照名称不能超过 64 字")
        directory(self.folder)
        directory(self.repo)
        from .snapshot_service import create_snapshot
        result = create_snapshot(self.folder, self.repo, label, home=self.home,
                                 best_effort=best_effort, progress=progress, cancel=cancel)
        for key in ("root", "source", "repo"):
            result.pop(key, None)
        # System error strings in the full local log can contain absolute paths.
        samples = []
        for row in result.get("skipped_sample", []):
            try:
                _audit_identifier(row["path"], path=True)
            except ValueError:
                continue
            samples.append(dict(path=row["path"], reason="未归档，请在本机查看跳过原因"))
        result["skipped_sample"] = samples
        return result

    def archive(self, query: str, latest: bool, offset: int, limit: int) -> dict:
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            total = search.search(db, query, latest=latest, count=True, relative_only=True)["count"]
            rows = search.search(db, query, latest=latest, limit=limit,
                                 offset=offset, relative_only=True)["candidates"]
        return _audit_page({"total": total, "offset": offset}, rows,
                           ("label", "environment", "path", "sha256"))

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
        entries = []
        for index in range(offset, min(len(rows) + len(runs), offset + limit)):
            if index < len(rows):
                entry = dict(kind="version", **rows[index])
                _audit_identifier(entry["path"], path=True)
            else:
                entry = dict(kind="run", **runs[index - len(rows)])
                entry.pop("root", None)
                _audit_identifier(entry["run"])
                for file in entry["files"]:
                    _audit_identifier(file["path"], path=True)
                for path in entry.get("changes", {}):
                    _audit_identifier(path, path=True)
            _audit_identifier(entry["label"])
            _audit_identifier(entry["environment"])
            entries.append(entry)
        return dict(page(entries, len(rows) + len(runs), offset),
                    sha256=digest, versions=len(rows), successful_runs=len(runs))

    def compare_snapshots(self, before, after, kind="", limit=12, offset=0) -> dict:
        _audit_limit(limit)
        _audit_identifier(before)
        _audit_identifier(after)
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            data = history.compare_snapshots(db, before, after, kind=kind,
                                             limit=limit, offset=offset)
        result = _audit_page(data, data["rows"], (
            "kind", "path", "old_path", "before_sha256", "after_sha256"))
        for key in ("before", "after", "summary", "same_source", "complete",
                    "before_skipped", "after_skipped", "uncertain", "warnings"):
            result[key] = data[key]
        return result

    def file_history(self, label, path, limit=12, offset=0) -> dict:
        _audit_limit(limit)
        _audit_identifier(label)
        _audit_identifier(path, path=True)
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            data = history.file_history(db, label, path, limit=limit, offset=offset)
        result = _audit_page(data, data["rows"], (
            "label", "path", "created", "size", "sha256", "archived"))
        return dict(result, label=label, path=data["path"])

    def get_lineage(self, sha256, direction="upstream", limit=12, offset=0) -> dict:
        _audit_limit(limit)
        with self.catalog(query_timeout=QUERY_TIMEOUT) as db:
            data = lineage.neighbors(db, sha256, direction, limit=limit, offset=offset)
        result = _audit_page(data, data["items"], (
            "source", "target", "source_role", "source_path", "target_path",
            "run", "environment", "label", "evidence"))
        return dict(result, sha256=data["sha256"], direction=direction)

    def invoke(self, operation, **kwargs):
        name = getattr(operation, "__name__", "")
        lock = (self._disk_lock if name == "files"
                else self._visual_lock if name == "images" else None)
        if lock is None:
            result = operation(**kwargs)
        else:
            with lock:
                result = operation(**kwargs)
        if name != "snapshot":
            # A read queued before revocation must not disclose results afterwards.
            self.check_access()
        return result
