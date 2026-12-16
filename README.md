# TraceFS

在本机按画面找图片，按文件内容追溯生成它的脚本、数据和历史版本。

[下载 Windows x64 便携版 v1.1.0](https://github.com/Eric-huang799/TraceFS/releases/download/v1.1.0/TraceFS-1.1.0-win-x64.zip) · [源码与校验值](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.1.0) · [复制 Agent 安装提示词](#让-agent-使用-tracefs)

## 让 Agent 使用 TraceFS

复制下面这段话发给本机 Agent。支持 Agent Skills 和本地命令的客户端可以自行安装。需要 Windows 和 Python 3.12。

```text
请从 https://github.com/Eric-huang799/TraceFS 安装 skills/tracefs，按该目录的 references/setup.md 直接连接 Python 核心。只使用我授权的目录，缺少路径时先问我。安装后实际查询一次，告诉我哪些功能可用。
```

可以在末尾加一句「只允许搜索 D:\项目\图表」。安装后直接说「帮我找文件名带 report 的 WebP 图片」。已有视觉索引时还可以说「找一张海边日落的照片，只查 WebP」。如果也授权了归档库，可以继续问「哪份脚本生成了这张图？」。

[查看 Skill](skills/tracefs/SKILL.md) · [接入与权限](docs/agent.md) · [给 Agent 的安装步骤](skills/tracefs/references/setup.md)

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

1. 按[本地推理说明](docs/local-ai.md)准备 Python 环境和 Qwen3-VL-Embedding-2B 权重。模型需单独下载。
2. 在「视觉搜图」选择文件夹并建立索引。首次建库会读取目录及子目录中的图片。增删或修改图片后，点「更新索引」。
3. 输入「蓝色折线，中间有一次回升 ext:webp」。后缀按文件名严格筛选，没有匹配的 WebP 文件就返回空结果。仅需按后缀查找时，直接用主搜索框即可。
4. 点开缩略图核对大图。点「返回结果」、右上角关闭按钮，或按 `Esc`、`Alt + ←` 回到原来的页码和滚动位置。筛选条件和结果列表会保留。

建库时模型为图片生成向量，同一内容只编码一次。查询时只需编码描述或参考图，再与符合条件的全部已收录向量比较，按相似度每页显示 12 张。路径、文件名和脚本内容不参与画面评分。

支持分阶段加载的 NVIDIA 设备会在输入时先加载文字部分，新参考图或图文组合需要时再加载视觉部分。搜索窗口关闭或连续 15 秒未处理新图后先释放视觉部分，空闲 60 秒后退出推理进程。批量建库期间保留完整模型。没有可用的 CUDA 设备时可用 CPU，速度和内存占用会有差异。

图片保留在原处，路径、摘要和向量保存在本机，索引未加密。支持格式、文件大小限制与索引位置见[搜索说明](disk-rs/README.md)。

## 追溯和恢复

在归档库按 `Ctrl + N` 新建快照。将需要保留的文件归档到源目录之外，并用[命令行](docs/cli.md)记录实验的脚本、输入、配置和输出。

即使图片改过名，内容不变的副本仍能通过 SHA-256 找回关联记录。相似画面只提供候选，同一份内容也可能来自多次运行。选定版本后可核对证据，预检通过后恢复到新目录。仅有摘要时无法重建原文件。

「按描述找图」检索归档快照，和「按线索找图」的可选模型细排共用三份 GGUF 权重，详见[本地推理说明](docs/local-ai.md)。

## 源码与验证

归档和追溯核心使用 Python 3.12 标准库。全磁盘搜索由 Rust 子进程完成，桌面窗口使用 C# 和 WebView2。视觉搜图采用 [Qwen3-VL-Embedding](https://github.com/QwenLM/Qwen3-VL-Embedding)。分目录索引参考 [VecDir](https://github.com/alpaim/vecDir)，图文组合搜索参考 [find-image](https://github.com/ceveyne/find-image-docs)。

[Python 命令行](docs/cli.md) · [Windows 构建](winbuild/README.md) · [验证记录](docs/verification.md) · [性能实测](docs/performance.md) · [第三方组件](winbuild/THIRD_PARTY.txt)
