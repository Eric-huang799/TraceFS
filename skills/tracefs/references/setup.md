# 为当前 Agent 安装 TraceFS

目标是在 Windows 本机用一份 Agent Skill 直接调用 TraceFS Python 核心。用户只需给出希望查询的目录。安装时不编译程序、不配置 MCP 服务、不下载模型、不修改其他 Agent。

## 1. 放置 Skill

确认当前客户端能够运行本机命令，并有可用的 Windows Python 3.12。可用 `py -3.12`、`python` 或已验证的解释器绝对路径。若只有网页对话或远程命令环境，说明需要切换到本机 Agent，不要上传用户目录。没有 Python 时先说明依赖，未经同意不改系统环境。

从 [Eric-huang799/TraceFS](https://github.com/Eric-huang799/TraceFS) 的 `main` 分支获取 [skills/tracefs](https://github.com/Eric-huang799/TraceFS/tree/main/skills/tracefs) 整个目录。可以使用客户端内置的 GitHub Skill 安装器，或取仓库到临时目录，仅复制 `skills/tracefs` 到客户端实际发现 Skill 的位置。保留仓库根目录供下一步使用。GitHub 网页打不开时可用 [仓库压缩包](https://codeload.github.com/Eric-huang799/TraceFS/zip/refs/heads/main)。

| 当前客户端 | 个人安装目录 |
| --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `~/.agents/skills/tracefs/`，已有安装器时沿用其实际目标 |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/tracefs/` |
| [Cursor](https://cursor.com/docs/context/skills) | `~/.cursor/skills/tracefs/` |
| 其他 Agent | 按当前客户端的 Agent Skills 规范放置，或保留独立目录按需调用脚本 |

只安装到用户选择的客户端。已存在同名 Skill 时检查来源和本地改动，内容一致则复用，有冲突先确认。安装目录下应直接有 `SKILL.md`、`agents/openai.yaml`、完整的 `scripts/` 和本说明。脚本包括 `run.py`、`connection.py`、`file_index.py`、`desktop_index.py`。在同一位置升级可保留原授权。

## 2. 确认范围

如果用户已经指定用途和路径，直接使用。否则一次问清希望查哪个本机文件夹，以及是否还要使用已建索引的图库或归档库。只设置选中的项，至少一项。不要默认使用整盘、用户主目录或将图库权限扩展为文件搜索权限。

| 用户需要 | 传给 `setup` 的参数 |
| --- | --- |
| 查找文件名、路径、后缀 | `--folder` 指向现有文件夹，包含子目录 |
| 按画面或参考图搜索 | `--gallery` 指向同一 Windows 用户在桌面版中已建立视觉索引的文件夹 |
| 查归档、追溯脚本和运行 | `--repo` 直接指向含 `catalog.sqlite3` 的归档库 |
| 允许 Agent 建立快照 | 同时提供 `--folder` 和 `--repo`，再加 `--snapshot` |

## 3. 连接源码

用已确认的实际绝对路径替换示例。`$tool` 指向**安装后**的脚本。`$core` 指向含 `tracefs/` 的仓库根目录，或指向下文的官方源码 ZIP。可在脚本外使用适合该客户端的参数数组。不要把参数拼成可执行字符串。

```powershell
$tool = Join-Path $skillDir 'scripts\run.py'
python -I -S -B -X utf8 $tool setup --core $core --folder $folder
python -I -S -B -X utf8 $tool status
```

当用户仅授权了图库或归档时，去掉 `--folder $folder`，改传相应参数。所有选定范围在一次 `setup` 中给出。已有范围相同可重复执行。更换授权需要用户明确确认全部新范围后加 `--replace`，未列出的旧范围将取消。

- 省略 `--core` 时自动复用本安装的已校验核心，或检查仓库及桌面 `TraceFS` 源码。独立便携版用户若缺源码，由 Agent 从 [官方 v1.1.3beta 源码包](https://github.com/Eric-huang799/TraceFS/releases/download/v1.1.3beta/TraceFS-1.1.3beta-source.zip) 取回 ZIP，将其绝对路径作为 `--core`。脚本会校验源码包和核心内容，只缓存 Python 代码与模型配置。校验失败就停止，不跳过检查。
- `images` 使用桌面版已有的视觉索引和本机推理环境。需要时在 `setup` 增加 `--models` 指向含 `Qwen3-VL-Embedding-2B` 的目录，可用 `TRACEFS_VISUAL_PYTHON` 指向已安装视觉依赖的解释器。若没有相应模型或索引，告知用户[准备步骤](https://github.com/Eric-huang799/TraceFS/blob/main/docs/local-ai.md)，仅继续已获授权且可用的功能。首次图像查询应留出模型加载时间。
- 只有用户明确同意把授权文件夹归档到授权归档库时，才加 `--snapshot`。它只增加建立本地快照的能力，不增加删除、GC、恢复或执行代码的能力；`snapshot` 工具仍受维护锁和 64 MiB 规则约束。

## 4. 验证并交付

`status` 仅列出授权的工具和核心版本。用已获授权的工具至少执行一次真实查询。只展示检查结论，不粘贴无关的文件名。可按实际范围选择以下检查。

- `files` 或 `archive` 查询一个随机文件名，设 `--limit 1`，成功返回 `items`、`total` 即可，零条命中也正常。首次文件检索要建立索引，大目录请留出时间。平时 `files` 默认最多返回 50 条，翻页沿用原查询与返回的偏移量。
- `trace` 可用 64 个零组成的摘要做只读检查，或使用用户选定的归档摘要。
- `images` 运行一次有画面描述的查询，核对返回的结构和后缀。仅安装成功、索引为空或模型加载失败时，不宣称视觉搜索已通过。
- 只有已用 `--snapshot` 授权时，才用 `snapshot` 建立一次本地快照；核对返回的 `label`、`files` 和跳过统计，不要把快照说成删除或恢复。

告知用户安装位置、验证通过的功能、无法使用的功能及原因。若客户端需要重新加载 Skill，说明重新载入方法。提供一条符合已授权范围的自然语言示例。

## 撤销

用户要求断开时，在删除 Skill 目录之前调用 `python -I -S -B -X utf8 $tool disconnect`。这会移除本次安装的目录授权和文件名索引，保留桌面数据和核心缓存。只有用户明确要求卸载时才移除相应的 Skill 目录。授权配置和未加密的文件名索引位于当前 Windows 用户的 `%LOCALAPPDATA%\TraceFS\skills`，按安装路径区分。移动 Skill 后需重新连接。
