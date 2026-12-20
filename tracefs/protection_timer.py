"""An opt-in local protection schedule bound to one running desktop session."""
import threading

from . import catalog, store
from .ops import OperationCancelled
from .protection import _directories, check_keep, protect_once


class ProtectionTimer:
    """Run immediately, then wait the chosen interval after each completed pass."""

    def __init__(self, repo, source, minutes, max_mib=64, keep=0):
        check_keep(keep)
        self._keep = keep
        if type(minutes) is not int or not 1 <= minutes <= 1440:
            raise ValueError("保护间隔应为 1 到 1440 之间的整数分钟")
        if type(max_mib) is not int or max_mib < 0:
            raise ValueError("单文件归档上限必须是非负整数（MiB）")
        self._repo, self._source = _directories(repo, source)
        self._db = self._repo / "catalog.sqlite3"
        if not self._db.is_file():
            raise ValueError("请先创建或打开已有的归档库")
        self._paths = self._identity()
        with catalog.catalog(self._repo) as db:
            self._library = catalog.library_id(db, self._repo)
        self._minutes, self._max_mib = minutes, max_mib
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False
        self._state = dict(active=False, busy=False, source=str(self._source),
                           repo=str(self._repo), minutes=minutes, max_mib=max_mib,
                           message="未启动", label="", error="", changed=False,
                           cycles=0, files=0, index_only=0, keep=keep, pruned=0)

    def binding(self):
        return {"paths": [list(pair) for pair in self._paths], "library": self._library}

    def _identity(self):
        paths = self._source, self._repo, self._db
        for path in paths:
            store.reject_links(path)
        return tuple(store.signature(p.stat())[:2] for p in paths)

    def _check_paths(self):
        if self._identity() != self._paths:
            raise ValueError("受保护目录或归档库已被替换，请重新选择")

    def start(self):
        with self._lock:
            if self._closed or self._state["active"]:
                raise ValueError("自动保护已关闭或正在运行")
            self._cancel.clear()
            self._state.update(active=True, busy=True, message="正在准备首次保护…",
                               label="", changed=False, error="", cycles=0, files=0, index_only=0)
            self._thread = threading.Thread(target=self._run, name="tracefs-protection", daemon=True)
            self._thread.start()
            return self._state.copy()

    def status(self):
        with self._lock:
            return self._state.copy()

    def stop(self):
        with self._lock:
            self._cancel.set()
            if self._state["active"]:
                self._state["message"] = "正在停止自动保护…"
            return self._state.copy()

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            worker = self._thread
        if worker is not None and worker is not threading.current_thread():
            worker.join()

    def _progress(self, stage, message, done=0, total=0):
        # Recheck the pinned filesystem identities before reading any files
        # and again inside the snapshot transaction before commit.
        if stage == "compare" or (stage == "scan" and not done):
            self._check_paths()
        with self._lock:
            if not self._cancel.is_set():
                self._state["message"] = message

    def _run(self):
        error = ""
        try:
            while not self._cancel.is_set():
                with self._lock:
                    self._state.update(busy=True, message="正在核对受保护目录和归档库…")
                self._check_paths()
                _directories(self._repo, self._source)
                with catalog.catalog(self._repo) as db:
                    if catalog.library_id(db, self._repo) != self._library:
                        raise ValueError("归档库标识已变化，请重新选择")
                result = protect_once(self._repo, self._source, max_mib=self._max_mib,
                                      progress=self._progress, cancel=self._cancel, keep=self._keep)
                summary = "已创建保护快照" if result["changed"] else "文件未变化"
                with self._lock:
                    self._state.update(
                        busy=False, cycles=self._state["cycles"] + 1, label=result["label"],
                        changed=result["changed"], files=result["files"],
                        index_only=result["index_only"], pruned=self._state["pruned"]+result.get("pruned", 0),
                        message=f"{summary}，{self._minutes} 分钟后再次检查")
                if self._cancel.wait(self._minutes * 60):
                    break
        except OperationCancelled:
            pass
        except Exception as exc:
            error = str(exc)[:500] or type(exc).__name__
        finally:
            with self._lock:
                self._state.update(active=False, busy=False, error=error,
                                   message="自动保护遇到错误，已停止" if error else "已停止自动保护")
