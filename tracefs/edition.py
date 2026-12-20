"""Installed edition and machine limits shared by the desktop, CLI and MCP.

The installer selects a ceiling. An explicit choice can reduce capabilities,
but it must not force a weak or unidentified machine to download a model.
"""
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from . import store

DESKTOP = ("Locrian", "Dorian", "Ionian", "Lydian")
AGENT = ("Locrix", "Dorix", "Ionix", "Lydix")
MARKER = "TraceFS.edition.json"
PROBE = "TraceFS.Hardware.exe"


def _amount(data, key):
    value = data.get(key)
    return value if type(value) is int and 0 <= value < 2**40 else 0


def recommend(hardware):
    """Keep the same physical memory, logical CPU and DXGI cutoffs as Hardware.cs."""
    if _amount(hardware, "ram_mib") < 7680 or _amount(hardware, "cpu_count") < 4:
        return "Locrian"
    memory = _amount(hardware, "vram_mib")
    return "Lydian" if memory >= 8192 else "Ionian" if memory >= 4096 else "Dorian"


def policy(name, hardware, *, version=""):
    """Return JSON-safe limits. An unavailable CUDA driver never enables downloads."""
    if name not in DESKTOP + AGENT:
        raise ValueError("无效的 TraceFS 发行档位")
    agent = name in AGENT
    family = AGENT if agent else DESKTOP
    suggested = DESKTOP.index(recommend(hardware))
    level = min(family.index(name), suggested)
    cuda = min(_amount(hardware, "cuda_mib"), _amount(hardware, "vram_mib"))
    # CUDA's first visible adapter can differ from the largest DXGI adapter.
    # A 4 GiB card might need CPU fallback for the 2B encoder.
    if cuda < 4096 or (cuda < 5120 and _amount(hardware, "ram_mib") < 12288):
        level = min(level, 1)
    elif cuda < 8192:
        level = min(level, 2)
    tier = DESKTOP[level]
    if level == 0:
        reason = "基础档保留文件搜索、快照和追溯，视觉功能与模型下载均已关闭。"
    elif level == 1:
        reason = "仅按需使用已有的本地视觉环境，CPU 单张处理，完成后释放模型。"
    elif level == 2:
        reason = "按需启用视觉模型，依照实际显存调整批次，空闲时释放。"
    else:
        reason = "支持视觉预热和模型驻留，按设备精度与可用显存调整批次。"
    if family.index(name) > level:
        reason = "受实际内存、显卡或 CUDA 可用性限制，当前采用 " + tier + "。 " + reason
    return {
        "edition": name, "tier": tier, "recommended": family[suggested],
        "agent": agent, "version": version, "visual": level > 0,
        "qwen_download": level >= 2, "preload": level == 3, "resident": level == 3,
        "reason": reason, "hardware": dict(hardware),
    }


def _probe(directory):
    """Run only our adjacent/embedded native helper, never a program found on PATH."""
    helper = directory / PROBE
    try:
        store.reject_links(helper)
        if not helper.is_absolute() or not helper.is_file():
            return {}
        raw = subprocess.run(
            [str(helper)], cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=12, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict) or result.get("recommended") != recommend(result):
            return {}
        return result
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _read_marker(marker):
    store.reject_links(marker)
    if not marker.is_file():
        raise ValueError("档位标记无法读取")
    with marker.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("无效的档位标记")
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or data.get("edition") not in DESKTOP + AGENT:
        raise ValueError("未知的发行档位")
    version = data.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][0-9A-Za-z.-]{0,63}", version):
        raise ValueError("无效的档位版本")
    return data["edition"], version


def resolve(base, *, frozen, agent=False, resources=None, hardware=None):
    """Resolve from an explicit application directory; independent of the user's cwd."""
    base = Path(base)
    marker = base / MARKER
    try:
        try:
            marker.lstat()
        except FileNotFoundError:
            if not frozen:
                return {
                    "edition": "Development", "tier": "Development", "recommended": "Development",
                    "agent": agent, "version": "", "visual": True, "qwen_download": True,
                    "preload": True, "resident": False, "reason": "开发环境沿用动态视觉策略。",
                    "hardware": {},
                }
            selected = None
            version = ""
        else:
            selected, version = _read_marker(marker)
    except (OSError, ValueError, RecursionError):
        result = policy("Locrix" if agent else "Locrian", {})
        result["reason"] = "档位配置损坏或不可读取，已关闭视觉和模型下载，请重新安装。"
        return result
    if hardware is None:
        hardware = _probe(Path(resources) if resources is not None else base)
    if selected is None:
        selected = (AGENT if agent else DESKTOP)[DESKTOP.index(recommend(hardware))]
    result = policy(selected, hardware, version=version)
    if not hardware:
        result["reason"] = "未能核实硬件，已关闭视觉与模型下载。请检查安装文件。"
    return result


@lru_cache(maxsize=1)
def _current():
    frozen = bool(getattr(sys, "frozen", False))
    exe = Path(sys.executable)
    base = exe.parent if frozen else Path(__file__).resolve().parents[1]
    return resolve(base, frozen=frozen, agent=exe.name.lower() == "tracefs-agent.exe",
                   resources=getattr(sys, "_MEIPASS", base) if frozen else base)


def current():
    """A process uses one hardware snapshot; callers cannot alter its permissions."""
    result = _current()
    return {**result, "hardware": dict(result["hardware"])}


def require_visual():
    caps = current()
    if not caps["visual"]:
        raise ValueError(caps["reason"])
    return caps


def require_download():
    caps = current()
    if not caps["qwen_download"]:
        raise ValueError("当前设备或档位已关闭模型下载。" + caps["reason"])
    return caps
