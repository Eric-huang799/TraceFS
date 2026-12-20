"""Find, download and verify the local visual search environment.

Only the standard library is used here so the desktop process can decide
whether to reuse an existing Miniconda/Anaconda interpreter or install the
portable runtime before any torch environment exists.

Resolution order for normal use (no probing, cheap file checks only):
    TRACEFS_VISUAL_PYTHON -> saved config -> conda bases/named envs -> portable runtime

Installation order (when the user confirms a download):
    env -> saved config -> usable conda env -> existing portable runtime ->
    download portable runtime.  Then reuse an existing verified model or
    download the 11 model files.  The chosen paths are stored in
    <home>/visual-runtime.json and used by later runs.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from . import edition

MODEL_NAME = "Qwen3-VL-Embedding-2B"
CONFIG_NAME = "visual-runtime.json"
RUNTIME_DIR = Path("runtime") / "visual-py312"
CHUNK = 8 * 1024 * 1024
PROBE_TIMEOUT = 120
DOWNLOAD_TIMEOUT = 120

_PROBE = """import json, sys
try:
    if sys.version_info < (3, 11):
        raise RuntimeError("需要 Python 3.11 或更高版本，当前是 %d.%d" % sys.version_info[:2])
    import torch, torchvision, transformers, numpy
    import PIL, safetensors
    from transformers import Qwen3VLModel, Qwen3VLProcessor
    from transformers.models.qwen3_vl.modeling_qwen3_vl import Qwen3VLPreTrainedModel
    def ver(value):
        out=[]
        for piece in value.split("+",1)[0].split("."):
            try:
                out.append(int(piece))
            except ValueError:
                break
        return tuple(out)
    def at_least(value, minimum):
        got=ver(value)
        if not got:
            return False
        got=got+(0,)*max(0,len(minimum)-len(got))
        return got[:len(minimum)]>=minimum
    if not at_least(torch.__version__,(2,)):
        raise RuntimeError("需要 PyTorch 2.0 或更高版本")
    if not at_least(transformers.__version__,(4,57)):
        raise RuntimeError("需要 Transformers 4.57 或更高版本")
    gpu = bool(torch.cuda.is_available())
    info = {"ok": True, "python": ".".join(map(str, sys.version_info[:3])),
            "torch": torch.__version__, "transformers": transformers.__version__,
            "cuda": gpu, "device": torch.cuda.get_device_name(0) if gpu else "CPU"}
except Exception as exc:
    info = {"ok": False, "error": str(exc)[:200]}
print("TRACEFS_PROBE " + json.dumps(info))
"""


class FetchPermanentError(ValueError):
    """A response whose declared/actual size is wrong should not be retried."""


from .ops import OperationCancelled


class SetupCancelled(OperationCancelled):
    """The user stopped an installation; already downloaded bytes stay."""

    def __init__(self, message="已取消"):
        Exception.__init__(self, message)
        self.partial = None


def _noop(*args, **kwargs):
    return None


def program_base():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def default_home():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "TraceFS"


@lru_cache(maxsize=1)
def load_manifests():
    payload = json.loads(Path(__file__).with_name("visual_install.json").read_text(encoding="utf8"))
    return payload["model"], payload["runtime"]


def _python(prefix):
    return Path(prefix) / ("python.exe" if os.name == "nt" else "bin" / "python")


def _stop(cancel):
    if cancel is not None and cancel.is_set():
        raise SetupCancelled("已取消")


def read_config(home):
    target = Path(home) / CONFIG_NAME
    try:
        data = json.loads(target.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_config(home, *, python, models, source="", device=""):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    payload = {
        "python": str(python),
        "models": str(models),
        "source": source,
        "device": device,
        "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    target = home / CONFIG_NAME
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temporary.replace(target)
    return payload


VERIFY_NAME = "visual-verify.json"
VERIFY_TTL = 24 * 60 * 60
VERIFY_FAILURE_TTL = 5 * 60
PACKAGE_FILES = (
    "torch/__init__.py", "torch/version.py", "torchvision/__init__.py",
    "transformers/__init__.py", "transformers/models/qwen3_vl/__init__.py",
    "PIL/__init__.py", "numpy/__init__.py", "safetensors/__init__.py",
)


def verification_key(python):
    python = Path(python)
    try:
        stat = python.stat()
    except OSError:
        return None
    # Interpreter mtime alone misses pip upgrades.  Stat a few stable files in
    # the key packages; import-generated __pycache__ directories are not included.
    parts = []
    for site in _site_packages(python, user=True):
        for name in PACKAGE_FILES:
            path = site / name
            try:
                info = path.stat()
            except OSError:
                continue
            parts.append((str(path), info.st_size, info.st_mtime_ns))
    return {"python": str(python), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "packages": hashlib.sha256(repr(sorted(parts)).encode()).hexdigest()[:24]}


def _verification_records(data):
    if isinstance(data, dict) and isinstance(data.get("records"), dict):
        return data["records"]
    if isinstance(data, dict) and data.get("python"):
        return {os.path.normcase(str(Path(data["python"]).resolve())): data}
    return {}


def cached_verification(home, python, *, force=False, allow_stale=False):
    """Return the last probe record while its interpreter/packages match and it is fresh."""
    if force:
        return None
    target = Path(home) / VERIFY_NAME
    try:
        data = json.loads(target.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    key = verification_key(python)
    if not key:
        return None
    record = _verification_records(data).get(os.path.normcase(str(Path(python).resolve())))
    if not isinstance(record, dict):
        return None
    if not all(record.get(name) == value for name, value in key.items()):
        return None
    try:
        checked = datetime.fromisoformat(str(record.get("checked", "")))
    except ValueError:
        return None
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - checked).total_seconds()
    ttl = VERIFY_TTL if record.get("ok") else VERIFY_FAILURE_TTL
    if age < 0 or age > ttl:
        if allow_stale and record.get("ok"):
            stale = dict(record)
            stale["expired"] = True
            return stale
        return None
    return record


_VERIFY_LOCK = threading.Lock()


def remember_verification(home, python, info):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    key = verification_key(python)
    if not key:
        return None
    payload = {
        **key,
        "ok": bool(info.get("ok")),
        "error": str(info.get("error", ""))[:200],
        "python_version": info.get("python", ""),
        "torch": info.get("torch", ""),
        "transformers": info.get("transformers", ""),
        "cuda": bool(info.get("cuda")),
        "device": info.get("device", ""),
        "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    target = home / VERIFY_NAME
    with _VERIFY_LOCK:
        try:
            data = json.loads(target.read_text(encoding="utf8"))
        except (OSError, ValueError):
            data = {}
        records = _verification_records(data)
        records[os.path.normcase(str(Path(python).resolve()))] = payload
        temporary = target.with_suffix(
            target.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        temporary.write_text(json.dumps({"records": records}, ensure_ascii=False,
                                       indent=2) + "\n", encoding="utf8")
        temporary.replace(target)
    return payload


def _base_from_exe(exe):
    path = Path(exe).resolve()
    parents = [path.parent, path.parent.parent, path.parent.parent.parent]
    for parent in parents:
        if _python(parent).is_file():
            return parent
    for parent in parents[1:]:
        if (parent / "envs").is_dir():
            return parent
    return parents[1]


def conda_bases(env=None):
    """Existing Miniconda/Anaconda/Miniconda-style prefixes, best guesses first."""
    env = {key.upper(): value for key, value in (os.environ if env is None else env).items()}
    out = []
    seen = set()

    def add(prefix):
        if not prefix:
            return
        path = Path(prefix)
        key = os.path.normcase(str(path))
        if key in seen or not path.is_dir():
            return
        seen.add(key)
        out.append(path)

    add(env.get("CONDA_PREFIX"))
    if env.get("CONDA_EXE"):
        add(_base_from_exe(env["CONDA_EXE"]))
    which = shutil.which("conda", path=env.get("PATH"))
    if which:
        add(_base_from_exe(which))
    user = Path(env.get("USERPROFILE") or Path.home())
    program = Path(env.get("PROGRAMDATA") or r"C:\ProgramData")
    local = Path(env.get("LOCALAPPDATA") or user / "AppData" / "Local")
    names = ("anaconda3", "miniconda3", "miniforge3", "mambaforge")
    for base in (program, user, local):
        for name in names:
            add(base / name)
    if os.name == "nt":
        add(Path("C:/anaconda3"))
        add(Path("C:/miniconda3"))
    return out


def conda_pythons(env=None):
    """Base interpreters first, then named environments under common roots."""
    env = {key.upper(): value for key, value in (os.environ if env is None else env).items()}
    seen = set()

    def emit(path):
        key = os.path.normcase(str(path))
        if key in seen:
            return None
        seen.add(key)
        return path

    for base in conda_bases(env):
        first = emit(_python(base))
        if first:
            yield first
        envdir = base / "envs"
        if envdir.is_dir():
            for child in sorted(envdir.iterdir()):
                if child.is_dir():
                    path = emit(_python(child))
                    if path:
                        yield path
    extra = Path(env.get("USERPROFILE") or Path.home()) / ".conda" / "envs"
    if extra.is_dir():
        for child in sorted(extra.iterdir()):
            if child.is_dir():
                path = emit(_python(child))
                if path:
                    yield path


def portable_pythons(home):
    seen = set()
    for base in (program_base() / RUNTIME_DIR, Path(home) / RUNTIME_DIR):
        path = _python(base / "python")
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            yield path


def probe(python, timeout=PROBE_TIMEOUT, temp=None, cancel=None):
    """Run the interpreter once and report whether the worker's imports work."""
    limits = edition.require_visual()
    if cancel is not None and cancel.is_set():
        raise SetupCancelled("已取消")
    python = Path(python)
    if not python.is_file():
        return {"ok": False, "error": "解释器不存在"}
    env = dict(os.environ)
    if limits["tier"] == "Dorian":
        env.update(CUDA_VISIBLE_DEVICES="-1", OMP_NUM_THREADS="2", MKL_NUM_THREADS="2")
    for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP"):
        env.pop(key, None)
    if temp is not None:
        temporary = Path(temp)
        temporary.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = env["TMP"] = str(temporary)
    try:
        process = subprocess.Popen(
            [str(python), "-B", "-P", "-X", "utf8", "-c", _PROBE],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        return {"ok": False, "error": str(exc)[:200]}
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel is not None and cancel.is_set():
                process.kill()
                process.wait()
                raise SetupCancelled("已取消")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                process.wait()
                return {"ok": False, "error": "环境检测超时"}
            try:
                stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode:
        lines = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return {"ok": False, "error": (lines[-1] if lines else f"退出码 {process.returncode}")[:200]}
    for line in reversed((stdout or b"").decode("utf-8", "replace").splitlines()):
        if line.startswith("TRACEFS_PROBE "):
            try:
                return json.loads(line[len("TRACEFS_PROBE "):])
            except ValueError:
                break
    return {"ok": False, "error": "环境检测没有返回结果"}


def choose_python(home, *, report=None, cancel=None):
    report = report or _noop
    explicit = (os.environ.get("TRACEFS_VISUAL_PYTHON") or "").strip()
    temp = Path(home) / "tmp"
    if explicit:
        path = Path(explicit)
        info = probe(path, temp=temp, cancel=cancel)
        if not info.get("ok"):
            raise RuntimeError(f"TRACEFS_VISUAL_PYTHON 指向的环境不可用：{path}（{info.get('error', '无法启动')}）")
        return path, "env", info
    saved = read_config(home).get("python")
    if saved and Path(saved).is_file():
        info = probe(Path(saved), temp=temp, cancel=cancel)
        if info.get("ok"):
            return Path(saved), "saved", info
    report("check", "正在检测已有的 Miniconda/Anaconda 环境…")
    deadline = time.monotonic() + PROBE_TIMEOUT
    for path in conda_pythons():
        _stop(cancel)
        if not path.is_file():
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            report("check", "已有环境检测已超时，继续后续步骤…")
            break
        report("check", f"正在检测已有环境：{path}")
        info = probe(path, temp=temp, cancel=cancel, timeout=min(PROBE_TIMEOUT, remaining))
        if info.get("ok"):
            return path, "conda", info
        _stop(cancel)
    for path in portable_pythons(home):
        _stop(cancel)
        if not path.is_file():
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            report("check", "已有环境检测已超时，继续后续步骤…")
            break
        report("check", "正在检测已有的便携运行时…")
        info = probe(path, temp=temp, cancel=cancel, timeout=min(PROBE_TIMEOUT, remaining))
        if info.get("ok"):
            return path, "portable", info
        _stop(cancel)
    return None, "", {}


def model_candidates(home):
    home = Path(home)
    env = (os.environ.get("TRACEFS_VL_DIR") or "").strip()
    if env:
        yield Path(env)
    env = (os.environ.get("TRACEFS_MODELS") or "").strip()
    if env:
        yield Path(env) / MODEL_NAME
    yield program_base() / "models" / MODEL_NAME
    saved = read_config(home).get("models")
    if saved:
        yield Path(saved)
    yield home / "models" / MODEL_NAME


def _site_packages(python, user=True):
    python = Path(python)
    prefix = python.parent.parent if python.parent.name == "bin" else python.parent
    sites = []
    if os.name == "nt":
        sites.append(prefix / "Lib" / "site-packages")
    else:
        sites.extend(sorted((prefix / "lib").glob("python3.*/site-packages")))
    if user:
        env = {key.upper(): value for key, value in os.environ.items()}
        if os.name == "nt":
            tags = set()
            for item in list(prefix.glob("python3*.dll")) + list(prefix.glob("python3*.zip")):
                digits = "".join(ch for ch in item.stem if ch.isdigit())
                if digits:
                    tags.add("Python" + digits)
            base = Path(env.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Python"
            if tags:
                sites.extend(base / tag / "site-packages" for tag in sorted(tags))
            else:
                sites.extend(sorted(base.glob("Python3*/site-packages")))
        else:
            base = Path(env.get("HOME") or Path.home()) / ".local" / "lib"
            tags = {item.name for item in (prefix / "lib").glob("python3.*")}
            if tags:
                sites.extend(base / tag / "site-packages" for tag in sorted(tags))
            else:
                sites.extend(sorted(base.glob("python3.*/site-packages")))
    seen = set()
    result = []
    for site in sites:
        key = os.path.normcase(str(site))
        if key not in seen:
            seen.add(key)
            result.append(site)
    return result


def packages_present(python, *, user=True):
    """Cheap package-directory check used to flag an unprobed environment."""
    python = Path(python)
    if not python.is_file():
        return False
    sites = _site_packages(python, user=user)

    def site_for(name):
        for site in sites:
            if (site / name).is_dir():
                return site
        return None

    for name in ("torch", "torchvision", "transformers", "PIL", "numpy", "safetensors"):
        if site_for(name) is None:
            return False
    transformers = site_for("transformers")
    return bool(transformers and (transformers / "transformers" / "models" / "qwen3_vl").is_dir())


def runtime_state(home=None, *, force=False):
    """Cheap resolution shared by status checks and worker start."""
    home = Path(home) if home else default_home()
    config = read_config(home)
    python, source = None, ""
    explicit = (os.environ.get("TRACEFS_VISUAL_PYTHON") or "").strip()

    def known_failure(path):
        if force:
            return False
        record = cached_verification(home, path)
        return bool(record and not record.get("ok"))

    if explicit:
        python, source = Path(explicit), "env"
    else:
        ordered, seen = [], set()

        def add(path, kind):
            key = os.path.normcase(str(Path(path).resolve()))
            if key in seen:
                return
            seen.add(key)
            ordered.append((Path(path), kind))

        saved = config.get("python")
        if saved and Path(saved).is_file():
            add(saved, "saved")
        conda_candidates = [path for path in conda_pythons() if path.is_file()]
        portable_candidates = [path for path in portable_pythons(home) if path.is_file()]
        conda_ok = [path for path in conda_candidates if packages_present(path, user=True)]
        portable_ok = [path for path in portable_candidates
                       if packages_present(path, user=False)]
        for path in conda_ok:
            add(path, "conda")
        for path in portable_ok:
            add(path, "portable")
        for path in conda_candidates:
            add(path, "conda")
        for path in portable_candidates:
            add(path, "portable")
        for path, kind in ordered:
            if not known_failure(path):
                python, source = path, kind
                break
        if python is None and ordered:
            python, source = ordered[0]
    models = None
    for candidate in model_candidates(home):
        if model_files_present(candidate):
            models = Path(candidate)
            break
    if models is None:
        for candidate in model_candidates(home):
            if (Path(candidate) / "model.safetensors").is_file():
                models = Path(candidate)
                break
    if models is None:
        models = home / "models" / MODEL_NAME
    record = cached_verification(home, python, force=force, allow_stale=True) if python is not None else None
    grace = bool(record and record.get("ok") and record.get("expired"))
    verified = bool(record and record.get("ok") and not record.get("expired"))
    checked = bool(record and not record.get("expired"))
    verify_error = "" if (verified or grace) else ((record or {}).get("error", "") if checked else "")
    return {"python": python or Path(""), "models": models, "source": source,
            "verified": verified, "checked": checked, "grace": grace,
            "verify_error": verify_error}


def model_files_present(path):
    path = Path(path)
    try:
        manifest, _ = load_manifests()
    except (OSError, ValueError):
        return (path / "model.safetensors").is_file()
    files = manifest["files"]
    for name, meta in files.items():
        file = path / name
        if not file.is_file() or file.stat().st_size != meta["size"]:
            return False
    return True


def sha256_file(path, cancel=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(CHUNK):
            _stop(cancel)
            digest.update(block)
    return digest.hexdigest()


def verify_model(path, manifest, *, deep=False, cancel=None, report=None):
    path = Path(path)
    files = list(manifest["files"].items())
    for name, meta in files:
        file = path / name
        if not file.is_file() or file.stat().st_size != meta["size"]:
            return False
    if not deep:
        return True
    for index, (name, meta) in enumerate(files, 1):
        _stop(cancel)
        if report:
            report("verify", f"正在校验视觉模型（{index}/{len(files)}）：{name}")
        if sha256_file(path / name, cancel) != meta["sha256"]:
            return False
    return True


def find_model(home, manifest, *, cancel=None, report=None):
    seen = set()
    for candidate in model_candidates(home):
        path = Path(candidate)
        key = os.path.normcase(str(path))
        if key in seen or not path.is_dir():
            continue
        seen.add(key)
        if not verify_model(path, manifest, deep=False):
            continue
        if report:
            report("verify", f"正在校验已有视觉模型：{path}")
        if verify_model(path, manifest, deep=True, cancel=cancel, report=report):
            return path
    return None


def fetch(url, part, size, expected, *, cancel=None, progress=None, attempts=5):
    """Resume into part until it has the expected size and SHA-256."""
    edition.require_download()
    part = Path(part)
    error = ""
    for attempt in range(1, attempts + 1):
        _stop(cancel)
        try:
            start = part.stat().st_size if part.exists() else 0
            if start > size:
                part.unlink()
                start = 0
            if start == size:
                if sha256_file(part, cancel) == expected:
                    return
                part.unlink()
                start = 0
            request = urllib.request.Request(url, headers={"User-Agent": "TraceFS-model-downloader/1.0"})
            if start:
                request.add_header("Range", f"bytes={start}-")
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                status = getattr(response, "status", None) or 200
                if status == 206:
                    mode, offset = "ab", start
                elif status == 200:
                    mode, offset = "wb", 0
                else:
                    raise ValueError(f"unexpected HTTP {status}")
                length = response.headers.get("Content-Length")
                if length is not None:
                    try:
                        length = int(length)
                    except ValueError:
                        length = None
                if length is not None and offset + length != size:
                    raise FetchPermanentError(
                        f"服务器响应大小不符合预期：{offset + length}，应为 {size}")
                done = offset
                last = 0.0
                with part.open(mode) as out:
                    while block := response.read(CHUNK):
                        _stop(cancel)
                        if done + len(block) > size:
                            raise FetchPermanentError("下载内容超过预期大小")
                        out.write(block)
                        done += len(block)
                        now = time.monotonic()
                        if progress and now - last >= 0.4:
                            progress(done, size)
                            last = now
                if progress:
                    progress(done, size)
            if part.stat().st_size != size:
                raise ValueError(f"got {part.stat().st_size} bytes, expected {size}")
            if sha256_file(part, cancel) != expected:
                part.unlink()
                raise ValueError("sha256 mismatch")
            return
        except SetupCancelled:
            raise
        except FetchPermanentError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and part.exists() and sha256_file(part, cancel) == expected:
                return
            if exc.code in (401, 403, 404):
                raise RuntimeError(f"下载失败 HTTP {exc.code}：{url}")
            error = f"HTTP {exc.code}"
        except (OSError, ValueError, urllib.error.URLError) as exc:
            error = str(exc)
        if attempt < attempts:
            delay = min(30, 2 ** attempt)
            if cancel is not None:
                if cancel.wait(delay):
                    raise SetupCancelled("已取消")
            else:
                time.sleep(delay)
        else:
            raise RuntimeError(f"下载失败：{part.name}（{error}）")


def safe_extract(archive, dest):
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            target = (dest / info.filename).resolve()
            if not target.is_relative_to(dest):
                raise ValueError(f"ZIP 内含越界路径：{info.filename}")
        bundle.extractall(dest)


def install_runtime(home, runtime, *, report=None, cancel=None):
    edition.require_download()
    report = report or _noop
    home = Path(home)
    directory = home / RUNTIME_DIR
    archive = runtime["archive"]
    base = (os.environ.get("TRACEFS_RUNTIME_BASE_URL") or runtime["release"]["base_url"]).rstrip("/")
    directory.mkdir(parents=True, exist_ok=True)
    part = directory / (archive["name"] + ".part")

    def progress(done, total):
        report("runtime", "正在下载便携运行时", done, total)

    report("runtime", "正在下载便携运行时", 0, archive["size"])
    fetch(f"{base}/{archive['name']}", part, archive["size"], archive["sha256"],
          cancel=cancel, progress=progress)
    _stop(cancel)
    report("extract", "正在解压便携运行时…")
    safe_extract(part, directory)
    python = _python(directory / "python")
    info = probe(python, temp=home / "tmp", cancel=cancel)
    if not info.get("ok"):
        raise RuntimeError("便携运行时导入检查失败：" + str(info.get("error", ""))[:200])
    part.unlink(missing_ok=True)
    return python, info


_MODEL_LOCK = threading.Lock()


def download_model(target, manifest, *, report=None, cancel=None):
    edition.require_download()
    with _MODEL_LOCK:
        return _download_model(target, manifest, report=report, cancel=cancel)


def _download_model(target, manifest, *, report=None, cancel=None):
    edition.require_download()
    report = report or _noop
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    for leftover in target.glob("*.assembling"):
        try:
            leftover.unlink()
        except OSError:
            pass
    base = (os.environ.get("TRACEFS_MODEL_BASE_URL") or manifest["release"]["base_url"]).rstrip("/")
    total = manifest["total_bytes"]
    done = 0
    parts_meta = {item["name"]: item for item in manifest.get("parts", [])}
    for name, meta in manifest["files"].items():
        _stop(cancel)
        dest = target / name
        if dest.is_file() and dest.stat().st_size == meta["size"] and sha256_file(dest, cancel) == meta["sha256"]:
            done += meta["size"]
            report("model", f"视觉模型已存在：{name}", done, total)
            continue
        if "parts" in meta:
            paths = []
            for part_name in meta["parts"]:
                _stop(cancel)
                part = parts_meta[part_name]
                part_path = target / part_name
                if not (part_path.is_file() and part_path.stat().st_size == part["size"]
                        and sha256_file(part_path, cancel) == part["sha256"]):
                    download = part_path.with_name(part_path.name + ".part")

                    def progress(current, size, done=done, label=name):
                        report("model", f"正在下载视觉模型：{label}", done + current, total)

                    fetch(f"{base}/{part_name}", download, part["size"], part["sha256"],
                          cancel=cancel, progress=progress)
                    download.replace(part_path)
                paths.append(part_path)
                done += part["size"]
                report("model", f"正在下载视觉模型：{name}", done, total)
            _stop(cancel)
            report("model", f"正在合并视觉模型文件：{name}", done, total)
            temporary = target / (name + ".assembling")
            try:
                with temporary.open("wb") as out:
                    for path in paths:
                        with path.open("rb") as stream:
                            while block := stream.read(CHUNK):
                                _stop(cancel)
                                out.write(block)
                if temporary.stat().st_size != meta["size"] or sha256_file(temporary, cancel) != meta["sha256"]:
                    raise RuntimeError(f"{name} 拼接后校验失败")
                temporary.replace(dest)
            finally:
                temporary.unlink(missing_ok=True)
            for path in paths:
                path.unlink(missing_ok=True)
            report("model", f"视觉模型已就绪：{name}", done, total)
        else:
            download = dest.with_name(dest.name + ".part")

            def progress(current, size, done=done, label=name):
                report("model", f"正在下载视觉模型：{label}", done + current, total)

            fetch(f"{base}/{name}", download, meta["size"], meta["sha256"],
                  cancel=cancel, progress=progress)
            download.replace(dest)
            done += meta["size"]
            report("model", f"视觉模型已就绪：{name}", done, total)
    _stop(cancel)
    if not verify_model(target, manifest, deep=False):
        raise RuntimeError("视觉模型文件不完整，请重新下载")


def install(home, *, report=None, cancel=None):
    edition.require_download()
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    report = report or _noop
    cancel = cancel or threading.Event()
    model_manifest, runtime_manifest = load_manifests()
    report("check", "正在检测本机的视觉运行环境…")
    python, source, info = choose_python(home, report=report, cancel=cancel)
    if python is None:
        report("runtime", "未发现可用的 Python 环境，将下载便携运行时…")
        python, info = install_runtime(home, runtime_manifest, report=report, cancel=cancel)
        source = "portable"
    report("check", "正在查找已有的视觉模型…")
    model = find_model(home, model_manifest, cancel=cancel, report=report)
    if model is None:
        target = home / "models" / MODEL_NAME
        report("model", "正在下载视觉模型…")
        download_model(target, model_manifest, report=report, cancel=cancel)
        model = target
    device = "cuda" if info.get("cuda") else "cpu"
    write_config(home, python=python, models=model, source=source, device=device)
    remember_verification(home, python, info)
    report("done", "视觉环境已就绪")
    return {"python": python, "models": model, "source": source, "device": device,
            "torch": info.get("torch", ""), "transformers": info.get("transformers", "")}
