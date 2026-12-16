# TraceFS

**从一张实验图，找回生成它的脚本、数据和历史版本。**

报告里的图改名成了 `report.png`，工作目录的 `loss.png` 又被新实验覆盖了。把保留原始字节的图片副本拖入 TraceFS，可以用文件内容反查快照，看到哪些实验生成过相同结果，再把当时的文件恢复到新目录。如果手里只有截图或一段模糊的记忆，可以先用画面描述或参考图寻找候选。

[下载 Windows x64 便携版](https://github.com/Eric-huang799/TraceFS/releases/download/v1.0.0/TraceFS-1.0.0-win-x64.zip) · [发布说明与校验值](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.0.0) · [快速开始](#快速开始) · [视觉搜图](#视觉搜图) · [归档与恢复](#归档与恢复) · [命令行演示](#命令行演示) · [性能实测](#性能实测) · [开发与验证](#开发与验证)

![TraceFS 演示归档库，展示同名折线图的三个版本和两条关联运行](docs/images/archive.png)

上图中，`V1` 和 `W1` 的 `loss.png` 字节完全相同，右侧列出两次关联运行 `L07` 和 `W02`。仅凭这张图，无法断定报告引用了其中哪一次。

> **先归档，才能恢复。** 视觉检索按画面相似度排序，SHA-256 核对文件内容，运行记录关联脚本、输入和输出。只保存了摘要时，无法凭摘要重建原文件。

## 快速开始

### 使用 Windows 桌面版

解压 Windows x64 便携包，双击 `TraceFS.exe`。需要 WebView2 运行时和 .NET Framework 4.8。程序未签名。普通文件搜索、快照、反查和恢复无需安装 Python 或模型。首次体验可以打开左下角的「演示归档库」，不必先扫描自己的实验目录。

| 你手里的线索 | 从哪里开始 | 可以试什么 |
| --- | --- | --- |
| 文件名、后缀、路径或日期 | 全磁盘主搜索框 | `ext:webp` 或 `SA_AFSA ext:png` |
| 一段画面描述或一张相近的图片 | 视觉搜图 | `蓝色折线，中间有一次回升 ext:webp` |
| MATLAB 脚本或实验关键词 | 全磁盘 → 按线索找图 | 查找同目录脚本提及的输出图片 |
| 改名后的副本或完整的 SHA-256 | 归档库 → 拖入文件或粘贴摘要 | 找到相同内容的版本与运行记录 |
| 旧快照里的图片 | 归档库 → 按描述找图 | 选定快照，建立归档图片索引后搜索 |

### 只用 Python 体验核心功能

下载源码后，在项目根目录打开 PowerShell，用 Python 3.12 运行以下命令。演示只使用标准库和自带样例，无需准备 Rust、WSL、显卡或模型。

```powershell
python -B -S -X utf8 demo.py
```

两份快照中的 6 条文件记录共用 5 个内容对象。旧图改名后仍能命中 V1，另一个进程会从归档恢复全部 3 个文件。演示还会故意损坏一份临时库副本，确认程序能拦截不完整的恢复。看到「演示通过」即表示六步检查完成。

## 视觉搜图

![用蓝色的折线图搜索四张样例图，按画面相似度排列结果](docs/images/visual.png)

1. 打开「视觉搜图」，点「选择文件夹」→「建立索引」。每个文件夹及子目录构成一个独立图库。建库时可以搜索已完成的部分，也可以暂停后继续。
2. 输入画面描述，或点「参考图」选择图片。两者可以一起使用。后缀和修改日期用于硬性筛选。指定 `ext:webp` 时只在 WebP 文件中查找，没有匹配项就返回空结果。后缀按文件名判断。
3. 点击缩略图可以放大、复制路径或打开文件位置。要核对来源，把找到的文件拖入归档库反查。
4. 图片新增、修改、移动或删除后，点「更新索引」。相同内容的副本共享向量。若改图时保留了原大小和修改时间，增量更新可能漏掉变化，可移除索引后重建。

**为什么能搜到很早以前的图片？** 首次建库时，本机 Qwen3-VL-Embedding-2B 读取图片像素，为每张图片生成 2048 维向量。搜索时只需编码本次描述和参考图，再与当前图库中满足筛选条件的全部已收录向量计算余弦相似度。文件名、脚本、路径和时间先后都不参与画面评分。每页显示 12 张，后续页面也参与了同一次排序。

「按线索找图」是另一条搜索路径，使用文件名和 MATLAB 脚本等线索，开启「本机模型细排」时才分析前 8 张候选。只记得画面时，建议直接使用「视觉搜图」。详见[全磁盘搜索说明](disk-rs/README.md)。

**格式与存储。** 支持 JPG、JPEG、PNG、GIF 和 WebP，动图只看首帧。单文件上限 32 MiB，长边不超过 8192 像素，总像素不超过 3600 万。缩放后可能看错细线、小字和数量。图片留在原处，索引保存在 `%LOCALAPPDATA%\TraceFS\visual-qwen2b-v1`。路径、摘要和向量未加密。移除索引会保留原图。

**配置模型。** 视觉搜图需要本机 Python、PyTorch、Transformers 及单独下载的 2B 权重。在 EXE 旁建立 `models` 文件夹，将完整的 `Qwen3-VL-Embedding-2B` 目录放入其中，或用 `TRACEFS_VL_DIR` 和 `TRACEFS_VISUAL_PYTHON` 指定权重目录和解释器。安装、权重校验和迁移见[本地推理说明](docs/local-ai.md)。

**内存与显存。** 打开已有图库时，桌面版开始加载完整模型。空闲 5 分钟后自动退出推理进程，也可以手动点「释放模型」。下次搜索会重新加载权重，已收录的图片可直接复用向量。优先使用 CUDA，没有可用的 CUDA 设备时可以使用 CPU。

## 归档与恢复

在左栏归档库下点“全部文件”或某个快照。点左下角库名可切换归档库，程序会记住上次成功打开的库。未打开过自己的库时可选演示归档库。显式传入 `--repo` 时直接进入指定库。

1. 左栏包括全部文件、最新版本、文件分类和各份快照。按 `Ctrl+F` 搜索，用 `loss ext:png` 查看 V1、V2 和 W1 的图像。单击列标题排序。搜索框旁的显示选项可切换标准三栏、紧凑列表和大图预览。
2. 拖入单个文件、按 `Ctrl+O` 选择副本，或粘贴完整 SHA-256 反查。单击“相同内容”可查看同摘要版本。用方向键浏览，按空格放大，按 Esc 收起。点击关联运行可查看脚本、输入、配置与输出的摘要。选中最近的 WSL 版本可在线核对。
3. 右侧预览校验通过且不超过 4 MiB 的文件。支持 PNG、JPEG、GIF、WebP（宽高不超过 4,096 像素），常用文本、代码和 CSV、TSV 摘要。长文本只读取前 24,000 字节用于显示。预览不运行文件内的脚本。
4. 点右下角“恢复”，选择单个文件或整份快照。选择父目录会自动生成新子目录名。预览并校验后再确认恢复。预览显示最多 100 项，预检覆盖所有选定文件。修改目的地或恢复范围需要再次预检。
5. 按 `Ctrl+N` 新建快照。源目录与归档库必须分开。默认库在 `%LOCALAPPDATA%\TraceFS\.tracefs`，演示数据在 `%LOCALAPPDATA%\TraceFS\work\desktop-demo`。跨环境采集仍需 WSL 端 Python 3.12 和 Windows 临时目录挂载。自动记录脚本运行请使用下方的 `run` 命令。
6. 只记得图像内容时，点“按描述找图”，选定快照后手动建立索引。输入“青色的折线图，总体下降，中间有波动”，在候选下选择 W1 或 V1。右栏将按 SHA-256 核对归档，显示本库中相同内容的关联运行。先看原图与证据，再决定是否恢复。

归档库的「按描述找图」和全磁盘的「本机模型细排」使用内置的 NobodyWho 推理组件，需要另外准备三份 GGUF 权重。它们和「视觉搜图」使用不同的模型与索引。配置见[本地推理说明](docs/local-ai.md)。

## 命令行演示

### 在本地归档并恢复两个版本

双击 `start_demo.cmd`，或运行以下命令。

```powershell
python -B demo.py
```

每次在 `work` 下创建一个新目录。脚本打印出实际位置，演示后保留归档和样例，便于继续查看。首次从压缩包解压时，也可以运行 `python -B demo.py --dir work\classroom` 来指定固定位置。若该目录已有内容，直接复用下方查询即可。

| 演示进度 | 可观察到的现象 |
| --- | --- |
| 1. 运行脚本并保存 V1 | `plot.py`、`scores.csv` 和 `loss.png` 各保存一份内容。 |
| 2. 复制图到 `inbox/report.png`，改脚本并覆盖原图 | V2 用滑动平均画图。两版 6 条文件记录共用 5 份内容，CSV 只保存一份。 |
| 3. 查询旧副本及其摘要 | 两种方式均命中 V1。原目录下的图已是 V2。 |
| 4. 移除副本，另起进程恢复 | `restored` 中的 3 个文件逐个通过校验。可对比青色的旧图和 `demo` 下紫色的新图。 |
| 5. 在隔离的归档副本中移除一个对象、改坏另一个 | 看到两项错误属于预期结果。恢复被取消，主归档完好。 |
| 6. 补录 L07、L08，在第二个本地目录独立运行 W02 | 旧图匹配 L07 和 W02。两次运行生成相同字节，无法凭图判断复制来源。 |

### 在演示库继续查询

以下示例使用 `work\classroom`。若用随机目录演示，替换第一行的路径即可。

```powershell
$demo = 'work\classroom'
$repo = "$demo\.tracefs"
python -m tracefs --repo $repo list
python -m tracefs --repo $repo search 'loss ext:png !backup'
python -m tracefs --repo $repo search 'run:L07'
python -m tracefs --repo $repo trace "$demo\restored\loss.png"
python -m tracefs --repo $repo restore V1 --to "$demo\review" --dry-run
```

去掉 `--dry-run` 会真正恢复到 `review`。目标必须是尚不存在的目录，父目录应存在，且目标须在源目录和归档库之外。若有缺失、损坏或仅有摘要的对象，整次恢复取消。正式恢复时重新读取每个写出的文件校验 SHA-256。

### 两种查询分别回答什么

- `search` 只读取 SQLite 清单，适合先缩小范围。相同路径在两个快照中各占一行。默认返回 50 行，用 `--limit 10 --offset 10` 翻页，或用 `--count` 统计全部匹配版本。加 `--latest` 只看各环境每个根目录的最后一份完整快照。此时尚未核对磁盘。
- `trace` 接收文件或完整的 64 个十六进制字符组成的 SHA-256 摘要。它校验对应归档，核对最新快照中的匹配文件，返回历史版本和成功运行的候选。只有文件名时可用 `trace --name loss.png` 列出同名版本。输出的“历史记录”表示来自较早快照。
- 脚本调用可在子命令前加 `--json`。操作成功返回 0，业务失败返回 1，命令参数格式错误返回 2。零命中属于正常查询。

### 搜索表达式

用单引号包住整个 PowerShell 查询表达式。普通词和路径子串按 Unicode 大小写折叠匹配。原始路径区分大小写并完整保留。

| 表达式 | 含义 |
| --- | --- |
| `loss ext:png;svg !backup` | 文件名含 loss，扩展名为 png 或 svg，排除名称含 backup 的版本。 |
| `"loss curve"` | 文件名含连续短语。 |
| `file:loss?.png` | 对整个文件名匹配通配符，问号匹配一个字符，星号匹配零到多个字符。 |
| `loss curve\|ext:txt` | 文件名含 loss，且满足名称含 curve 或扩展名为 txt。竖线优先于空格。 |
| `path:demo/ ext:png` | 用根目录与相对路径组成的完整路径筛选，可使用斜杠或反斜杠。 |
| `env:local-A snap:V1` | 环境和快照标签精确匹配，区分大小写。 |
| `run:L07` | 仅列编号精确匹配的成功运行所登记的输出。不同环境可有相同运行编号。 |

## 在自己的测试目录建库

请先选择一个小的、允许保存其内容的目录。以下命令假设该目录叫 `sample`，含指定的三个文件。归档库放在采集目录外。省略 `--repo` 时默认用当前工作目录下的 `.tracefs`。

```powershell
python -m tracefs snapshot sample --label S1 --env local
python -m tracefs record S1 --run R1 --script plot.py --input scores.csv --output loss.png
python -m tracefs trace sample\loss.png
python -m tracefs restore S1 --to recovered
```

- 默认归档不超过 64 MiB 的单个文件，大文件只记摘要。可显式指定 `--max-mib 256` 或对整次快照用 `--index-only`。若库中已有相同字节，旧清单也可复用。归档按原始字节保存，未加密。
- 快照标签在库内唯一。只采集普通文件，遇到链接、联接点或读取失败，整次快照不提交。归档保留相对路径和字节，未保存空目录、权限、时间属性或 NTFS 备用数据流。
- `record` 是人工补录。使用快照内的相对路径。输入、配置和输出可分别重复使用 `--input`、`--config`、`--output`。失败运行加 `--status failed`，反查不会把它列为来源。补录内容的真实性由记录者负责。
- 本地演示使用人工补录，跨环境演示使用自动记录，两者在查询结果中分别标明。第一阶段已有归档可继续读取。

## 在 Windows 和 WSL 之间追溯实验

本机双击 `start_wsl_demo.cmd`，或指定已安装的发行版。演示需要 Windows 的 Python 和 WSL 中的 python3 均为 3.12，且 WSL 能访问本项目所在的 Windows 目录。

```powershell
python -B demo_wsl.py --distro Ubuntu-24.04
```

程序在 Linux 的新临时目录中真正执行两版绘图脚本。Windows 通过改名后的旧图定位 L07，按新图摘要定位 L08，再核对当时的脚本、CSV 和配置。程序清理 Linux 临时目录和改名副本后，从 Windows 归档恢复四份文件。最后在 Windows 独立运行 W02，观察同一图片如何关联两个候选。演示仅运行项目自带样例。

每次演示都会在 `work` 下创建新目录，结束时打印位置。以下命令假设演示目录为 `work\ubuntu-stage2`。在新解压的项目中，可先运行 `python -B demo_wsl.py --dir work\ubuntu-stage2`，或换成上次实际打印的路径。

```powershell
$demo = 'work\ubuntu-stage2'
$repo = "$demo\.tracefs"
python -m tracefs --repo $repo runs
python -m tracefs --repo $repo trace "$demo\restored\loss.png"
python -m tracefs --repo $repo search 'env:wsl:Ubuntu-24.04 run:L07'
python -m tracefs --repo $repo restore V1 --file settings.json --to "$demo\only-config" --dry-run
```

## 记录自己的实验

先确认项目是自己信任的代码。下面的 `run` 会执行指定的脚本，脚本可以修改自己的工作目录。请替换示例路径和参数。只采集文件时使用 `snapshot`，它不会执行被扫描目录中的脚本。

```powershell
$root = '/home/yourname/project'
python -m tracefs run $root --wsl Ubuntu-24.04 --label U1 --run L01 --script plot.py --input scores.csv --config settings.json --output loss.png
python -m tracefs snapshot $root --wsl Ubuntu-24.04 --label U2
python -m tracefs runs
```

本地 Windows 实验将 `$root` 换为本地路径，去掉 `--wsl Ubuntu-24.04`。归档库应放在源目录外。脚本和各角色路径都相对项目根目录，运行时也以它为工作目录。Linux 与 Windows 的位置分别记录，未自动合并挂载别名。

- `run` 在执行前记录脚本、输入、配置及已存在输出的摘要。运行后逐项判定输出新建、内容变化或文件实例替换，并核对快照。只修改时间和原地重写同样字节都不能证明生成，系统不会把旧文件归给本次运行。执行报错或输入发生变化时也不发布成功记录。用 `runs` 查看失败原因。
- 运行记录仅覆盖声明的角色。文件状态与摘要可以核对运行前后版本，不能证明某行代码确实读取过某个文件。脚本失败时，它本身已经写出的文件不会自动撤销。目录快照仍采集整个选定目录。
- `trace` 默认使用 WSL 最近一次完整快照，显示采集时间，不启动发行版。追加 `--live` 可向正在运行的发行版核对最新匹配项。发行版停止或路径不可访问时保留旧记录。时间使用 UTC。
- `restore --file` 精确选取一个相对路径，保留子目录层级。即使其他文件只有摘要，所选文件有完整对象就能恢复。缺省时要求整份快照都通过预检。Linux 中只有大小写不同的名称可分别采集和单独恢复，整份恢复到 Windows 会预先报告冲突。

### 在 Python 中划定运行范围

以下代码在项目根目录执行，假设 `sample` 中已有 `plot.py` 和 `scores.csv`。上下文管理器负责观察版本。代码块内的调用负责运行实验。

```python
from pathlib import Path
import subprocess
import sys
from tracefs import experiment

root = Path("sample").resolve()
with experiment("A01", label="A1", repo=".tracefs", root=root, script="plot.py",
                inputs=["scores.csv"], outputs=["loss.png"]) as result:
    subprocess.run([sys.executable, "-B", "plot.py"], cwd=root, check=True)
print(result)
```

## 性能实测

### 第一次建库需要多久

在 RTX 5080 Laptop GPU 上，模型就绪后，首次收录 136 张 480 × 352 的合成图用时 **10.64 秒**，约 12.8 张/秒。原目录未变化时，再次更新只用约 **73 毫秒**，复用了全部 136 张图片的向量。换成 48 张 1600 × 1056 的合成图，建库速度约为 8.3 张/秒。

测试图片使用随机文件名。按修改时间从新到旧排，8 张目标图在第 129 至 136 位。输入 8 条中文描述后，7 张目标排第一，绿色柱状图排第五。限定 WebP 后，返回的 34 张图片全部符合后缀。样本以图表和几何图形为主，不能据此推算个人图库的命中率。详见[建库与检索实验](performance/visual-2.3.json)。

### 首次搜索和连续搜索各要多久

以下是发布前的独立对照实验。电脑使用电池供电，处理器为 Core Ultra 9 275HX。图库已收录 136 张合成图。每组从新进程开始，先搜 5 次文字，再用未收录的参考图搜索。连续查询取同类后续请求的中位数，单位为秒。

| 运行方式 | 首次文字，含启动 | 连续文字 | 文字后首张新图 | 连续新图 |
| --- | ---: | ---: | ---: | ---: |
| 桌面版完整加载 · RTX 5080 Laptop | 45.95 | 0.281 | 0.616 | 0.391 |
| 文字优先试用版 · 同一独显 | 13.50 | 0.242 | 1.505 | 0.326 |
| 试用版 CPU 回退 · FP32 | 48.57 | 1.779 | 16.00 | 未测 |

两组独显各完成 5 次文字和 4 次图片查询，累计等待从 **48.89 秒降至 16.97 秒**，减少约 65%。主要收益来自第一次文字搜索。由于延后加载视觉层，试用版首次处理新图多花了约 0.89 秒。扣除第一次文字搜索，余下 8 次共耗时 2.93 秒和 3.48 秒。计时包含进程通信和首屏 12 张预览，不含建库、打字和窗口绘制。不同启动条件下，权重校验和加载时间波动较大。

**试用版和核显实验均未集成到公开首版。** 试用版在输入时预热语言层，处理新参考图或图文组合查询时补载视觉层。已验证的 NVIDIA 路径在关窗或连续 15 秒未处理新图片后先卸载视觉层，空闲 60 秒后退出推理进程。批量建库期间保持完整模型。

Intel Graphics 的独立 OpenVINO FP16 实验中，首次文字约 27.16 秒，连续文字约 0.23 秒，首次处理新图含编译准备约 10.52 秒，连续新图约 1.57 秒。核显实验未计入界面与进程通信，不能直接用来计算桌面版加速比。详见[设备对照记录](performance/device-comparison.json)。

### 归档与索引基准

[离线性能报告](performance/TraceFS-performance.html) 包含五张图、详细表格和测量范围。也可直接阅读[图表 PDF](performance/TraceFS-performance.pdf)。逐次计时保存在 `performance/data/`，复验步骤见[实验说明](benchmarks/README.md)。

## 开发与验证

归档和追溯的核心使用 Python 3.12 标准库。阅读源码时，可以从 `demo.py` 跟进一次快照、反查和恢复。

| 模块 | 负责的工作 |
| --- | --- |
| `tracefs/collect.py`、`store.py`、`catalog.py` | 采集文件、按摘要去重、保存 SQLite 清单 |
| `tracefs/record.py`、`experiment.py`、`trace.py`、`restore.py` | 记录实验、追溯版本、校验并恢复内容 |
| `tracefs/visual.py`、`visual_worker.py`、`visual_qwen.py` | 管理本机推理进程、更新图库、编码和排序 |
| `disk-rs/` | Rust 全磁盘文件搜索引擎 |
| `winbuild/Shell.cs`、`web/` | C# 桌面窗口、WebView2 和本地网页界面 |

视觉搜图采用 [Qwen3-VL-Embedding](https://github.com/QwenLM/Qwen3-VL-Embedding) 的图文编码模型。按目录分库的设计参考了 [VecDir](https://github.com/alpaim/vecDir)，文字、参考图与筛选组合的交互参考了 [find-image](https://github.com/ceveyne/find-image-docs)。这两个应用均无需安装。随包组件见[第三方说明](winbuild/THIRD_PARTY.txt)。

### 运行测试

在 Windows 上运行完整测试前，准备 Python 3.12、Pillow、NumPy 和 `runtime/tracefs-disk.exe`。从 Git 仓库检出源码时，请先按[搜索引擎构建说明](disk-rs/README.md)编译 Rust 子进程。构建完整桌面程序见[Windows 构建说明](winbuild/README.md)。

```powershell
python -B -m unittest discover -v
```

常规测试使用隔离临时目录和独立 Python 进程。窗口测试使用 `python -B -m unittest -v tests.gui_live`，不访问个人文件。真实 Ubuntu 使用 `python -B -m unittest -v tests.live_wsl`，可设置环境变量 `TRACEFS_DISTRO` 选择发行版。本次发行的[验证记录](docs/verification.md)列出了实际运行的检查和测试范围。
