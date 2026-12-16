"""Observe declared files around a Python task. No implicit script execution on scan."""
from contextlib import contextmanager
from datetime import datetime, timezone
import subprocess
import sys
import tempfile

from . import catalog, collect, store
from .record import log
from .restore import validate_paths


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def declaration(run, script, inputs, configs, outputs, *, linux=False):
    def norm(name):
        return str(name) if linux else str(name).replace("\\", "/")
    roles = dict(script=norm(script), inputs=list(map(norm, inputs)),
                 configs=list(map(norm, configs)), outputs=list(map(norm, outputs)))
    if not run.strip() or not roles["outputs"]:
        raise ValueError("请指定运行编号和至少一项预期输出")
    names = [roles["script"], *roles["inputs"], *roles["configs"], *roles["outputs"]]
    if linux:
        if len(set(names)) != len(names):
            raise ValueError("同一路径不能重复登记")
        for name in names:
            if any(p in ("", ".", "..") for p in name.split("/")):
                raise ValueError(f"需要 Linux 相对路径 {name}")
    else:
        validate_paths(names)
    return dict(run=run, roles=roles, started=now())


@contextmanager
def attempt(repo, root, label, env, job):
    """Reject reused identifiers before executing any user code."""
    if not label.strip():
        raise ValueError("请指定非空快照标签")
    with catalog.catalog(repo, create=True) as db:
        if db.execute("SELECT 1 FROM snapshots WHERE label=?", (label,)).fetchone():
            raise ValueError(f"快照名已存在 {label}")
        if job and db.execute("SELECT 1 FROM runs WHERE environment=? AND run=?",
                              (env, job["run"])).fetchone():
            raise ValueError(f"该环境已有此运行编号 {job['run']}")
    try:
        yield
    except BaseException as exc:
        if job is not None:
            job["finished"] = now()
            with catalog.catalog(repo) as db:
                log(db, env, root, label, job, error=str(exc) or type(exc).__name__)
        raise


def fingerprint(path, optional=False):
    store.reject_links(path)
    if optional and not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"预期的普通文件不存在 {path}")
    return store.signature(path.stat())


@contextmanager
def observe(root, job):
    roles = job["roles"]
    inputs = [roles["script"], *roles["inputs"], *roles["configs"]]
    original = {n: fingerprint(root / n) for n in inputs}
    previous = {n: fingerprint(root / n, optional=True) for n in roles["outputs"]}
    previous_hash = {n: store.sha256(root / n) for n, sig in previous.items() if sig is not None}
    job["before"] = {n: store.sha256(root / n) for n in inputs}
    job["started"] = now()
    yield
    job["finished"] = now()
    for name, old in original.items():
        if fingerprint(root / name) != old:
            raise ValueError(f"运行期间脚本或输入发生变化 {name}")
    job["after"] = {}
    job["changes"] = {}
    for name, old in previous.items():
        current = fingerprint(root / name)
        digest = store.sha256(root / name)
        if old is None:
            kind = "created"
        elif digest != previous_hash[name]:
            kind = "changed"
        elif old[:2] != current[:2]:
            kind = "replaced"
        elif old != current:
            raise ValueError(f"生成证据不足，仅观察到元数据变化 {name}")
        else:
            raise ValueError(f"未检测到本次写出的文件 {name}")
        job["changes"][name] = kind
        job["after"][name] = digest


def execute_python(root, job):
    # Isolate ordinary script output from JSON and the WSL byte stream.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(root / job["roles"]["script"])],
                              cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        if proc.returncode:
            output.seek(max(0, output.tell() - 1500))
            tail = output.read().decode("utf-8", "replace").strip()
            raise ValueError(f"脚本退出码 {proc.returncode} {tail}")


@contextmanager
def experiment(run, *, repo=".tracefs", root=".", label, script, inputs=(), configs=(),
               outputs=(), env="local", limit=64 * store.BLOCK):
    """Yield a result dict populated after a successful, atomically committed run."""
    repo = collect.absolute(repo)
    root = catalog.local_root(repo, root, label, env)
    job = declaration(run, script, inputs, configs, outputs)
    result = {}
    with attempt(repo, root, label, env, job):
        with observe(root, job):
            yield result
        result.update(catalog.snapshot(repo, root, label, env, limit, job))


def run_python(repo, root, label, env, limit, job):
    root = catalog.local_root(repo, root, label, env)
    with attempt(repo, root, label, env, job):
        with observe(root, job):
            execute_python(root, job)
        return catalog.snapshot(repo, root, label, env, limit, job)
