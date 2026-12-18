"""Install only pinned Python sources. Keep per-install permissions outside the Skill."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import zipfile

CORE_SHA = "26ec71e80e35e60a2fac1a864ed651ae8cc8f30793ffdc65ad9ce8d6168d678c"
ZIP_SHA = "a6715273903905d6a1a3fc958fbcff46d6540ff4689bad7d195a8850f2de46cd"
SKILL = Path(__file__).resolve().parents[1]
IDENTITY = hashlib.sha256(os.path.normcase(str(SKILL)).encode()).hexdigest()[:24]
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "TraceFS"
STATE = HOME / "skills" / IDENTITY
CONFIG = STATE / "scopes.json"
CACHE = STATE / ("core-" + CORE_SHA[:12])
FILE_INDEX = STATE / "files-v1.sqlite3"


def index_paths():
    paths = [Path(str(FILE_INDEX) + suffix) for suffix in ("", "-journal", "-shm", "-wal")]
    for p in (STATE, *STATE.parents, *paths):
        if p.is_symlink() or p.is_junction():
            raise ValueError("索引路径经过链接，请检查 TraceFS 配置目录")
    return paths


def clear_file_index():
    for path in index_paths():
        path.unlink(missing_ok=True)


def digest(files):
    check = hashlib.sha256()
    for name, data in sorted(files.items()):
        check.update(name.encode() + b"\0" + hashlib.sha256(data.replace(b"\r\n", b"\n")).digest())
    return check.hexdigest()


def sources(root):
    """Read only the package, never import code from a checkout or a search root."""
    if root.is_file():
        with root.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != ZIP_SHA:
                raise ValueError("源码包校验失败，请使用官方 TraceFS-1.1.3beta-source.zip")
            f.seek(0)
            with zipfile.ZipFile(f) as z:
                return {n.split("/", 1)[1]: z.read(n) for n in z.namelist()
                        if n.startswith("TraceFS-1.1.3beta/tracefs/") and n.endswith((".py", ".json"))}
    package = root / "tracefs"
    if package.is_symlink() or package.is_junction():
        raise ValueError("核心包不能是链接")
    files = {}
    for directory in (package, package / "semantic"):
        if directory.is_symlink() or directory.is_junction():
            raise ValueError("核心包不能是链接")
        if directory.is_dir():
            for path in directory.iterdir():
                if path.suffix in (".py", ".json") and not path.is_symlink() and path.is_file():
                    files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def prepare(source):
    if CACHE.exists() and not source:
        return
    candidates = [source] if source else [SKILL.parent.parent, Path.home() / "Desktop/TraceFS"]
    for root in candidates:
        files = sources(root)
        if digest(files) == CORE_SHA:
            break
    else:
        raise ValueError("未找到匹配的 TraceFS 1.1.3beta 核心，请用 setup --core 指定官方源码包或源码根目录")
    if CACHE.exists():
        return
    STATE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STATE) as scratch:
        stage = Path(scratch) / "source"
        for name, data in files.items():
            p = stage / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        stage.rename(CACHE)


def load_core():
    if not CACHE.is_dir() or CACHE.is_symlink() or CACHE.is_junction():
        raise ValueError("没有找到已校验的核心，请重新连接")
    files = sources(CACHE)
    if digest(files) != CORE_SHA:
        raise ValueError("核心缺失或校验失败，请重新安装已校验的 Skill 核心")
    # This directory contains only the verified .py and .json package files.
    if any(p.is_symlink() or p.is_junction() or (p.is_file() and p.relative_to(CACHE).as_posix() not in files)
           for p in CACHE.rglob("*")):
        raise ValueError("核心目录含额外程序文件，请重新安装")
    if str(CACHE) not in sys.path:
        sys.path.insert(0, str(CACHE))
    from tracefs.agent import AgentScope
    return AgentScope


def settings():
    if not CONFIG.is_file():
        raise ValueError("此 Skill 尚未连接。请先确认要使用的目录并运行 setup")
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def configure(args):
    if not (args.folder or args.gallery or args.repo):
        raise ValueError("至少需要一个已授权的 --folder、--gallery 或 --repo")
    prepare(args.core)
    scope = load_core()(folder=args.folder, gallery=args.gallery, repo=args.repo,
                       allow_snapshot=bool(getattr(args, "snapshot", False)))
    cfg = {k: str(getattr(scope, k)) for k in ("folder", "gallery", "repo") if getattr(scope, k)}
    if getattr(args, "snapshot", False):
        cfg["snapshot"] = True
    if args.gallery:
        from tracefs.agent import directory
        from tracefs.visual import VisualSession
        if not VisualSession(HOME, gallery=scope.gallery).db_path().is_file():
            raise ValueError("请先在桌面版为同一目录建立视觉索引")
        if args.models:
            cfg["models"] = str(directory(args.models))
        elif not os.environ.get("TRACEFS_MODELS"):
            candidates = [Path.home() / "Desktop/TraceFS/models"]
            if args.core and args.core.is_dir():
                candidates.insert(0, args.core / "models")
            for path in candidates:
                if (path / "Qwen3-VL-Embedding-2B/model.safetensors").is_file():
                    cfg["models"] = str(directory(path))
                    break
    if CONFIG.exists():
        if settings() == cfg:
            return cfg
        if not args.replace:
            raise ValueError("已有授权。请先确认全部新范围，再显式使用 --replace 替换")
    clear_file_index()
    with tempfile.NamedTemporaryFile(dir=STATE, mode="w", encoding="utf-8", delete=False) as f:
        json.dump(cfg, f, ensure_ascii=False)
    Path(f.name).replace(CONFIG)
    return cfg
