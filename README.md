# TraceFS

在本机按画面找图片，按文件内容追溯生成它的脚本、数据和历史版本。

[下载 Windows x64 便携版 v1.1.1](https://github.com/Eric-huang799/TraceFS/releases/download/v1.1.1/TraceFS-1.1.1-win-x64.zip) · [源码与校验值](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.1.1) · [接入第三方 Agent](docs/agent.md)

![TraceFS 主窗口，左侧切换全磁盘和归档库，顶部可打开视觉搜图](docs/images/home.png)

## 开始使用

解压便携包，双击 `TraceFS.exe`。普通文件搜索、归档、反查和恢复可以直接使用。桌面版需要 Windows x64、WebView2 和 .NET Framework 4.8。程序未签名，可按发布页的 `SHA256.txt` 核对下载文件。

| 手里的线索 | 从哪里开始 |
| --- | --- |
| 文件名、后缀、路径或日期 | 在「全磁盘」输入 `ext:webp`，也可组合关键词，例如 `report ext:png` |
| 画面描述、相近的图片 | 打开「视觉搜图」，输入描述或选择参考图，两者可以组合 |
| MATLAB 脚本或实验关键词 | 用「按线索找图」查看脚本提及的输出图片 |
| 改名后的原文件或 SHA-256 | 在归档库拖入副本或粘贴摘要，查看相同内容的历史版本和关联运行 |

## 按画面找图

1. 打开「视觉搜图」，按提示点击「下载并配置」。程序会先检查本机已有的 Miniconda/Anaconda 环境并优先复用；没有可用环境时下载约 148 MB 的便携运行时。模型约 4.27 GB，需单独下载。也可按[本地推理说明](docs/local-ai.md)手动指定解释器和权重。
2. 在「视觉搜图」选择文件夹并建立索引。首次建库会读取目录及子目录中的图片。增删或修改图片后，点「更新索引」。
3. 输入「蓝色折线，中间有一次回升 ext:webp」。后缀按文件名严格筛选，没有匹配的 WebP 文件就返回空结果。仅需按后缀查找时，直接用主搜索框即可。
4. 点开缩略图核对大图。点「返回结果」、右上角关闭按钮，或按 `Esc`、`Alt + ←` 回到原来的页码和滚动位置。筛选条件和结果列表会保留。

建库时模型为图片生成向量，同一内容只编码一次。查询时只需编码描述或参考图，再与符合条件的全部已收录向量比较，按相似度每页显示 12 张。路径、文件名和脚本内容不参与画面评分。

支持分阶段加载的 NVIDIA 设备会在输入时先加载文字部分，新参考图或图文组合需要时再加载视觉部分。搜索窗口关闭或连续 15 秒未处理新图后先释放视觉部分，空闲 60 秒后退出推理进程。批量建库期间保留完整模型。没有可用的 CUDA 设备时可用 CPU，速度和内存占用会有差异。

图片保留在原处，路径、摘要和向量保存在本机，索引未加密。支持格式、文件大小限制与索引位置见[搜索说明](disk-rs/README.md)。

## 追溯和恢复

在归档库按 `Ctrl + N` 新建快照。将需要保留的文件归档到源目录之外，并用[命令行](docs/cli.md)记录实验的脚本、输入、配置和输出。右键侧栏中的快照可查看详情、恢复整份快照、重命名或删除；删除时会回收不再被其它快照引用的归档内容。整盘快照可在新建时勾选跳过链接、无法读取或正在变化的项目。

归档库也可以放在被快照的目录内，它会自动排除归档库本身；否则整盘快照会把归档库包含进去。

即使图片改过名，内容不变的副本仍能通过 SHA-256 找回关联记录。相似画面只提供候选，同一份内容也可能来自多次运行。选定版本后可核对证据，预检通过后恢复到新目录。仅有摘要时无法重建原文件。

「按描述找图」检索归档快照，和「按线索找图」的可选模型细排共用三份 GGUF 权重，详见[本地推理说明](docs/local-ai.md)。

## 作为 Agent 工具

将便携包中的 `TraceFS-Agent.exe` 注册为本地 MCP 标准输入输出服务。按需指定文件夹、已建索引的图库和归档库。Agent 可以找文件、按画面搜图、查询归档、按 SHA-256 追溯输出。仅配置文件夹时只提供文件搜索。

[接入步骤与调用示例](docs/agent.md) · [JSON 配置模板](docs/agent.example.json)

也可以直接安装 TraceFS Skill，让本机 Agent 调用 Python 核心；参见 [Skill 说明](https://github.com/Eric-huang799/TraceFS/blob/main/skills/tracefs/SKILL.md) 与 [安装、验证和撤销授权](https://github.com/Eric-huang799/TraceFS/blob/main/skills/tracefs/references/setup.md)。

## 性能

测试得到：在 RTX 5080 Laptop GPU 上，模型就绪后首次收录 136 张图用时约 **10.64 秒**（约 12.8 张/秒）；原目录未变化时再次更新约 **73 毫秒**，复用已有向量。48 张 1600 × 1056 图片的建库速度约为 8.3 张/秒。实际速度取决于硬件、图片尺寸和模型加载状态。详见[性能实测](docs/performance.md)。

## 源码与验证

归档和追溯核心使用 Python 3.12 标准库。全磁盘搜索由 Rust 子进程完成，桌面窗口使用 C# 和 WebView2。视觉搜图采用 [Qwen3-VL-Embedding](https://github.com/QwenLM/Qwen3-VL-Embedding)。分目录索引参考 [VecDir](https://github.com/alpaim/vecDir)，图文组合搜索参考 [find-image](https://github.com/ceveyne/find-image-docs)。

[Python 命令行](docs/cli.md) · [Windows 构建](winbuild/README.md) · [验证记录](docs/verification.md) · [性能实测](docs/performance.md) · [第三方组件](winbuild/THIRD_PARTY.txt)
