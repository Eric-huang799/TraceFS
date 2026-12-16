# TraceFS

TraceFS 是一款 Windows 本地文件搜索与归档工具。你可以按文件名找资料、凭画面找图片，也可以用一张改过名的结果图，查出哪些实验生成过它、用过哪些脚本和数据。

[下载 Windows x64 便携版 v1.1.0](https://github.com/Eric-huang799/TraceFS/releases/download/v1.1.0/TraceFS-1.1.0-win-x64.zip) · [源码与校验值](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.1.0) · [复制 Agent 安装提示词](#让-agent-使用-tracefs)

![TraceFS 主窗口，左侧切换全磁盘和归档库，顶部可打开视觉搜图](docs/images/home.png)

## 开始使用

解压后双击 `TraceFS.exe`。文件搜索、快照归档、内容反查和恢复都可以直接使用。按画面搜图需要另行准备[本地模型](docs/local-ai.md)。

便携版适用于 Windows x64，需要 WebView2 和 .NET Framework 4.8。程序未签名，可用发布页的 `SHA256.txt` 核对下载文件。

## 全磁盘搜索

在「全磁盘」按 `Ctrl + F` 输入关键词，可以组合文件名、路径、后缀、大小和修改日期。普通搜索使用本机文件索引，无需启动 AI 模型。

| 想找什么 | 在搜索框输入 |
| --- | --- |
| 名字含 report 的 WebP 图片 | `report ext:webp` |
| 实验结果目录里的 PNG 和 JPG 图片 | `path:"实验结果" ext:png;jpg` |
| 2026 年 6 月修改过的 MATLAB 脚本 | `ext:m dm:2026-06-01..2026-06-30` |
| 大于 1 GB 的文件，排除名称含 temp 的项目 | `file: size:>1gb !temp` |

`path:` 是对完整路径的子串匹配，不是精确等于该目录。

记得实验名称却想不起图片名时，可以用「按线索找图」。例如输入「退火鱼群算法的 MATLAB 实验结果图」，结合脚本中提到的输出文件、目录和日期查找候选图片。

## 按画面找图

1. 准备好 [Qwen3-VL-Embedding-2B 和本机推理环境](docs/local-ai.md)，打开「视觉搜图」，选择图片文件夹，点「建立索引」。
2. 输入「蓝色折线一路下降，中间小幅反弹」，或选择一张参考图。两者可以一起使用。加上 `ext:webp` 即可限定后缀，还能按修改日期筛选。
3. 点缩略图放大查看，可以复制路径或打开所在目录。点「返回结果」或按 `Esc`、`Alt + ←`，回到原来的页码和滚动位置。

建库时，模型在本机读取图片并生成向量，相同内容只编码一次。搜索时，TraceFS 对符合筛选条件的全部已收录图片按画面相似度排序，每页显示 12 张。文件名和路径不参与相似度评分。增删、移动或修改图片后，点「更新索引」同步图库。索引未完成时结果为部分结果；改写后保留原大小和时间的文件可能漏更新，需重建索引。

支持 CPU 推理。在支持分阶段加载的 NVIDIA 显卡上，输入时优先加载文字部分，处理新参考图时再加载视觉部分。已收录的参考图直接复用已有向量，无需加载视觉层。搜索空闲后会逐步释放模型。

## 归档、溯源与恢复

| 功能 | 用法 |
| --- | --- |
| 保存历史版本 | 在归档库点「新建快照」或按 `Ctrl + N`，将归档库放在源目录之外。相同内容可跨快照复用。只归档不超过 64 MiB 的文件，超过的文件只留摘要（可按内容反查，不可从归档库恢复）；同一归档库内快照名唯一，重名会失败。 |
| 记录实验 | 用[命令行](docs/cli.md)关联一次运行的脚本、输入数据、配置和输出文件。 |
| 在快照中找图 | 按[本地推理说明](docs/local-ai.md#归档库的按描述找图)配置归档搜图模型，点「按描述找图」建立图片索引，按快照、环境、日期和后缀筛选。归档搜图用 MiniCPM-V 2.6 + Qwen3-Embedding 0.6B，与视觉搜图的 Qwen3-VL-Embedding-2B 不同。 |
| 按内容反查 | 点「文件反查」选择副本，或直接粘贴完整 SHA-256（64 位十六进制）。即使文件改过名字，也能找到内容相同的已归档版本。 |
| 查找生成脚本 | 查看匹配的运行记录（仅限已记录的成功运行）。如果多次运行生成了相同内容，可以逐条核对脚本和输入。 |
| 恢复文件 | 选定快照，预检归档内容，再恢复到新目录。写出后逐个校验文件摘要。整库恢复要求全部对象可验证，单文件恢复只需该文件可验证。 |

例如，一张图从 `loss.png` 改名为 `report.png` 后，只要文件内容没变，就可以用副本反查。画面相似只能帮助找候选图。追溯生成过程需要对应的运行记录，恢复原文件需要快照保存过它的内容。

## 让 Agent 使用 TraceFS

把下面这段话复制给能在 Windows 本机执行命令的 Agent。需要 Python 3.12。Skill 直接调用 TraceFS 的 Python 核心，桌面程序可以保持关闭。

```text
请从 https://github.com/Eric-huang799/TraceFS 安装 skills/tracefs，按该目录的 references/setup.md 连接 Python 核心。只使用我授权的目录，缺少路径时先问我。安装后实际查询一次，告诉我哪些功能可用。
```

可以在提示词末尾指定范围，例如「只允许在 `D:\项目\图表` 及其子目录里搜索文件」。文件夹、图库和归档库分别授权。

| 可以直接问 Agent | 所需范围 | 工具 |
| --- | --- | --- |
| 找出文件名带 report 的 WebP 图片，排除 backup | 指定文件夹 | `files` |
| 找一张湖面有桥的日落照片，或者找和参考图相似的图片 | 桌面版已建立视觉索引的图库 | `images` |
| 列出各次快照里的 loss.png | 归档库 | `archive` |
| 用刚找到的图片摘要，查出对应的版本、生成脚本和输入数据 | 归档库 | `trace` |

`files` 为授权目录保存文件名索引，可复用桌面索引里未变化的目录。再次搜索时按目录检查变化，每页最多返回 50 条，连续翻页可以复用匹配结果。首次搜索时索引若未就绪，最多等 8 秒后返回部分结果（complete=false）。`images` 使用本机已有的图库向量。`archive` 和 `trace` 只读查询归档记录。

文件名、路径和图片向量保存在本机，索引未加密。第三方 Agent 可能把查询结果发送给它使用的模型，请按需要选择授权范围。

[查看 Skill](skills/tracefs/SKILL.md) · [安装、验证与撤销授权](skills/tracefs/references/setup.md) · [Agent 使用说明](docs/agent.md)

## 更多资料

[搜索语法与支持格式](disk-rs/README.md) · [本地模型配置](docs/local-ai.md) · [Python 命令行](docs/cli.md) · [Windows 构建](winbuild/README.md) · [验证记录](docs/verification.md) · [性能实测](docs/performance.md) · [第三方组件](winbuild/THIRD_PARTY.txt)

视觉搜图采用 [Qwen3-VL-Embedding](https://github.com/QwenLM/Qwen3-VL-Embedding)。分目录索引参考 [VecDir](https://github.com/alpaim/vecDir)，图文组合搜索参考 [find-image](https://github.com/ceveyne/find-image-docs)。
