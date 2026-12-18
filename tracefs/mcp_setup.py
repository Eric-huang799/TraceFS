"""Desktop MCP prompt generation and the Skill's shared scope storage.

The desktop switch never edits a client's MCP configuration. It stores the
selected scopes in the same JSON file the TraceFS Skill uses, then writes a
copy-paste prompt and a small ``mcpServers`` snippet that the user's own Agent
can adapt to whichever client it is running in.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .visual_install import program_base

TOGGLE_NAME = "mcp-toggle.json"
PROMPT_NAME = "mcp-prompt.txt"
CONFIG_NAME = "mcp-config.json"
SKILL_CANDIDATES = (
    ".agents/skills/tracefs",
    ".claude/skills/tracefs",
    ".cursor/skills/tracefs",
    ".codex/skills/tracefs",
)
TOOLS = {
    "folder": "tracefs_find_files",
    "gallery": "tracefs_search_images",
    "repo": "tracefs_search_archive、tracefs_trace_output",
}


def skill_identity(skill_dir):
    return hashlib.sha256(
        os.path.normcase(str(Path(skill_dir).resolve())).encode()
    ).hexdigest()[:24]


def _same_path(left, right):
    if not left or not right:
        return False
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(str(Path(right).resolve()))


def state_choices(home):
    """List every Skill authorization file that could own this shared scope.

    We deliberately do not use directory mtimes: a write updates mtime and
    would make the "winner" self-reinforcing.  Installed Skill copies and all
    existing scopes files are listed instead; unknown cache-only directories
    are not treated as authorization state.
    """
    home = Path(home)
    root = home / "skills"
    found = {}

    def add(path, label, installed=False):
        path = Path(path)
        key = os.path.normcase(str(path.resolve()))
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
    if saved:
        saved_path = Path(saved)
        try:
            inside = saved_path.resolve().parent == root.resolve()
        except OSError:
            inside = False
        if inside and saved_path.is_dir():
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
        data = json.loads((Path(state) / "scopes.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent,
                                     prefix=path.name + ".", suffix=".tmp",
                                     delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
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


def write_scopes(state, scopes):
    state = Path(state)
    before = read_scopes(state)
    payload = dict(before)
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
        data = json.loads((Path(home) / TOGGLE_NAME).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def agent_exe():
    path = program_base() / "TraceFS-Agent.exe"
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

本提示词只是接入说明，不是访问控制；真正生效的授权范围以启动参数为准。关闭桌面开关不会断开已经接入的客户端，也不会撤销 Skill 的 scopes.json。
"""


def status(home, skill_state=""):
    home = Path(home)
    choices = state_choices(home)
    selected = _select_choice(home, choices, skill_state)
    state = Path(selected["path"])
    scopes = read_scopes(state)
    toggle = read_toggle(home)
    enabled = bool(toggle.get("enabled"))
    prompt_path = home / PROMPT_NAME
    config_path = home / CONFIG_NAME
    prompt = ""
    config = ""
    if enabled:
        try:
            prompt = prompt_path.read_text(encoding="utf8")
        except OSError:
            prompt = ""
        try:
            config = config_path.read_text(encoding="utf8")
        except OSError:
            config = ""
    return {
        "enabled": enabled,
        "scopes_file": str(state / "scopes.json"),
        "scopes": {**{key: scopes.get(key, "") for key in ("folder", "gallery", "repo")},
                   "snapshot": bool(scopes.get("snapshot"))},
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
        } for choice in choices],
        "multiple": len(choices) > 1,
    }


def handle(home, action, **args):
    """Dispatch the desktop MCP switch actions without involving Session."""
    if action == "status":
        return status(home, skill_state=args.get("skill_state", ""))
    if action == "save":
        return save(home, enabled=bool(args.get("enabled")),
                    folder=args.get("folder", ""), gallery=args.get("gallery", ""),
                    repo=args.get("repo", ""), skill_state=args.get("skill_state", ""),
                    snapshot=bool(args.get("snapshot")))
    raise ValueError("不支持该 Agent 接入操作")


def save(home, *, enabled, folder="", gallery="", repo="", skill_state="",
         snapshot=False):
    from .agent import AgentScope
    from .visual import VisualSession

    home = Path(home)
    choices = state_choices(home)
    selected = _select_choice(home, choices, skill_state)
    state = Path(selected["path"])
    scopes = {key: (value or "").strip() for key, value in
              (("folder", folder), ("gallery", gallery), ("repo", repo))}
    scopes["snapshot"] = bool(snapshot)
    if enabled and not any(scopes[key] for key in ("folder", "gallery", "repo")):
        raise ValueError("启用 Agent 接入前，至少选择一个授权范围")
    if snapshot and not (scopes.get("folder") and scopes.get("repo")):
        raise ValueError("允许建立快照需要同时授权文件夹和归档库")
    agent = agent_exe() if enabled else None
    if agent is not None and not agent.is_file():
        raise ValueError("找不到 TraceFS-Agent.exe，请确认它和 TraceFS.exe 在同一目录")
    if any(scopes.values()):
        scope = AgentScope(
            folder=scopes["folder"] or None,
            gallery=scopes["gallery"] or None,
            repo=scopes["repo"] or None,
            home=home,
            allow_snapshot=snapshot,
        )
        if scope.gallery and not VisualSession(home, gallery=scope.gallery).db_path().is_file():
            raise ValueError("请先在桌面版为选中的图库建立视觉索引")
        resolved = {key: str(getattr(scope, key)) if getattr(scope, key) else ""
                    for key in ("folder", "gallery", "repo")}
        resolved["snapshot"] = snapshot
        write_scopes(state, resolved)
        scopes = resolved
    prompt_path = home / PROMPT_NAME
    config_path = home / CONFIG_NAME
    if enabled:
        args = []
        for key in ("folder", "gallery", "repo"):
            if scopes.get(key):
                args.extend(["--" + key, scopes[key]])
        if snapshot:
            args.append("--allow-snapshot")
        config = json.dumps(
            {"mcpServers": {"tracefs": {"command": str(agent), "args": args}}},
            ensure_ascii=False, indent=2) + "\n"
        prompt = build_prompt(agent, scopes, config)
        home.mkdir(parents=True, exist_ok=True)
        temp = prompt_path.with_suffix(prompt_path.suffix + ".tmp")
        temp.write_text(prompt, encoding="utf8")
        temp.replace(prompt_path)
        temp = config_path.with_suffix(config_path.suffix + ".tmp")
        temp.write_text(config, encoding="utf8")
        temp.replace(config_path)
    else:
        prompt_path.unlink(missing_ok=True)
        config_path.unlink(missing_ok=True)
    _atomic_json(home / TOGGLE_NAME, {
        "enabled": bool(enabled),
        "skill_state": str(state),
        "scopes_file": str(state / "scopes.json"),
        "agent_exe": str(agent_exe()) if enabled else "",
        "prompt_path": str(prompt_path) if enabled else "",
        "config_path": str(config_path) if enabled else "",
        "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    return status(home, skill_state=str(state))
