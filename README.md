# TraceFS

在本机按画面找图片，按文件内容追溯生成它的脚本、数据和历史版本。

[![已公开版本](https://img.shields.io/badge/release-v1.3.0-2f81f7)](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0)
[![Windows Python 测试](https://img.shields.io/badge/tests-403%20passing-2ea043)](docs/verification.md)
[![平台](https://img.shields.io/badge/platform-Windows%20x64-lightgrey)](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](docs/cli.md)
[![Rust](https://img.shields.io/badge/Rust-disk%20index-000000?logo=rust&logoColor=white)](disk-rs/README.md)
[![MCP](https://img.shields.io/badge/MCP-stdio-blueviolet)](docs/agent.md)
[![本地模型](https://img.shields.io/badge/AI-local%20%C2%B7%20offline-2ea043)](docs/local-ai.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**[下载 TraceFS 1.3.0 正式版 自动推荐安装器](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Auto-win-x64.exe)** · [全部安装包、源码与校验值](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0) · [上一版 v1.2.0beta1](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.2.0beta1)

## 选择下载

[**Auto**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Auto-win-x64.exe) 先检查本机配置，支持桌面和纯 Agent 两种安装方式。也可直接选择以下八个安装器之一。安装非推荐档位需要确认。桌面版附带 Agent，纯内核版支持 MCP 和 CLI。

| 电脑 | 桌面版 | 仅 Agent 内核 | 快照并发上限 | 视觉策略 |
| --- | --- | --- | ---: | --- |
| 高性能独显，显存 8 GiB 起 | [**Lydian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Lydian-win-x64.exe) | [**Lydix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Lydix-win-x64.exe) | 4 | 支持预热、驻留和较大批次 |
| 中低配独显，显存 4 至不足 8 GiB | [**Ionian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Ionian-win-x64.exe) | [**Ionix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Ionix-win-x64.exe) | 3 | 按需加载，缩小批次，空闲释放 |
| 核显轻薄本或显存不足 4 GiB | [**Dorian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Dorian-win-x64.exe) | [**Dorix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Dorix-win-x64.exe) | 2 | 仅用本地已有模型，CPU 单张处理 |
| 低内存或旧电脑 | [**Locrian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Locrian-win-x64.exe) | [**Locrix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Locrix-win-x64.exe) | 1 | 关闭视觉与模型下载，保留搜索、快照、追溯和 MCP |

Lydian 与 Ionian 的实际运行策略允许按需下载 Qwen，Dorian 与 Locrian 及对应内核关闭下载窗口和接口。安装包均不含模型。实际资源不足时自动降低上限，详见[档位规则](docs/editions.md)。

## 1.3.0 正式版更新

- **更快的小文件快照**。按生效档位并发处理最多 4、3、2 或 1 个文件，每个目录集中刷盘。大于 1 MiB 的文件一次处理一个。
- **大文件复制**。Windows 上达到 16 MiB 的普通本地文件在归档和恢复时尝试无缓冲写入。设备不支持时自动重试常规复制。默认单文件归档上限仍为 64 MiB，超出时只记录摘要。
- **后台保护**。Windows 正在替换状态文件时，遇到短暂的读取冲突会稍后重试。持续访问失败会明确报错。首次创建示例库也会重试临时占用的目录，遇到已有目标会停止。
- **校验与恢复**。保留每个新对象的刷盘与 SHA-256 回读校验。一份快照在一个事务里提交，恢复内容全部校验通过后才发布目标目录。已验证与 1.2.0beta1 读写同一测试库。

[性能数据](#性能) · [写入与取消机制](docs/reliability.md) · [使用说明](winbuild/package_docs/使用说明.md) · [命令行](docs/cli.md) · [受管 MCP](docs/agent.md)

## 30 秒看懂

|  |  |  |
| --- | --- | --- |
| ![按画面找图](docs/images/visual-search.png) | ![一张图反查来源](docs/images/trace.png) | ![右键随手快照](docs/images/context-menu.png) |
| **按画面找图**：输入文字描述或参考图，在本机图库里找相似图片 | **一张图反查来源**：按 SHA-256 找到生成它的脚本、输入数据和历史输出 | **右键随手快照**：不打开主程序，选中文件夹右键就建快照 |

## 架构

```mermaid
flowchart TB
    subgraph 入口["入口"]
        UI["桌面界面<br/>C# + WebView2"]
        CLI["命令行<br/>tracefs CLI"]
        CTX["右键快照<br/>C# 前端 + 隐藏 Worker"]
        MCP["MCP / Skill<br/>第三方 Agent · 默认只读"]
    end
    subgraph 核心["Python 核心 · 全部离线"]
        DISK["全盘搜索<br/>Rust disk-rs · NTFS 索引"]
        SNAP["快照与归档<br/>SHA-256 对象库 · SQLite catalog"]
        VIS["视觉搜图<br/>Qwen3-VL-Embedding-2B · 本地"]
        TRACE["追溯<br/>运行记录 · 脚本 / 数据 / 输出"]
    end
    UI --> DISK
    UI --> SNAP
    UI --> VIS
    UI --> TRACE
    CLI --> SNAP
    CLI --> TRACE
    CTX --> SNAP
    MCP --> DISK
    MCP --> VIS
    MCP --> TRACE
    MCP -.->|"显式 --allow-snapshot"| SNAP
    SNAP --> TRACE
    VIS --> TRACE
```

**目录**：[开始使用](#开始使用) · [右键快照](#右键快照) · [全磁盘搜索](#全磁盘搜索) · [按画面找图](#按画面找图) · [追溯和恢复](#追溯和恢复) · [作为 Agent 工具](#作为-agent-工具) · [隐私与边界](#隐私与边界) · [性能](#性能) · [验证与认证](#验证与认证) · [项目结构](#项目结构) · [源码与构建](#源码与构建)

## 开始使用

安装到新目录，桌面版双击 `TraceFS.exe`。普通文件搜索、归档、反查和恢复可以直接使用。桌面版需要 Windows x64、WebView2 和 .NET Framework 4.8。程序未签名，可按发布页的 `SHA256.txt` 核对下载文件。

| 手里的线索 | 从哪里开始 |
| --- | --- |
| 文件名、后缀、路径或日期 | 在「全磁盘」输入 `ext:webp`，也可组合关键词，例如 `report ext:png` |
| 画面描述、相近的图片 | 打开「视觉搜图」，输入描述或选择参考图，两者可以组合 |
| MATLAB 脚本或实验关键词 | 用「按线索找图」查看脚本提及的输出图片 |
| 改名后的原文件或 SHA-256 | 在归档库拖入副本或粘贴摘要，查看相同内容的历史版本和关联运行 |

## 右键快照

不想打开主程序时，可在 `TraceFS.exe` 同目录运行 `TraceFS-Snapshot.exe --register`，之后在资源管理器右键文件夹选择「用 TraceFS 建立快照」。右键入口是 C# 原生前端，显示 Windows 复制文件时的原生进度对话框和结果提示；快照核心由同目录的隐藏进程 `TraceFS-Snapshot-Worker.exe` 完成。不打开主窗口、不显示终端、不在任务栏显示按钮；完成后确认提示即可退出。说明与卸载方法见[右键快照](docs/context-snapshot.md)。

## 全磁盘搜索

在「全磁盘」按 `Ctrl + F` 输入关键词，可以组合文件名、路径、后缀、大小和修改日期。普通搜索使用本机文件索引，无需启动 AI 模型。查询没有固定总时限：引擎每秒报告已处理的查询条目数（同时附带后台索引进度供观察），只有查询自身连续 60 秒没有进度才判定卡住；后台索引变化不会掩盖卡住的查询。进程退出或报错会直接显示原因。

| 想找什么 | 在搜索框输入 |
| --- | --- |
| 名字含 report 的 WebP 图片 | `report ext:webp` |
| 实验结果目录里的 PNG 和 JPG 图片 | `path:"实验结果" ext:png;jpg` |
| 2026 年 6 月修改过的 MATLAB 脚本 | `ext:m dm:2026-06-01..2026-06-30` |
| 大于 1 GB 的文件，排除名称含 temp 的项目 | `file: size:>1gb !temp` |

`path:` 是对完整路径的子串匹配，不是精确等于该目录。记得实验名称却想不起图片名时，可以用「按线索找图」，结合脚本中提到的输出文件、目录和日期查找候选图片。

## 按画面找图

1. 支持下载的档位打开「视觉搜图」，按提示点击「下载并配置」。程序会先检查本机已有的 Miniconda/Anaconda 环境并优先复用；没有可用环境时下载约 148 MB 的便携运行时。模型约 4.27 GB，需单独下载。首次打开会在后台实际验证解释器，验证完成前「建立索引」保持禁用；验证结果按解释器文件状态和关键包文件缓存，失败时可点「重新验证」立即重探。也可按[本地推理说明](docs/local-ai.md)手动指定解释器和权重。
2. 在「视觉搜图」选择文件夹并建立索引。首次建库会读取目录及子目录中的图片。增删或修改图片后，点「更新索引」。建库会自动按显卡显存选择 batch 和图片预处理线程；显存不足时自动降低 batch 重试，状态区显示当前自动档位和实测速度。
3. 输入「蓝色折线，中间有一次回升 ext:webp」。后缀按文件名严格筛选，没有匹配的 WebP 文件就返回空结果。仅需按后缀查找时，直接用主搜索框即可。
4. 点开缩略图核对大图。点「返回结果」、右上角关闭按钮，或按 `Esc`、`Alt + ←` 回到原来的页码和滚动位置。筛选条件和结果列表会保留。

建库时模型为图片生成向量，同一内容只编码一次。查询时只需编码描述或参考图，再与符合条件的全部已收录向量比较，按相似度每页显示 12 张。路径、文件名和脚本内容不参与画面评分。索引未完成时结果为部分结果；改写后保留原大小和时间的文件可能漏更新，可移除索引后重建。已收录的参考图直接复用已有向量，无需重新编码，也不需要加载视觉层。

支持分阶段加载的 NVIDIA 设备会在输入时先加载文字部分，新参考图或图文组合需要时再加载视觉部分。前台空闲时，可裁剪设备的视觉部分在 15 秒后释放，推理进程在 60 秒无请求后退出；CPU 或不能做 BF16 视觉层裁剪的设备不在 15 秒卸载视觉层，而是保留到 60 秒语言空闲，避免反复重载。关闭搜索窗口时，CPU 或不能做 BF16 裁剪的设备立即退出；可裁剪设备释放视觉部分后保留文字层，空闲 60 秒后退出。批量建库期间保留完整模型。没有可用的 CUDA 设备时可用 CPU，速度和内存占用会有差异。

图片保留在原处，路径、摘要和向量保存在本机，索引未加密。支持格式、单图大小（32 MiB）、长边（8192 像素）与索引位置见[本地推理说明](docs/local-ai.md)；搜索语法见[搜索说明](disk-rs/README.md)。

## 追溯和恢复

在归档库按 `Ctrl + N` 新建快照。推荐将归档库放在源目录之外；也可以放在被快照的目录内，程序会自动排除归档库本身，放在目录外时快照本来也扫不到它。用[命令行](docs/cli.md)记录实验的脚本、输入、配置和输出。右键侧栏中的快照可查看详情、恢复整份快照、重命名或删除；删除时会回收不再被其它快照引用的归档内容。整盘快照可在新建时勾选跳过链接、无法读取或正在变化的项目，并保留跳过项记录。

普通快照只归档不超过 **64 MiB** 的单个文件；超过上限的文件仍会记录路径、大小和 SHA-256，但只留摘要，可按内容反查，**不能**从归档库恢复原始字节。相同内容可跨快照复用；同一归档库内快照名唯一，重名会失败。

用「文件反查」选择副本或直接粘贴**完整 SHA-256（64 位十六进制）**，即使文件改过名，也能找到内容相同的已归档版本。选定版本后可核对证据，预检通过后恢复到新目录。整库恢复要求全部对象可验证，单文件恢复只需该文件可验证；仅有摘要时无法重建原文件。目标必须是不存在的新目录，不能覆盖已有目录；盘符根目录的快照可以恢复到同一根下的新目录。

「查找生成脚本」只查看**已记录的成功运行**；如果多次运行生成了相同内容，可以逐条核对脚本和输入。相似画面只提供候选，同一份内容也可能来自多次运行。

成功运行记录还会构成一条按内容摘要连接的数据血缘图。`python -m tracefs lineage <文件或 SHA-256>` 可以跨多级运行追溯上游的脚本、输入和配置，或查看修改某份数据后受影响的输出；`--direction` 选择上下游，`--depth` 限制层数，`--compare` 比较两份内容的上游血缘，`--mermaid` 输出可粘贴到文档里的 Mermaid 流程图。血缘只来自成功运行中明确登记的脚本、输入、配置和输出，普通快照、失败运行以及静态扫描得到的候选依赖都不会产生边；内容按 SHA-256 合并，改名副本共享同一个节点。用法与 Python 接口见[命令行](docs/cli.md)。

对象在快照可见前会先写入临时文件、刷盘并持久化改名，随后才提交 SQLite 清单（`synchronous=FULL`）。断电时正在创建的快照会回滚，已提交快照不会只有半份清单；无引用对象需要执行清理回收，临时对象在下一次创建快照、删除快照或实际执行清理时自动清除。提交顺序、可能留下的垃圾和恢复暂存目录见[一致性、断电与垃圾回收](docs/reliability.md)。

「按描述找图」检索归档快照，和「按线索找图」的可选模型细排共用三份 GGUF 权重；归档搜图用 MiniCPM-V 2.6 + Qwen3-Embedding 0.6B，与视觉搜图的 Qwen3-VL-Embedding-2B 不同。配置见[本地推理说明](docs/local-ai.md)。

## 作为 Agent 工具

将安装目录中的 `TraceFS-Agent.exe` 注册为本地 MCP 标准输入输出服务。按需指定文件夹、已建索引的图库和归档库。Agent 可以找文件、按画面搜图、查询归档、按 SHA-256 追溯输出。仅配置文件夹时只提供文件搜索。

`files` 为授权目录保存文件名索引，每页最多返回 50 条；首次搜索时索引若未就绪，最多等 8 秒后返回部分结果（`complete=false`）。`files` 的卡死判据与桌面一致：查询连续 60 秒没有进度才放弃，没有额外的 MCP 总时限。`images` 使用本机已有的图库向量；`archive` 和 `trace` 只读查询归档记录。

桌面版「选项 → Agent 接入（MCP）…」默认关闭；打开并选择授权范围后，会生成一段可粘贴给你自己的 Agent 的接入提示词和配置片段。它不会自动写入客户端配置。

[接入步骤与调用示例](docs/agent.md) · [JSON 配置模板](docs/agent.example.json)

也可以直接安装 TraceFS Skill，让本机 Agent 调用 Python 核心；参见 [Skill 说明](https://github.com/Eric-huang799/TraceFS/blob/main/skills/tracefs/SKILL.md) 与 [安装、验证和撤销授权](https://github.com/Eric-huang799/TraceFS/blob/main/skills/tracefs/references/setup.md)。

## 隐私与边界

文件内容、摘要、向量和索引都留在本机；下载推理运行环境和模型时需要一次联网，搜索、建库和 Agent 查询不上传文件。桌面程序当前未签名，可按发布页核对 SHA-256。索引不加密，归档库应放在受控目录。Agent 默认只读。受管 MCP 和新版 Skill 可在「选项 → Agent 权限管理」撤销共享授权或快照许可。停用受管 MCP 后，Skill 仍可使用未过期的授权。手工指定路径的客户端须另行停用。

## 性能

### 1.3.0 与 1.2.0beta1 配对实测

**512 个不同小文件的首次快照从 4.60 秒变为 1.65 秒，耗时减少64.25%。** 两版在同一台电脑、同一磁盘卷上交替运行。每个场景预热一轮，另测四轮取中位数。小文件每个 4 KiB，大文件每次一个。负值表示用时减少，正值表示用时增加。

| 操作 | 1.2.0beta1 | 1.3.0 | 耗时变化 |
| --- | ---: | ---: | ---: |
| 512 个小文件首次快照 | 4,604.59 ms | 1,646.31 ms | -64.25% |
| 原样重扫 512 个文件 | 1,081.77 ms | 621.15 ms | -42.58% |
| 512 个文件，32 份不同内容 | 1,297.61 ms | 722.22 ms | -44.34% |
| 2 MiB 归档 | 52.00 ms | 55.94 ms | +7.57% |
| 2 MiB 恢复 | 25.90 ms | 27.38 ms | +5.71% |
| 8 MiB 归档 | 63.56 ms | 69.21 ms | +8.88% |
| 16 MiB 归档 | 76.78 ms | 79.27 ms | +3.25% |
| 32 MiB 归档 | 103.09 ms | 103.75 ms | +0.64% |
| 64 MiB 归档 | 153.75 ms | 144.52 ms | -6.00% |
| 64 MiB 恢复 | 145.09 ms | 117.41 ms | -19.08% |

首轮配对中，8 MiB 归档与 2 MiB 恢复分别变慢 8.77% 和 5.46%。上表使用第二次配对结果，完整报告保留两次原始记录。

另测 **4,096 个不同的 4 KiB 文件**，1.3.0 首次快照 **9.63 秒**，原样重扫 **2.55 秒**，整份恢复 **23.85 秒**。三轮均独立核对了所有恢复文件。

### 四档文件操作

每档在同一台电脑上处理相同的 128 个 4 KiB 文件，交替运行四轮取中位数。时间单位为毫秒。每轮查询预热一次，取七次中位数。桌面和内核共享文件处理代码，测量使用桌面策略，另行核对内核的并发上限。

| 桌面版 / 内核 | 快照并发上限 | 首次快照 | 原样重扫 | 整份恢复 | 文件查询 | 归档查询 | 上游追溯 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lydian / Lydix | 4 | 317.7 | 89.8 | 486.7 | 1.107 | 0.375 | 1.910 |
| Ionian / Ionix | 3 | 360.6 | 94.5 | 480.0 | 1.109 | 0.361 | 1.901 |
| Dorian / Dorix | 2 | 630.6 | 99.7 | 512.6 | 1.108 | 0.368 | 1.914 |
| Locrian / Locrix | 1 | 754.5 | 112.2 | 487.7 | 1.170 | 0.371 | 1.889 |

### 离线视觉

| 档位 | 运行方式 | 批次上限 / 线程 | 8 张图片冷建库 | 文字搜图 | 参考图搜图 |
| --- | --- | ---: | ---: | ---: | ---: |
| Lydian | CUDA BF16 | 24 / 6 | 13.85 s | 0.121 s | 0.147 s |
| Ionian | CUDA FP16 | 8 / 4 | 13.82 s | 0.129 s | 0.114 s |
| Dorian | CPU FP32 | 1 / 2 | 52.07 s | 17.731 s | 16.511 s |
| Locrian | 视觉及下载已关闭 | — | — | — | — |

本机已有 Qwen3-VL-Embedding-2B，测试期间未下载模型。每档用相同的 8 张合成图单轮测试，冷建库包含模型启动，两次检索包含首屏预览。Dorian 每次处理完即释放模型，后续查询包含重新加载时间。Locrian 只验证关闭状态。

Windows 11 x64，Core Ultra 9 275HX（24 个逻辑处理器），31.4 GiB 物理内存，RTX 5080 Laptop GPU（约 16 GiB 显存），Python 3.12.7，SQLite 3.45.3。 本轮未调整电源计划、处理器亲和性或显卡功耗。四档数据展示软件策略的差别，无法推算其他电脑的实际速度。Dorian 使用本机 CPU，未测核显推理。

[完整报告和复测步骤](performance/editions-1.3.0/REPORT.md) · [下载离线交互看板](https://github.com/Eric-huang799/TraceFS/raw/refs/heads/main/performance/editions-1.3.0/dashboard.html) · [四档 CSV](performance/editions-1.3.0/editions.csv) · [配对原始数据](performance/editions-1.3.0/storage.json) · [历史限频与压力测试](performance/editions-1.2.0beta1/REPORT.md)

## 验证与发布

| 检查 | 1.3.0 本机结果 |
| --- | --- |
| 自动化测试 | Windows 上 403 项 Python 测试通过，跳过 1 项仅适用于其他平台的测试。39 项 Rust 测试通过 |
| 桌面程序 | 四档基础自检通过。Lydian 另测离线视觉、语义检索、PDF 和图片 OCR、WSL 恢复 |
| 快照与内核 | 四个桌面快照工作进程配置、四个 Agent CLI 配置各恢复 25 个文件，逐个核对 SHA-256 |
| MCP | 受管模式、默认只读模式和显式授权的视觉与快照模式均通过 |
| 后台保护 | 连续启停 20 次通过。另测临时占用后的恢复、持续拒绝访问和无效状态文件 |
| 旧版兼容 | 两版交替写入同一测试库，另一版各恢复 131 个文件，三轮均与源文件一致 |

程序未做代码签名。安装前可用 PowerShell 的 `Get-FileHash` 与发布附件 [SHA256.txt](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/SHA256.txt) 核对。

[验证步骤](docs/verification.md) · [逐项自检与程序摘要](performance/self-test-1.3.0.json) · [Windows CI](https://github.com/Eric-huang799/TraceFS/actions/workflows/ci.yml) · [下载与校验](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0)

## 项目结构

| 路径 | 作用 |
| --- | --- |
| `tracefs/` | Python 核心：归档、血缘、追溯、快照、视觉和 Agent |
| `disk-rs/` | Rust 全磁盘索引引擎 |
| `web/` | 桌面界面（WebView2） |
| `winbuild/` | C# 桌面前端、C# 右键快照前端和打包脚本 |
| `skills/tracefs/` | 可直接安装的本地 Agent Skill |
| `docs/` | 使用、接入、可靠性和验证文档 |

## 源码与构建

归档和追溯核心使用 Python 3.12 标准库，可脱离 Windows 构建树安装：`python -m pip install -e .`（命令行入口 `tracefs`）；需要 Agent 或视觉依赖时再加 `.[agent]` 或 `.[visual]`。全磁盘搜索由 Rust 子进程完成，桌面窗口使用 C# 和 WebView2。视觉搜图采用 [Qwen3-VL-Embedding](https://github.com/QwenLM/Qwen3-VL-Embedding)。分目录索引参考 [VecDir](https://github.com/alpaim/vecDir)，图文组合搜索参考 [find-image](https://github.com/ceveyne/find-image-docs)。

[Python 命令行](docs/cli.md) · [Windows 构建](winbuild/README.md) · [验证记录](docs/verification.md) · [性能实测](docs/performance.md) · [第三方组件](winbuild/THIRD_PARTY.txt)
