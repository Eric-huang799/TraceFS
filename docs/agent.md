# 让 Agent 调用 TraceFS

`TraceFS-Agent.exe` 支持一次性 JSON 命令和 MCP 标准输入输出（stdio）。独立内核包可直接使用，无需安装桌面版或常驻服务。程序不监听网络端口，不会自动更改客户端配置。初次使用可以先打开 PowerShell，在安装目录查看本机允许的功能。

```powershell
.\TraceFS-Agent.exe cli edition
.\TraceFS-Agent.exe cli --help
.\TraceFS-Agent.exe cli --folder 'D:\Projects' edition
.\TraceFS-Agent.exe cli --folder 'D:\Projects' files 'report ext:pdf'
```

## 内核档位和硬件限制

四种内核共用同一套 MCP 和 CLI。保留程序旁的 `TraceFS.edition.json`。`edition` 是安装名称，`recommended` 是本机建议档，`tier` 用对应的桌面档名表示实际运行限制。选择较高档后，显存、系统内存或 CUDA 条件不足时仍会降低资源用量。硬件检测失败或标记损坏时关闭视觉。单独运行没有档位标记的发行版 EXE 时，按本机检测结果选择。

| 内核 | 对应桌面档 | 本机视觉 | 显式准备 Qwen |
| --- | --- | --- | --- |
| Lydix | Lydian | 按需使用，可在 MCP 会话中保留模型 | 硬件允许时可用 |
| Ionix | Ionian | 按显存限制批量，空闲时释放 | 硬件允许时可用 |
| Dorix | Dorian | 复用已有模型，CPU 单张处理，用完释放 | 关闭 |
| Locrix | Locrian | 关闭 | 关闭 |

以 `visual` 和 `qwen_download` 的实际值为准。`available_tools` 列出本档可提供的 MCP 工具，`tools` 列出本次授权实际启用的工具。未传授权参数时，后者为空。只有快照单独获准才会出现快照工具。MCP 握手也会说明安装名、实际运行档和当前工具。

## 独立使用归档库

将路径换为本机固定磁盘上的绝对路径。所有授权参数都放在命令之前。归档库与工作目录不能相互包含。用已有库时跳过初始化，库目录中应有 `catalog.sqlite3`。

```powershell
# 只需初始化一次。目标必须是空目录或新目录
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' init

# 明确允许本次写入。省略 --label 时会自动命名
.\TraceFS-Agent.exe cli --folder 'D:\Projects' --repo 'D:\Archive\.tracefs' --allow-snapshot snapshot --label V1

# 只读查询并从摘要追溯已登记的版本和成功运行
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' archive 'report ext:pdf' --latest
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' trace '<完整的 64 位 SHA-256>'
```

文件名检索临时扫描授权目录，命令结束后释放临时索引。返回 `complete: false` 时可增大 `files --wait-seconds` 的等待秒数，默认 60，最长 3600。归档查询的 `path:` 只匹配快照中的相对路径。快照使用尽力采集，创建后请检查 `skipped` 和 `index_only`，分别表示跳过的项目和只保存摘要的文件数。系统异常详情仅保留在本机归档记录中。

## 独立建图库与搜图

文件搜索、快照与追溯不依赖模型。搜索和建图库不会下载模型。`qwen_download` 为 `true` 时，只有在本机显式运行下面的命令才会准备视觉环境。该命令优先检查已有环境和权重，缺失时可能联网下载约 4.27 GB 模型及便携运行时。运行前请确认网络和磁盘余量。

```powershell
.\TraceFS-Agent.exe cli setup-visual
```

已有模型可跳过此步。Dorix 可通过当前 PowerShell 会话的 `$env:TRACEFS_VISUAL_PYTHON` 指向可信的 Python 解释器，`$env:TRACEFS_VL_DIR` 指向本机已有的 Qwen3-VL-Embedding-2B 模型目录。环境版本和要求见[本地推理说明](local-ai.md)。

```powershell
.\TraceFS-Agent.exe cli --gallery 'D:\Pictures' index-images
.\TraceFS-Agent.exe cli --gallery 'D:\Pictures' images '蓝色折线 ext:webp'
.\TraceFS-Agent.exe cli --gallery 'D:\Pictures' images --reference 'charts/curve.webp'
```

图片变动后再次运行 `index-images`。此命令只接受单独的 `--gallery` 授权，在当前 Windows 用户的 `%LOCALAPPDATA%\TraceFS\visual-qwen2b-v1` 保存图片路径、摘要和向量，不修改原图或桌面版的已选目录。建立索引时请避免同时从另一进程更新同一图库。初始化归档、建图库和准备视觉环境都只能在本机显式运行，MCP 与 `--managed` 均不能触发。

## 从桌面授权与撤销

1. 打开「选项 → Agent 接入（MCP）…」，选择授权位置。只选择要共享的文件夹、已建索引的图库或归档库。默认只读，建立快照需要单独勾选并同时授权文件夹和归档库。
2. 选择有效期。可设为 1 小时、8 小时、24 小时、7 天，或长期有效。期限从保存时算起，受管 MCP 和配套新版 Skill 共用同一到期时间。即使桌面关闭或客户端重启，到期后后续调用也会被拒绝。
3. 勾选「允许受管 MCP 访问并生成配置」并保存。将配置或提示词复制到自己的客户端并重新连接，保留 `--managed` 及其标识。桌面端同时只维护一份有效的受管 MCP 配置。每次重新启用并保存都会更换标识，旧客户端需更新配置。可在「Agent 权限管理」中查看当前受管位置。

授权位置对应 `%LOCALAPPDATA%\TraceFS\skills\<标识>\scopes.json`。选择其他位置启用受管 MCP 会停用上一份受管 MCP 配置，其他位置的 Skill 授权保持原状。单独修改或断开 Skill 的共享范围可能使原受管 MCP 配置失效。重新接入前请重新核对所选位置和目录。

「选项 → Agent 权限管理…」提供三种操作，确认前请核对页面上的授权位置和路径。

| 操作 | 对已有受管 MCP 的影响 | 对该位置新版 Skill 的影响 |
| --- | --- | --- |
| 撤销快照许可 | 保留读取，拒绝后续快照请求 | 保留读取，禁止建快照 |
| 停用受管 MCP | 后续请求被拒绝，旧标识失效 | 保留原有权限及有效期 |
| 清除共享授权 | 停用对应受管 MCP，原标识失效 | 清除目录和快照授权，并尝试清除文件名索引 |

服务在每次调用时核对授权。撤销后，正在运行的客户端仍可能显示旧工具名称，重新连接即可刷新。已经开始的快照可能继续完成，已返回的数据无法收回。撤销授权不会删除用户文件或历史快照。

**旧版与手动配置需要单独停用。** 直接使用 `--folder`、`--gallery`、`--repo` 的服务和 CLI 均按启动参数授权。它们不读取桌面的有效期与撤销状态，不能与 `--managed` 混用。迁移时请先从客户端移除旧启动项并停止对应进程，再添加新配置。旧版 Skill 不认识到期时间，请更新后再使用限时授权。桌面授权控制 TraceFS 的这些入口，不会限制同一系统账号通过其他程序直接访问文件。

受管授权同样适用于一次性命令，例如 `TraceFS-Agent.exe cli --managed '<桌面生成的授权标识>' edition`。使用对应的查询命令或 `snapshot` 时，权限和到期时间与受管 MCP 一致。不能再添加 `--allow-snapshot`。

MCP 服务和 TraceFS Skill 是两个入口：它们共用授权范围文件，但 MCP 由 `TraceFS-Agent.exe` 进程按当前文件实时查询，Skill 使用自己的索引缓存。同一查询在两边可能因索引更新时间不同而结果略有差异；Skill 的安装、验证与撤销见单独分发的 Skill 目录下的 `references/setup.md`。

## 直接查询归档库

在解压目录打开 PowerShell，替换库路径、快照名、相对路径与摘要。以下命令各返回一份 JSON，可用 `--offset` 和 `--limit` 分页。它们与对应 MCP 工具共享只读查询逻辑，无需启动桌面版。

```powershell
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' diff V1 V2
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' history V2 src/plot.py
.\TraceFS-Agent.exe cli --repo 'D:\Archive\.tracefs' lineage '<完整的 64 位 SHA-256>' --direction upstream
```

## 手动配置单个文件夹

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

## 手动配置搜图和运行追溯

下列手动配置可启用七个只读工具。也可下载 [JSON 配置模板](agent.example.json)。至少留一组参数，未使用的参数和路径请成对删除。模板里的 `C:\path\to\TraceFS-Agent.exe` 仅作示例，实际路径通常是 `TraceFS.exe` 同级的 `TraceFS-Agent.exe`。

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
| `--repo` | `tracefs_compare_snapshots` | 指定 `before` 和 `after` 两个快照，可按 `kind` 筛选变更，移动为推断 |
| `--repo` | `tracefs_file_history` | 用 `label` 和相对路径 `path` 查看同一来源、同一路径的历史 |
| `--repo` | `tracefs_get_lineage` | 用完整 `sha256` 沿 `upstream` 或 `downstream` 方向查询一层已登记的成功运行 |
| `--folder` + `--repo` + `--allow-snapshot` | `tracefs_snapshot_create` | 对已授权文件夹建立快照并写入已授权归档库；不使用该权限时仍为只读 |

手动配置默认只读。必须显式传入 `--allow-snapshot` 且同时指定 `--folder`、`--repo` 才能建立快照。受管配置只使用桌面生成的 `--managed` 标识。快照工具不会删除、恢复、执行脚本或读取未授权目录，详细信息见[右键快照](context-snapshot.md)。Agent 快照目前没有 MCP 侧总时限，也不能由客户端取消。对很大的目录建立快照会长时间占用维护锁，调用前应先确认范围。

`--gallery` 必须与同一 Windows 用户用 CLI 或桌面版建库的文件夹一致。`visual` 为 `false` 时不会注册搜图工具。`--repo` 直接指向包含 `catalog.sqlite3` 的目录。若设置错误，服务会拒绝启动或在查询时提示检查配置。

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

服务会等待客户端的标准输入。查看版本可用 `TraceFS-Agent.exe --version`。源码联调可运行 `python -B -m tests.mcp_live`，加上 `--visual` 可检查本机视觉模型。另可用 `python -B -m tests.managed_mcp_live` 验证受管 MCP 在同一条 stdio 连接中撤销权限的效果。两类测试都可加 `--exe` 指向打包后的 Agent。具体检查见[验证记录](verification.md)。

TraceFS-Agent 使用 [MCP Python SDK 1.26.0](https://github.com/modelcontextprotocol/python-sdk/tree/v1.26.0)（MIT）。SDK 许可文本已随 Agent 程序打包。
