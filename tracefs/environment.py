"""Opt-in local environment inventory. Never import projects or run pip."""

import json
import os
import re
import sys
import sysconfig
from importlib import metadata

from . import collect

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?", re.ASCII | re.IGNORECASE)
# Accept common Python releases, including epochs, prereleases, local GPU
# builds and post/dev releases. Reject URLs, filesystem paths and free text.
_VERSION = re.compile(
    r"v?(?:\d+!)?\d+(?:\.\d+)*"
    r"(?:[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview)[-_.]?\d*)?"
    r"(?:-\d+|[-_.]?(?:post|rev|r)[-_.]?\d*)?"
    r"(?:[-_.]?dev[-_.]?\d*)?(?:\+[a-z0-9]+(?:[._-][a-z0-9]+)*)?",
    re.ASCII | re.IGNORECASE,
)


def _system():
    if sys.platform == "win32":
        info = sys.getwindowsversion()
        machine = {
            "win-amd64": "x86_64",
            "win-arm64": "arm64",
            "win-arm32": "arm",
            "win32": "x86",
        }.get(sysconfig.get_platform(), "unknown")
        return "Windows", f"{info.major}.{info.minor}.{info.build}", machine
    if hasattr(os, "uname"):
        info = os.uname()
        # Kernel build strings can contain a host or account name.
        release = re.match(r"[0-9]+(?:\.[0-9]+)*", info.release)
        name = info.sysname if _NAME.fullmatch(info.sysname) else "unknown"
        machine = info.machine if _NAME.fullmatch(info.machine) else "unknown"
        return name, release[0] if release else "unknown", machine
    return "unknown", "unknown", "unknown"


def _pair(name, version):
    if (
        not isinstance(name, str)
        or not isinstance(version, str)
        or len(name) > 256
        or len(version) > 256
        or not _NAME.fullmatch(name)
        or not _VERSION.fullmatch(version)
    ):
        return None
    return re.sub(r"[-_.]+", "-", name).lower(), version


def _package(dist):
    fields = dist.metadata
    return _pair(fields.get("Name"), fields.get("Version"))


def environment_manifest():
    """Return only portable runtime identifiers and installed name/version pairs.

    This describes the current interpreter at export time, not a past run.
    The built-in finder reads distribution metadata without invoking third-
    party distribution hooks. Never include exceptions, paths or environment
    variables: even an installation error can contain private information.
    """
    packages = set()
    skipped = 0
    for path in sys.path:
        if not isinstance(path, str) or path.startswith(("\\\\", "//")) or "://" in path:
            skipped += 1
            continue
        context = metadata.DistributionFinder.Context(path=[path])
        try:
            for dist in metadata.MetadataPathFinder.find_distributions(context):
                try:
                    package = _package(dist)
                except Exception:  # noqa: BLE001 - Never expose metadata exceptions with local paths.
                    # A broken entry should not hide subsequent distributions.
                    package = None
                if package:
                    packages.add(package)
                else:
                    skipped += 1
        except Exception:  # noqa: BLE001 - A bad search path is counted without disclosing its name.
            # Discovery itself can fail on a damaged sys.path entry.
            skipped += 1
    system, release, architecture = _system()
    info = sys.version_info
    python = f"{info.major}.{info.minor}.{info.micro}"
    if info.releaselevel != "final":
        python += f"{info.releaselevel}{info.serial}"
    return {
        "python_version": python,
        "implementation": sys.implementation.name,
        "os": system,
        "os_version": release,
        "architecture": architecture,
        "packages": [{"name": n, "version": v} for n, v in sorted(packages)],
        "skipped": skipped,
    }


MAX_BYTES = 4 * 1024 * 1024
RUNTIME = ("python_version", "implementation", "os", "os_version", "architecture")
_FIELDS = {*RUNTIME, "packages", "skipped"}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 包含重复字段")
    return result


def parse_json(raw):
    """Reject ambiguous fields and keep error details free of untrusted data."""
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("无法解析 UTF-8 JSON，请检查文件格式或重复字段") from None


def parse_environment(raw):
    """Use the same allowlist as inventory, including for generated pins."""
    if len(raw) > MAX_BYTES:
        raise ValueError("环境清单超过 4 MiB")
    data = parse_json(raw)
    if (
        not isinstance(data, dict)
        or set(data) != _FIELDS
        or not isinstance(data["packages"], list)
        or type(data["skipped"]) is not int
        or data["skipped"] < 0
        or any(
            not isinstance(data[k], str) or len(data[k]) > 256 or not _NAME.fullmatch(data[k])
            for k in RUNTIME
        )
    ):
        raise ValueError("请选择 TraceFS 生成的环境清单")
    pairs = set()
    for item in data["packages"]:
        if not isinstance(item, dict) or set(item) != {"name", "version"}:
            raise ValueError("环境清单中存在未知的包字段")
        pair = _pair(item["name"], item["version"])
        if pair is None:
            raise ValueError("环境清单中存在无效包名或版本")
        pairs.add(pair)
    data["packages"] = [{"name": n, "version": v} for n, v in sorted(pairs)]
    return data


def load_environment(path):
    path = collect.absolute(path)
    if not path.is_file() or path.suffix.lower() != ".json":
        raise ValueError("请选择环境清单 JSON 文件")
    with path.open("rb") as source:
        return parse_environment(source.read(MAX_BYTES + 1))


def versions(data):
    """Never resolve multiple installed versions by picking an arbitrary one."""
    grouped = {}
    for pair in data["packages"]:
        grouped.setdefault(pair["name"], set()).add(pair["version"])
    return {name: sorted(values) for name, values in sorted(grouped.items())}


def inventory_warnings(data, title):
    warnings = []
    if data["skipped"]:
        warnings.append(f"{title}采集时跳过了 {data['skipped']} 项，清单可能不完整。")
    duplicates = sum(len(v) > 1 for v in versions(data).values())
    if duplicates:
        warnings.append(f"{title}有 {duplicates} 个包同时存在多个版本，需人工确认。")
    return warnings


def compare_environments(expected, actual):
    """Compare normalized names and literal versions, without a dependency solver."""
    before, after = versions(expected), versions(actual)
    missing, changed, extra = [], [], []
    for name, values in before.items():
        if name not in after:
            missing.append({"name": name, "version": ", ".join(values)})
        elif values != after[name]:
            changed.append(
                {"name": name, "expected": ", ".join(values), "actual": ", ".join(after[name])}
            )
    for name, values in after.items():
        if name not in before:
            extra.append({"name": name, "version": ", ".join(values)})
    runtime = [
        {"name": k, "expected": expected[k], "actual": actual[k]}
        for k in RUNTIME
        if expected[k] != actual[k]
    ]
    warnings = inventory_warnings(expected, "归档清单") + inventory_warnings(actual, "待比清单")
    warnings.append("仅比对清单中的运行平台和包版本，未测试依赖兼容性、驱动、模型或实验结果。")
    return {
        "matching": not (missing or extra or changed or runtime),
        "missing": missing,
        "extra": extra,
        "changed": changed,
        "runtime": runtime,
        "expected_packages": len(expected["packages"]),
        "actual_packages": len(actual["packages"]),
        "warnings": warnings,
    }
