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

from .visual_install import program_base

TOGGLE_NAME = "mcp-toggle.json"
PROMPT_NAME = "mcp-prompt.txt"
CONFIG_NAME = "mcp-config.json"
SKILL_CANDIDATES = (
    ".agents/skills/tracefs",
    ".claude/skills/tracefs",
    ".cursor/skills/tracefs",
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


def shared_state(home):
    """Find the Skill state directory that owns scopes.json."""
    home = Path(home)
    root = home / "skills"
    if root.is_dir():
        states = []
        for target in root.glob("*/scopes.json"):
            try:
                states.append((target.stat().st_mtime_ns, target.parent))
            except OSError:
                pass
        if states:
            return max(states, key=lambda item: item[0])[1]
        directories = []
        for target in root.iterdir():
            if target.is_dir():
                try:
                    directories.append((target.stat().st_mtime_ns, target))
                except OSError:
                    pass
        if directories:
            return max(directories, key=lambda item: item[0])[1]
    for candidate in SKILL_CANDIDATES:
        path = Path.home() / candidate
        if path.is_dir():
            return root / skill_identity(path)
    return root / skill_identity(Path.home() / SKILL_CANDIDATES[0])


def read_scopes(state):
    try:
        data = json.loads((Path(state) / "scopes.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf8")
    temporary.replace(path)


def write_scopes(state, scopes):
    state = Path(state)
    payload = read_scopes(state)
    for key in ("folder", "gallery", "repo"):
        value = (scopes.get(key) or "").strip()
        if value:
            payload[key] = value
        else:
            payload.pop(key, None)
    _atomic_json(state / "scopes.json", payload)
    for suffix in ("", "-journal", "-shm", "-wal"):
        Path(str(state / "files-v1.sqlite3") + suffix).unlink(missing_ok=True)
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
    return f"""请把 TraceFS 的只读 MCP 服务接入你当前使用的客户端，并实际验证一次。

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

添加后重新连接，确认出现上述授权范围对应的只读工具，并执行一次只读查询验证。只允许查询上述授权范围；不要写文件、恢复、删除、执行代码，也不要把查询结果发送到未授权位置。如果已经存在名为 tracefs 的服务，请先核对命令和参数与本说明一致后再更新。
"""


def status(home):
    home = Path(home)
    state = shared_state(home)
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
        "skill_state": str(state),
        "scopes_file": str(state / "scopes.json"),
        "scopes": {key: scopes.get(key, "") for key in ("folder", "gallery", "repo")},
        "agent_exe": str(agent_exe()),
        "prompt_path": str(prompt_path),
        "config_path": str(config_path),
        "prompt": prompt,
        "config": config,
        "written_at": toggle.get("written_at", ""),
    }


def save(home, *, enabled, folder="", gallery="", repo=""):
    from .agent import AgentScope
    from .visual import VisualSession

    home = Path(home)
    state = shared_state(home)
    scopes = {key: (value or "").strip() for key, value in
              (("folder", folder), ("gallery", gallery), ("repo", repo))}
    if enabled and not any(scopes.values()):
        raise ValueError("启用 Agent 接入前，至少选择一个授权范围")
    if any(scopes.values()):
        scope = AgentScope(
            folder=scopes["folder"] or None,
            gallery=scopes["gallery"] or None,
            repo=scopes["repo"] or None,
            home=home,
        )
        if scope.gallery and not VisualSession(home, gallery=scope.gallery).db_path().is_file():
            raise ValueError("请先在桌面版为选中的图库建立视觉索引")
        resolved = {key: str(getattr(scope, key)) if getattr(scope, key) else ""
                    for key in ("folder", "gallery", "repo")}
        write_scopes(state, resolved)
        scopes = resolved
    prompt_path = home / PROMPT_NAME
    config_path = home / CONFIG_NAME
    if enabled:
        agent = agent_exe()
        if not agent.is_file():
            raise ValueError("找不到 TraceFS-Agent.exe，请确认它和 TraceFS.exe 在同一目录")
        args = []
        for key in ("folder", "gallery", "repo"):
            if scopes.get(key):
                args.extend(["--" + key, scopes[key]])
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
    return status(home)
