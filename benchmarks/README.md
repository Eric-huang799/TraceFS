# TraceFS 性能实验与复验

## 1.3.0 本机四档实测

在同一台 Windows 电脑上切换软件策略。脚本不改电源计划或处理器亲和性。四个档位各测四轮，每档在每个执行位置出现一次。首次快照、原样复扫和整份恢复使用相同的 128 个 4 KiB 文件，每轮重建临时库。恢复后另做逐字节校验。文件索引查询、归档查询和血缘追溯均预热一次，再取七次中位数。汇总表给出每个档位四轮的中位数。

仅复核已发布数据时，从项目根目录运行下列命令。工具会核对样本、实际线程池配置、文件计数、查询结果与中位数，重建 `dashboard.html`、`editions.csv` 和 `visual.json`。只看文件核心时可省略 `--visual-dir`。

```powershell
$data = "performance/editions-1.3.0"
python -B -S -X utf8 -m benchmarks.edition_summary --input "$data/measurements.json" --visual-dir "$data/visual.json" --out work/replay-1.3.0
```

重新测量需要 Python 3.12、psutil、Windows .NET Framework 的 x64 C# 编译器和 [Rust 索引程序](../disk-rs/README.md) `runtime/tracefs-disk.exe`。脚本临时编译与安装器相同的硬件探测程序，按本机配置解析每个档位，核对桌面和 Agent 的快照并发上限，再按桌面策略调用共享核心计时。若硬件无法启用全部档位，使用 `--tier Dorian` 等命令单独测试可用档位。向下调整过的结果不会记为高档实测。

```powershell
$out = "work/measure-1.3.0"
python -B -X utf8 -m benchmarks.edition_core --all --out "$out/core"
python -B -S -X utf8 -m benchmarks.edition_summary --input "$out/core/measurements.json" --out "$out/core"
```

视觉测试可选。按[本地推理说明](../docs/local-ai.md)准备好视觉环境和模型，设置 `TRACEFS_VISUAL_PYTHON` 与 `TRACEFS_MODELS`，使用安装了 Pillow 的主解释器。每档单独启动一次，先用 8 张合成图建库，再分别执行一次文字与参考图检索。计时含首屏预览和按策略发生的模型重载。Locrian 仅验证视觉与下载均关闭。

```powershell
$env:HF_HUB_OFFLINE = "1"
$env:TRANSFORMERS_OFFLINE = "1"
foreach ($tier in "Lydian", "Ionian", "Dorian", "Locrian") {
    python -B -X utf8 -m benchmarks.edition_visual --tier $tier --out "$out/visual/$tier"
    if ($LASTEXITCODE) { throw "视觉测试失败 $tier" }
}
python -B -S -X utf8 -m benchmarks.edition_summary --input "$out/core/measurements.json" --visual-dir "$out/visual" --out "$out/core"
```

本机不同档位的时间不能直接当成多台不同性能电脑的结果。旧版的 CPU 限制实验另列，避免把电源设置、缓存状态和软件版本的变化混在一起解释。

## 1.2.0beta1 四档性能与历史版本对照

[报告、测量边界及完整命令](../performance/editions-1.2.0beta1/REPORT.md)提供四档核心与视觉实测、未限 CPU 的对照，以及与 1.1.5beta 同规模的压力测试。仅需重建表格和交互看板时，在项目根目录运行以下命令。该命令只读取已发布数据，输出到新目录，无需切换电源计划或加载模型。

```powershell
python -B -m benchmarks.edition_summary --input performance/editions-1.2.0beta1/measurements.json --out work/report-1.2.0beta1
```

## 全库视觉检索

先按 [本地推理说明](../docs/local-ai.md) 准备 Python 环境和本地模型。以下实验只使用临时测试数据。前两项加载真实模型，最后一项只测 SQLite 和向量排序。发布前的记录见 `performance/visual-2.3.json`。原始计时文件保留开发阶段的编号与程序摘要。公开版的程序摘要见 Release 附件中的 SHA256.txt。

```powershell
python -B -X utf8 -m benchmarks.visual
python -B -X utf8 -m benchmarks.visual_batches
python -B -X utf8 -m benchmarks.visual_scale
```

第一项将 8 个目标置于按修改时间倒序的第 129 至 136 位，统计文字检索名次与首屏 12 张预览耗时，另测缩放参考图、仅 WebP 和重复更新。第二项用 48 张 1600×1056 图分别测试批量上限 6、12、24，超时提前提交。第三项写入 1 万和 10 万个随机单位向量，单列首次读取及同一范围缓存后的 7 次耗时，排除模型加载、查询编码、预览及界面耗时。

## 图片筛选回归与目录布局实验

下面两条命令只索引临时生成的目录，依赖 Pillow 和随包的 Rust 子进程。第一条生成 1 张旧 WebP 和 4097 份较新的 JPG，核对三种写法与空结果。第二条比较现版同目录检索与单层父目录原型，交替执行，预热一轮后每个查询各测 7 次。原型限于本组小样本，对同目录以外的图片只接受脚本明确列出的 results 或 figures 相对路径。它尚未接入桌面检索，也未在全盘上测量。

```powershell
python -B -X utf8 -m benchmarks.picture_formats
python -B -X utf8 -m benchmarks.matlab_layout
```

先看 [离线实测报告](../performance/TraceFS-performance.html) 或 [五页图表](../performance/TraceFS-performance.pdf)。以下命令均从 TraceFS 项目根目录的 Windows PowerShell 执行。

## 仅复核现有数据

```powershell
python -B -S -m benchmarks.analysis performance\data
python -B -S -m benchmarks.report performance\data performance\figures work-report-check.html
```

第一条核对文件与索引计时覆盖、三轮配对、数据集指纹、对象增量、恢复计数及归因候选集合。首行应为 `1218 1792 22704 1700265984 27`，依次是两组计时行数、整份恢复的文件数与字节数、单文件恢复次数。第二条还会校验自动记录的 32 条计时、输出摘要与归档上限实验。两条命令均不启动 WSL。

## 在本机重跑

本次环境为 Windows 11、Python 3.12.7、SQLite 3.45.3、WSL 2 Ubuntu-24.04 和 Linux Python 3.12.3。完整报告使用 Windows 端的 psutil 7.2.2 采集峰值工作集，图表使用 matplotlib 3.11.2 和微软雅黑。运行 TraceFS 本身无需安装这两个包。先确认 WSL 可以访问项目目录。

```powershell
python -B -m benchmarks.disk --smoke --distro Ubuntu-24.04 --out work\smoke-new
python -B -m benchmarks.index --smoke --out work\smoke-new
python -B -S -m benchmarks.run_cost --smoke --distro Ubuntu-24.04 --out work\smoke-new
```

小样本用于检查环境。完整实验需要另用一个全新目录。为保护已有逐次记录，脚本遇到同名原始 CSV 会停止。临时源文件、测试库和恢复目标随实验清理。此次文件实验约 5 分钟，索引和绘图实验另计。

```powershell
python -B -m benchmarks.disk --distro Ubuntu-24.04 --out work\run-new
python -B -m benchmarks.index --out work\run-new
python -B -S -m benchmarks.run_cost --distro Ubuntu-24.04 --out work\run-new
python -B -S -m benchmarks.analysis work\run-new
python -B -m benchmarks.figures work\run-new work\charts-new
python -B -S -m benchmarks.report work\run-new work\charts-new work\report-new.html
```

只测 Windows 可省略两处 `--distro Ubuntu-24.04`，保留原始数据。汇总和出图要求有完整的跨环境配对数据。图表和报告中的数值由原始表计算，日期、图题和部分结果解读按本次实验撰写。换机器或更换负载后需结合新数据重审文字和坐标范围。

## 数据字典与口径

| 文件 | 记录内容 |
| --- | --- |
| `disk.csv` 与 `disk.json` | 每轮每项的耗时、数量、单文件大小、不同内容数、改动数、新增对象字节、核对数、初始目录指纹和环境。Windows 6 组，WSL 3 组，各自独立建库 3 次。 |
| `index.csv` 与 `index.json` | 1 千、1 万、10 万、100 万条测试版本记录。每档建库一次，每种查询预热一次。摘要反查使用打开的数据库，无源文件和归档对象可读取。独立命令行另计。 |
| `run.csv` | 真实绘图脚本与自动记录按执行环境和序号一一配对。每端预热一对，交替顺序测 8 对，逐对相减再取中位数。 |
| `accuracy.json` | 6 类共 24 个预设案例，逐项保留预期和三种方法的候选集合。只评价这些案例。 |
| `boundary.json` | 64 MiB 及多 1 字节的边界行为、整份恢复的阻止条件和单文件可恢复性。 |
| `summary.csv` | 文件与索引的样本量、最小值、中位数、最近秩 P95 及最大值。小样本 P95 可能等于最大值。报告对少于 20 次的组不展示 P95。 |

`ms` 是单调时钟测得的实际等待毫秒数，`cpu_ms` 只含 Windows 主进程。目录由固定种子生成，各组改动文件数量为总数的 5% 四舍五入，最少一个，8 文件组实际改动 12.5%。重扫会读取全部源文件，去重只减少对象写入。恢复计时包括内置校验，在计时外还会独立枚举目录并逐项比对路径和 SHA-256。

采集和恢复均使用临时目录。WSL 端从 Linux 文件系统采集，归档及恢复写入 Windows。未清空系统缓存，发行版已运行。相同工作负载先测 Windows 再测 WSL。单机测量不用于推算并发能力、全盘扫描性能或与其他产品的速度差异。
