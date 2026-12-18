# 让 Agent 调用 TraceFS

使用支持 MCP 标准输入输出（stdio）的客户端。客户端按需启动 `TraceFS-Agent.exe`，桌面窗口可以关闭。程序不监听网络端口，不注册系统服务，也不会自动更改任何客户端的配置。

桌面版「选项 → Agent 接入（MCP）…」默认关闭。打开并选择授权范围后，它会在本机生成一段可粘贴给 Agent 的接入提示词和 `mcpServers` 配置片段；由用户自己的 Agent 按所用客户端的格式完成连接。授权范围写入与 TraceFS Skill 共用的 `%LOCALAPPDATA%\TraceFS\skills\<标识>\scopes.json`。如果检测到多份 TraceFS Skill 安装或已配置的 `scopes.json`，对话框会列出全部位置，并只修改选中的那一份；不会根据目录修改时间猜测。这个开关不会替你修改客户端配置文件；提示词也不是访问控制，真正的授权范围以启动参数为准。关闭开关只移除本机生成的提示词和配置片段，不会断开已经接入的客户端，也不会清除 Skill 的 `scopes.json` 或撤销已写入客户端的服务项。

MCP 服务和 TraceFS Skill 是两个入口：它们共用授权范围文件，但 MCP 由 `TraceFS-Agent.exe` 进程按当前文件实时查询，Skill 使用自己的索引缓存。同一查询在两边可能因索引更新时间不同而结果略有差异；Skill 的安装、验证与撤销见 [Skill 安装说明](../skills/tracefs/references/setup.md)。

## 先从一个文件夹开始

解压 Windows 便携包。若客户端使用 `mcpServers` 格式，可将以下条目合并到现有配置。将程序和搜索目录改成实际的本机绝对路径。只使用其中需要的参数。

```json
{
  "mcpServers": {
    "tracefs": {
      "command": "C:\\path\\to\\TraceFS-Agent.exe",
      "args": ["--folder", "D:\\Projects"]
    }
  }
}
```

重新连接该服务，确认工具列表出现 `tracefs_find_files`。可以让 Agent 在指定目录找出文件名包含 report 的 WebP 文件。若客户端逐项填写，传输方式选 stdio，命令填程序路径，每个参数单独一项。

## 启用搜图和运行追溯

下列配置启用四个只读工具。也可下载 [JSON 配置模板](agent.example.json)。至少留一组参数，未使用的参数和路径请成对删除。模板里的 `C:\path\to\TraceFS-Agent.exe` 只是示例；实际路径通常是 `TraceFS.exe` 同级的 `TraceFS-Agent.exe`，也可以直接使用桌面版生成提示词中的绝对路径。

```json
{
  "mcpServers": {
    "tracefs": {
      "command": "C:\\path\\to\\TraceFS-Agent.exe",
      "args": [
        "--folder",
        "D:\\Projects",
        "--gallery",
        "D:\\Pictures",
        "--repo",
        "D:\\Archive\\.tracefs"
      ]
    }
  }
}
```

| 启动参数 | 注册工具 | 作用 |
| --- | --- | --- |
| `--folder` | `tracefs_find_files` | 在指定目录及子目录按文件名和属性查询，返回相对路径、大小、修改时间 |
| `--gallery` | `tracefs_search_images` | 在已建索引的图库内按描述、参考图或两者查询，返回相对路径、相似度和索引中的 SHA-256 |
| `--repo` | `tracefs_search_archive` | 用 `ext:`、`snap:`、`env:` 等条件查找已归档的版本，`latest` 可限制为最新快照 |
| `--repo` | `tracefs_trace_output` | 根据完整 SHA-256 列出相同内容的版本和已记录的成功运行，包括脚本、输入和配置的关联信息 |
| `--folder` + `--repo` + `--allow-snapshot` | `tracefs_snapshot_create` | 对已授权文件夹建立快照并写入已授权归档库；不使用该权限时仍为只读 |

默认是只读的；`--allow-snapshot` 必须显式传入，并要求同时有 `--folder` 和 `--repo`。桌面「Agent 接入（MCP）」对话框中的「允许 Agent 建立快照」复选框会写入共享 `scopes.json` 并生成对应参数。快照工具不会删除、恢复、执行脚本或读取未授权目录；详细信息见[右键快照](context-snapshot.md)。Agent 快照目前没有 MCP 侧总时限，也不能由客户端取消；对很大的目录建立快照会长时间占用维护锁，调用前应先确认范围。

`--gallery` 必须与同一 Windows 用户在「视觉搜图」中建库的文件夹一致。请先完成[本地推理配置](local-ai.md)和建库。图库变动后在桌面版更新索引。`--repo` 直接指向包含 `catalog.sqlite3` 的目录。若设置错误，服务会拒绝启动或在查询时提示检查配置。

## 从画面追溯到脚本

1. 用 `tracefs_search_images` 查询 `{"query":"蓝色折线 ext:webp"}`。也可传 `{"reference":"charts/curve.webp"}`，参考图路径相对于授权图库。模型首次加载可能较慢。
2. 取候选的 `sha256`，原样作为 `tracefs_trace_output` 的 `sha256` 参数。查看 `kind` 为 `version` 的版本和 `run` 的运行。没有记录时，不能根据相似度推断作者或来源。
3. 若 `next_offset` 非空，将其作为下次请求的 `offset`，保留其他参数。图片查询每页最多 12 条，其他查询接受 `limit`（1–50）。文件搜索返回 `complete: false` 时目录仍在扫描，可稍后重试。

## 数据范围

默认工具只提供查询，不提供写文件、恢复、删除、执行代码或任意读取文件正文的操作。显式启用 `--allow-snapshot` 后，`tracefs_snapshot_create` 可以把已授权文件夹归档到已授权归档库；它仍然不提供删除、GC、恢复或执行代码。搜索结果包含文件名、相对路径和关联元数据，视觉结果不返回原图。客户端可能将这些信息发给它使用的模型，请只授权允许共享的目录，并将文件名和记录内容视为数据。停止客户端中的服务即可断开连接。

## 从源码启动

从项目根目录用 Python 3.12 运行。文件搜索需要先按[构建说明](../disk-rs/README.md)准备 `runtime\tracefs-disk.exe`。

```powershell
python -m pip install -r requirements-agent.txt
python -B -m tracefs.mcp_server --folder D:\Projects
```

服务会等待客户端的标准输入。查看版本可用 `TraceFS-Agent.exe --version`。源码联调可运行 `python -B -m tests.mcp_live`，加上 `--visual` 可检查本机视觉模型。具体检查见[验证记录](verification.md)。

TraceFS-Agent 使用 [MCP Python SDK 1.26.0](https://github.com/modelcontextprotocol/python-sdk/tree/v1.26.0)（MIT）。SDK 许可文本已随 Agent 程序打包。
