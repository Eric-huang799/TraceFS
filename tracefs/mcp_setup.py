"""Desktop MCP prompt generation and the Skill's shared scope storage.

The desktop switch never edits a client's MCP configuration. It stores the
selected scopes in the same JSON file the TraceFS Skill uses, then writes a
copy-paste prompt and a small ``mcpServers`` snippet that the user's own Agent
can adapt to whichever client it is running in.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

from . import store
from .visual_install import program_base

TOGGLE_NAME = "mcp-toggle.json"
PROMPT_NAME = "mcp-prompt.txt"
CONFIG_NAME = "mcp-config.json"
SCOPE_KEYS = ("folder", "gallery", "repo")
DENIED = "受管授权已撤销、已过期或范围已变化，请在桌面重新授权并更新客户端配置"
SKILL_CANDIDATES = (
    ".agents/skills/tracefs",
    ".claude/skills/tracefs",
    ".cursor/skills/tracefs",
    ".codex/skills/tracefs",
)
TOOLS = {
    "folder": "tracefs_find_files",
    "gallery": "tracefs_search_images",
    "repo": ("tracefs_search_archive、tracefs_trace_output、tracefs_compare_snapshots、"
             "tracefs_file_history、tracefs_get_lineage"),
}


def skill_identity(skill_dir):
    return hashlib.sha256(
        os.path.normcase(str(Path(skill_dir).resolve())).encode()
    ).hexdigest()[:24]


def _same_path(left, right):
    if (not left or not right or not isinstance(left, (str, Path))
            or not isinstance(right, (str, Path))):
        return False
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _state_path(home, value):
    """Only a direct child of this profile's skills directory may own a grant."""
    root = Path(home) / "skills"
    if not isinstance(value, str) or not value:
        raise ValueError(DENIED)
    state = Path(value)
    if not _same_path(state.parent, root) or ".." in state.parts or ":" in state.name:
        raise ValueError(DENIED)
    state = root / state.name
    store.reject_links(state / "scopes.json")
    return state


def _expired(value):
    if value == "":
        return False
    try:
        return datetime.fromisoformat(value) <= datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return True


def _expiry(minutes, existing):
    if type(minutes) is not int or not -1 <= minutes <= 525600:
        raise ValueError("请选择有效的授权时长")
    if minutes == -1:
        return existing.get("expires_at", "")
    if not minutes:
        return ""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def managed_scopes(home, grant):
    """Re-read both authorities. A replaced Skill grant never widens an MCP session."""
    toggle = read_toggle(home)
    if (not isinstance(grant, str) or not re.fullmatch(r"[0-9a-f]{32}", grant)
            or toggle.get("enabled") is not True or toggle.get("grant_id") != grant):
        raise ValueError(DENIED)
    state = _state_path(home, toggle.get("skill_state"))
    scopes = read_scopes(state)
    expected = toggle.get("scopes")
    if (not isinstance(expected, dict) or scopes.get("grant_id") != grant
            or "expires_at" not in toggle or _expired(toggle["expires_at"])
            or toggle["expires_at"] != scopes.get("expires_at", "")):
        raise ValueError(DENIED)
    result = {}
    for key in SCOPE_KEYS:
        value = scopes.get(key, "")
        if not isinstance(value, str) or expected.get(key) != value:
            raise ValueError(DENIED)
        if value:
            result[key] = value
    if not result:
        raise ValueError(DENIED)
    result["allow_snapshot"] = (expected.get("snapshot") is True
                                and scopes.get("snapshot") is True)
    return result


def state_choices(home):
    """List every Skill authorization file that could own this shared scope.

    We deliberately do not use directory mtimes: a write updates mtime and
    would make the "winner" self-reinforcing.  Installed Skill copies and all
    existing scopes files are listed instead; unknown cache-only directories
    are not treated as authorization state.
    """
    home = Path(home)
    root = home / "skills"
    store.reject_links(root)
    found = {}

    def add(path, label, installed=False):
        try:
            path = _state_path(home, str(path))
        except (ValueError, OSError):
            return
        key = os.path.normcase(str(path))
        if key in found:
            if label and not found[key]["label"]:
                found[key]["label"] = label
            found[key]["installed"] = found[key]["installed"] or installed
            return
        found[key] = {
            "path": str(path),
            "label": label or f"Skill 状态 {path}",
            "installed": installed,
            "scopes_file": str(path / "scopes.json"),
            "scopes": {},
        }

    for candidate in SKILL_CANDIDATES:
        path = Path.home() / candidate
        if path.is_dir():
            add(root / skill_identity(path), str(path), installed=True)
    if root.is_dir():
        for target in sorted(root.glob("*/scopes.json")):
            add(target.parent, "")
    toggle = read_toggle(home)
    saved = toggle.get("skill_state")
    if isinstance(saved, str) and saved:
        try:
            saved_path = _state_path(home, saved)
        except (OSError, ValueError):
            saved_path = None
        if saved_path and saved_path.is_dir():
            add(saved_path, "")
    if not found:
        add(root / skill_identity(Path.home() / SKILL_CANDIDATES[0]), "未检测到已安装的 TraceFS Skill")
    for choice in found.values():
        choice["scopes"] = read_scopes(choice["path"])
        choice["exists"] = Path(choice["scopes_file"]).is_file()
    return list(found.values())


def _select_choice(home, choices, skill_state=""):
    if skill_state:
        for choice in choices:
            if _same_path(choice["path"], skill_state):
                return choice
        raise ValueError("请选择有效的 Skill 授权位置")
    toggle = read_toggle(home)
    saved = toggle.get("skill_state")
    if saved:
        for choice in choices:
            if _same_path(choice["path"], saved):
                return choice
    if not choices:
        raise ValueError("未找到安全的授权位置，请检查配置目录")
    if len(choices) == 1:
        return choices[0]
    # Deterministic fallback only; the dialog lists every choice and warning.
    for choice in choices:
        if choice["installed"] and choice["scopes"]:
            return choice
    for choice in choices:
        if choice["scopes"]:
            return choice
    return choices[0]


def shared_state(home):
    """The default state directory; UI callers should show state_choices()."""
    return Path(_select_choice(Path(home), state_choices(home))["path"])


def read_scopes(state):
    try:
        path = Path(state) / "scopes.json"
        store.reject_links(path)
        data = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_json(path, payload):
    _atomic_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _atomic_text(path, text):
    path = Path(path)
    store.reject_links(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent,
                                     prefix=path.name + ".", suffix=".tmp",
                                     delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_scopes(state, scopes, *, grant_id=None, expires_at=None, clear=False):
    state = Path(state)
    before = read_scopes(state)
    payload = dict(before)
    if clear:
        for key in ("grant_id", "expires_at", "models"):
            payload.pop(key, None)
    if grant_id is not None:
        if grant_id:
            payload["grant_id"] = grant_id
        else:
            payload.pop("grant_id", None)
    if expires_at is not None:
        if expires_at:
            payload["expires_at"] = expires_at
        else:
            payload.pop("expires_at", None)
    for key in ("folder", "gallery", "repo"):
        value = (scopes.get(key) or "").strip()
        if value:
            payload[key] = value
        else:
            payload.pop(key, None)
    if scopes.get("snapshot"):
        payload["snapshot"] = True
    else:
        payload.pop("snapshot", None)
    if payload == before:
        return payload
    _atomic_json(state / "scopes.json", payload)
    if any(before.get(key) != payload.get(key) for key in ("folder", "gallery", "repo")):
        for suffix in ("", "-journal", "-shm", "-wal"):
            try:
                Path(str(state / "files-v1.sqlite3") + suffix).unlink(missing_ok=True)
            except OSError:
                pass
    return payload


def read_toggle(home):
    try:
        path = Path(home) / TOGGLE_NAME
        store.reject_links(path)
        data = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def agent_exe():
    path = program_base() / "TraceFS-Agent.exe"
    if not path.is_file() and not getattr(sys, "frozen", False):
        candidate = program_base() / "work" / "studio" / "TraceFS-Agent.exe"
        if candidate.is_file():
            path = candidate
    return path.resolve() if path.is_file() else path


def build_prompt(agent, scopes, config_text):
    selected = []
    for key, label in (("folder", "文件夹"), ("gallery", "图库"), ("repo", "归档库")):
        value = scopes.get(key)
        if value:
            selected.append(f"- {label}（{TOOLS[key]}）：{value}")
    snapshot = bool(scopes.get("snapshot"))
    if snapshot:
        selected.append("- 允许建立快照（tracefs_snapshot_create）：授权文件夹 → 授权归档库")
    kind = "可建立快照的" if snapshot else "只读"
    tools_text = "可建立快照的工具和只读工具" if snapshot else "只读工具"
    bounds = ("只允许查询上述授权范围，并对已授权文件夹和归档库建立快照；"
              "不要删除、恢复、执行代码，不要写其它文件，也不要把查询结果发送到未授权位置。"
              if snapshot else
              "只允许查询上述授权范围；不要写文件、恢复、删除、执行代码，"
              "也不要把查询结果发送到未授权位置。")
    return f"""请把 TraceFS 的{kind} MCP 服务接入你当前使用的客户端，并实际验证一次。

MCP 服务信息：
- 传输方式：stdio
- 可执行文件：{agent}
- 授权范围：
{chr(10).join(selected)}
- 标准 mcpServers 配置片段（请按你客户端的配置格式转换）：
```json
{config_text.strip()}
```

请先读取你自己的 MCP 配置文件，按你的客户端格式添加名为 tracefs 的服务项；不要改动其它既有服务，不要猜测配置文件位置。如果无法确定配置位置或你的客户端不支持 MCP，请先说明你的客户端和配置位置，再给出需要我手动执行的步骤。

添加后重新连接，确认出现上述授权范围对应的{tools_text}，并执行一次验证。{bounds}如果已经存在名为 tracefs 的服务，请先核对命令和参数与本说明一致后再更新。

请保留 --managed 标识，不要替换成目录参数。每次调用都会核对桌面授权。关闭受管 MCP 或授权到期后，旧配置无法继续调用。单独手动指定路径的服务需在其客户端中停用。
"""


def status(home, skill_state=""):
    home = Path(home)
    choices = state_choices(home)
    selected = _select_choice(home, choices, skill_state)
    state = Path(selected["path"])
    scopes = read_scopes(state)
    toggle = read_toggle(home)
    active = _same_path(state, toggle.get("skill_state"))
    expires_at = scopes.get("expires_at", "")
    configured = active and toggle.get("enabled") is True
    legacy = configured and not toggle.get("grant_id")
    enabled = False
    if configured and not legacy:
        try:
            managed_scopes(home, toggle.get("grant_id"))
            enabled = True
        except (OSError, ValueError):
            pass
    prompt_path = home / PROMPT_NAME
    config_path = home / CONFIG_NAME
    prompt = ""
    config = ""
    if enabled:
        try:
            store.reject_links(prompt_path)
            prompt = prompt_path.read_text(encoding="utf8")
        except (OSError, ValueError):
            prompt = ""
        try:
            store.reject_links(config_path)
            config = config_path.read_text(encoding="utf8")
        except (OSError, ValueError):
            config = ""
    return {
        "enabled": enabled,
        "configured": configured,
        "legacy": legacy,
        "expires_at": expires_at if isinstance(expires_at, str) else "",
        "expired": _expired(expires_at),
        "has_scopes": any(scopes.get(k) for k in SCOPE_KEYS),
        "scopes_file": str(state / "scopes.json"),
        "scopes": {**{key: scopes.get(key, "") for key in ("folder", "gallery", "repo")},
                   "snapshot": scopes.get("snapshot") is True},
        "agent_exe": str(agent_exe()),
        "prompt_path": str(prompt_path),
        "config_path": str(config_path),
        "prompt": prompt,
        "config": config,
        "written_at": toggle.get("written_at", ""),
        "skill_state": str(state),
        "states": [{
            "path": choice["path"], "label": choice["label"],
            "installed": choice["installed"], "exists": choice["exists"],
            "managed": bool(toggle.get("enabled") and toggle.get("grant_id")
                            and _same_path(choice["path"], toggle.get("skill_state"))),
        } for choice in choices],
        "multiple": len(choices) > 1,
    }


def handle(home, action, **args):
    """Dispatch the desktop MCP switch actions without involving Session."""
    if action == "status":
        return status(home, skill_state=args.get("skill_state", ""))
    if action == "save":
        return save(home, enabled=args.get("enabled") is True,
                    folder=args.get("folder", ""), gallery=args.get("gallery", ""),
                    repo=args.get("repo", ""), skill_state=args.get("skill_state", ""),
                    snapshot=args.get("snapshot") is True,
                    duration_minutes=args.get("duration_minutes", -1))
    if action == "revoke":
        return revoke(home, args.get("skill_state"), args.get("target"))
    raise ValueError("不支持该 Agent 接入操作")


def _publish(home, toggle):
    """Publish an active grant last. Disable it before removing any generated text."""
    if toggle["enabled"]:
        agent = toggle["agent_exe"]
        args = ["--managed", toggle["grant_id"]]
        config = json.dumps({"mcpServers": {"tracefs": {"command": agent, "args": args}}},
                            ensure_ascii=False, indent=2) + "\n"
        _atomic_text(home / CONFIG_NAME, config)
        _atomic_text(home / PROMPT_NAME, build_prompt(agent, toggle["scopes"], config))
    _atomic_json(home / TOGGLE_NAME, toggle)
    if not toggle["enabled"]:
        for name in (PROMPT_NAME, CONFIG_NAME):
            (home / name).unlink(missing_ok=True)


def _disable(home, state):
    _publish(home, dict(enabled=False, skill_state=str(state),
                        written_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))


def revoke(home, skill_state, target):
    """Revocation must work offline even if a directory or Agent has disappeared."""
    if not skill_state or target not in ("managed", "snapshot", "all"):
        raise ValueError("请选择授权位置及要撤销的权限")
    home = Path(home)
    state = _state_path(home, skill_state)
    _select_choice(home, state_choices(home), str(state))
    toggle = read_toggle(home)
    active = _same_path(state, toggle.get("skill_state")) and toggle.get("enabled") is True
    if target == "managed" and not active:
        raise ValueError("此位置没有启用受管 MCP")
    if target == "snapshot":
        scopes = read_scopes(state)
        scopes.pop("snapshot", None)
        _atomic_json(state / "scopes.json", scopes)
        if active and toggle.get("grant_id") and isinstance(toggle.get("scopes"), dict):
            toggle["scopes"]["snapshot"] = False
            _publish(home, toggle)
    else:
        if target == "all":
            write_scopes(state, {}, clear=True)
        if active:
            _disable(home, state)
    return status(home, skill_state=str(state))


def save(home, *, enabled, folder="", gallery="", repo="", skill_state="",
         snapshot=False, duration_minutes=-1):
    from .agent import AgentScope
    from .visual import VisualSession

    home = Path(home)
    choices = state_choices(home)
    selected = _select_choice(home, choices, skill_state)
    state = Path(selected["path"])
    previous = read_scopes(state)
    expires_at = _expiry(duration_minutes, previous)
    if enabled and _expired(expires_at):
        raise ValueError("授权已过期或有效期无效，请重新选择授权时长")
    scopes = {key: (value or "").strip() for key, value in
              (("folder", folder), ("gallery", gallery), ("repo", repo))}
    scopes["snapshot"] = snapshot is True
    if enabled and not any(scopes[key] for key in ("folder", "gallery", "repo")):
        raise ValueError("启用 Agent 接入前，至少选择一个授权范围")
    if snapshot and not (scopes.get("folder") and scopes.get("repo")):
        raise ValueError("允许建立快照需要同时授权文件夹和归档库")
    toggle = read_toggle(home)
    if not enabled and _same_path(state, toggle.get("skill_state")):
        _disable(home, state)
    agent = agent_exe() if enabled else None
    if agent is not None and not agent.is_file():
        raise ValueError("找不到 TraceFS-Agent.exe，请确认它和 TraceFS.exe 在同一目录")
    if any(scopes.values()):
        scope = AgentScope(
            folder=scopes["folder"] or None,
            gallery=scopes["gallery"] or None,
            repo=scopes["repo"] or None,
            home=home,
            allow_snapshot=scopes["snapshot"],
        )
        if scope.gallery and not VisualSession(home, gallery=scope.gallery).db_path().is_file():
            raise ValueError("请先在桌面版为选中的图库建立视觉索引")
        resolved = {key: str(getattr(scope, key)) if getattr(scope, key) else ""
                    for key in ("folder", "gallery", "repo")}
        resolved["snapshot"] = scopes["snapshot"]
        grant = secrets.token_hex(16) if enabled else ""
        write_scopes(state, resolved, grant_id=grant, expires_at=expires_at)
        scopes = resolved
    if enabled:
        _publish(home, dict(enabled=True, grant_id=grant, skill_state=str(state),
                            scopes=scopes, expires_at=expires_at, agent_exe=str(agent),
                            written_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return status(home, skill_state=str(state))
