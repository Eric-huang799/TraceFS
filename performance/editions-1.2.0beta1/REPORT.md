# TraceFS 1.2.0beta1 性能实测

2026-12-20 · Windows x64 · Core Ultra 9 275HX · NVIDIA GeForce RTX 5080 Laptop GPU · 31.43 GiB 内存

**哪一项最影响等待时间？** 首次全盘扫描用了 123.09 秒。复用缓存时，启动后 0.82 秒就拿到了第一条探测结果。视觉搜图的差距则主要出现在模型加载阶段。Dorian 本次文字查询共 35.48 秒，其中 30.55 秒用于重新加载模型，约占 86%。

[四档 CSV](editions.csv) · [历史对照 CSV](history.csv) · [脱敏测量样本](measurements.json) · [复测脚本](../../benchmarks/edition_summary.py)

## 一、四档在同一台电脑上的表现

同一台 Core Ultra 9 275HX、RTX 5080 Laptop GPU 电脑，接通交流电。四档分别设置 Windows 最大处理器状态和测试进程可用逻辑处理器数。百分比表示 CPU 策略上限，无法换算成整机瓦数。显卡驱动不支持读取可调功耗上限，测试仅读取整卡功耗，未修改 GPU 设置。

| 桌面版 / 内核 | CPU 上限 · 可用逻辑处理器 | 首次快照 | 整份恢复 | 8 张图片冷建库 | 文字搜图 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Lydian / Lydix | 100% · 24 | 1.08 s | 0.48 s | 13.11 s | 0.094 s |
| Ionian / Ionix | 80% · 12 | 1.62 s | 0.95 s | 29.84 s | 0.326 s |
| Dorian / Dorix | 65% · 8 | 1.68 s | 0.95 s | 115.57 s | 35.479 s |
| Locrian / Locrix | 45% · 4 | 1.74 s | 1.01 s | 关闭 | 关闭 |

每档用相同的 128 个 4 KiB 文件，交替测试 3 轮取中位数。视觉使用相同的 8 张合成图单轮测试，冷建库包含进程和模型启动，随后计时一次文字检索。四档共享文件核心，内核名称表示对应策略。所有结果来自同一台电脑，无法代表独立核显或老旧设备。

### 文件操作与追溯

| 桌面版 / Agent 内核 | 最大处理器状态 · 逻辑处理器 | 首次快照 | 原样重扫 | 整份恢复 | 文件查询 | 上游追溯 | 进程树峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lydian / Lydix | 100% · 24 | 1.08 s | 100.9 ms | 477.8 ms | 1.049 ms | 1.867 ms | 37.8 MiB |
| Ionian / Ionix | 80% · 12 | 1.62 s | 253.8 ms | 953.2 ms | 2.500 ms | 4.790 ms | 52.9 MiB |
| Dorian / Dorix | 65% · 8 | 1.68 s | 245.0 ms | 950.0 ms | 2.547 ms | 4.707 ms | 52.8 MiB |
| Locrian / Locrix | 45% · 4 | 1.74 s | 240.8 ms | 1007.0 ms | 2.393 ms | 4.655 ms | 52.8 MiB |

四个档位都对同一份数据执行首次快照、未改动重扫、整份恢复和字节核验，测量期间只改变处理器策略和可调度的逻辑处理器。每次首次写入 128 个对象，共 524,288 字节，第二次新增 0 字节。每次恢复都通过了内置校验和额外逐字节比对，额外比对时间不计入恢复。Rust 文件查询命中 128 项，血缘样例包含 126 次运行、128 个节点和 252 条边。

每轮搜索和血缘查询均预热 1 次，再取 7 次中位数。表中各列取 3 轮中位数。进程树峰值列取每轮采样峰值的中位数。三轮依次采用 Lydian → Ionian → Dorian → Locrian、完全逆序、Dorian → Lydian → Locrian → Ionian。每个档位测完后都恢复起始电源计划。

本机的 Windows 处理器性能计数器在 Dorian 与 Locrian 两组很接近。CPU 状态按 65% 和 45% 设置，并不保证时钟频率或速度等比例变化。单次查询只有数毫秒，不能据此给相邻两档排名。

### 视觉功能

| 档位 | 精度 · 批量上限 · 线程 | 首次建库 | 文字搜图 | 参考图搜图 | 进程树峰值 | 整卡显存峰值 | 整卡功耗峰值 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lydian | BF16 · 24 · 6 | 13.11 s | 0.094 s | 0.167 s | 4.58 GiB | 5186 MiB | 56.3 W |
| Ionian | FP16 · 8 · 4 | 29.84 s | 0.326 s | 0.223 s | 8.66 GiB | 5186 MiB | 48.1 W |
| Dorian | FP32 · 1 · 2 | 115.57 s | 35.479 s | 35.476 s | 12.64 GiB | 454 MiB | 9.2 W |
| Locrian | 关闭 | — | — | — | — | — | — |

各次使用相同的 8 张 480 × 352 合成图，在独立目录新建图库。每组建库后各执行一次文字检索、一次缩放到 282 × 208 的参考图检索。采用真实 Qwen3-VL-Embedding-2B 权重，全程离线。冷启动包括新工作进程和模型加载，排除生成样本、验证 Python 环境、窗口绘制和模型下载。查询耗时包含进程通信、首屏预览和按档位发生的模型重载。批量上限取运行时报告值，8 张样本无法填满 Lydian 的大批次。

- Lydian 和 Ionian 查询前模型仍在内存中。Dorian 在每次操作后退出 CPU 工作进程，下一次检索需重新加载模型。可用内存较小的设备应先评估能否给 CPU 模型留出至少 10 GiB 可用空间。这是程序的加载门槛，无法保证峰值低于 10 GiB。
- Ionian 本轮的进程树工作集峰值高于 Lydian，缩小批次没有消除模型加载时的瞬时内存开销。两档都使用这台电脑的同一块显卡，无法据此证明 4 GiB 显卡可以完全驻留模型。
- Locrian 的视觉会话和下载接口按设计拒绝，耗时留空。Dorian 只用 CPU 推理，整卡读数仍会包含桌面和其他进程占用。
- 资源读数每约 200 毫秒采样一次。RSS 为测试进程及子进程工作集之和，共享页可能重复统计。整卡功耗取 NVML 返回的板卡功率读数中的最大值，显存取全卡已使用量峰值。两者均含其他程序开销，可能遗漏短时峰值。未测 CPU 或整机瓦数。

### 同一策略下解除 CPU 限制的对照

| 档位 | 最大处理器状态 · 逻辑处理器 | 8 张冷建库 | 一次文字搜索 | 一次参考图搜索 | 建库时模型加载 | 查询前已有模型 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Lydian | 100% · 24 | 13.11 s | 0.094 s | 0.167 s | 11.94 s | 是 |
| Ionian | 100% · 24 | 13.28 s | 0.131 s | 0.113 s | 12.01 s | 是 |
| Ionian | 80% · 12 | 29.84 s | 0.326 s | 0.223 s | 27.20 s | 是 |
| Dorian | 100% · 24 | 48.65 s | 13.927 s | 15.283 s | 11.74 s | 否 |
| Dorian | 65% · 8 | 115.57 s | 35.479 s | 35.476 s | 28.27 s | 否 |

保留相同模型、测试图、查询和档位，恢复原始电源方案与全部 24 个逻辑处理器。每组只测一轮，系统文件缓存和散热状态可能变化。Dorian 仍为双线程 CPU 编码。独显型号、可用显存、系统内存与固态硬盘均未更换。

### Lydian 的 1,024 张图库

从空索引开始，实际 VisualSession 工作进程完成建库用时 **47.10 秒**，其中模型加载 11.99 秒。模型就绪后的工作进程建库阶段为 29.42 张/秒。8 条文字查询首屏返回中位数 **114.3 毫秒**，首位命中 7/8。整卡功耗采样峰值为 156.7 W，显存峰值为 5840 MiB。

下节的历史视觉基准直接调用通用自动档编码器，模型预先载入，查询不计预览。两种方式的起点、工作线程和计时边界不同。

## 二、旧版与新版的同规模记录

通用压力测试使用原始平衡电源方案。两版采集日期、系统盘内容、系统缓存、功耗及后台负载可能不同。表中变化描述两次本机记录，不能单独归因于软件改动。

| 场景 | 样本 | 1.1.5beta | 1.2.0beta1 | 数值变化 | 统计方式 |
| --- | --- | ---: | ---: | ---: | --- |
| 全盘首次扫描 | 系统盘元数据 | 56.94 秒 | 123.094 秒 | +116.2% | 条目和系统缓存有变化，新版生成持久缓存 |
| 按扩展名搜索 | ext:png | 10.105 毫秒 | 9.343 毫秒 | -7.5% | 完整扫描后预热 1 次，测 7 次 |
| 首次快照 | 4,096 × 4 KiB | 44.255 秒 | 41.376 秒 | -6.5% | 固定样本，3 轮中位数 |
| 整份恢复 | 4,096 × 4 KiB | 31.04 秒 | 36.648 秒 | +18.1% | 固定样本，3 轮中位数 |
| 首次快照 | 20,000 × 4 KiB | 253.104 秒 | 234.48 秒 | -7.4% | 全部内容唯一，单轮 |
| 整份恢复 | 20,000 × 4 KiB | 172.366 秒 | 199.153 秒 | +15.5% | 全部内容唯一，单轮 |
| 去重快照 | 20,000 份文件，1,000 份内容 | 65.232 秒 | 79.511 秒 | +21.9% | 仅写入 1,000 个内容对象 |
| 版本建库 | 100 万条 | 81.222 秒 | 54.672 秒 | -32.7% | 模拟版本元数据，单次 |
| 摘要反查 | 100 万条 | 36 微秒 | 20.5 微秒 | -43.1% | 数据库已打开，101 次中位数 |
| 上游追溯 | 10 万次运行，20 万条边 | 5.662 秒 | 4.219 秒 | -25.5% | 3 次中位数 |
| 比较上游 | 相邻的两个输出 | 12.65 秒 | 9.26 秒 | -26.8% | 3 次中位数 |
| 视觉建库 | 1,024 张，480 × 352 | 24.483 张/秒 | 23.578 张/秒 | -3.7% | 通用自动策略，已加载模型 |
| 文字搜图 | 1,024 张，8 道题 | 38.78 毫秒 | 60.07 毫秒 | +54.9% | 通用自动策略，不含首屏缩略图 |
| 文字首位命中 | 同一组 8 道题 | 7 /8 | 7 /8 | +0.0% | 仅适用于这组样本 |
| 向量首次读取 | 100 万 × 2,048 维 | 59.891 秒 | 14.706 秒 | -75.4% | 全缓存，含候选读取和排序 |
| 向量缓存查询 | 100 万 × 2,048 维 | 793.246 毫秒 | 605.489 毫秒 | -23.7% | 同一矩阵上 7 次中位数 |

数值变化为（新版值 ÷ 旧版值 − 1）× 100%。时间和延迟越小越好，吞吐及命中数越大越好。计时未主动清除 Windows 文件缓存。

- **磁盘。** 新版扫描了 3,784,436 项，跳过 9,270 项。已有索引缓存时，从启动到首个探测查询返回为 **0.82 秒**，后台重新校准到 **38.19 秒**完成。首次扫描用时 **123.09 秒**。旧版这轮没有复用缓存。 新版首次写出的缓存为 207.5 MiB。两次首轮分别扫描 3,792,191 和 3,784,436 项。首次与复用缓存两轮用同一份临时配置。磁盘查询取完整扫描后的 7 次中位数，未公开查询命中的文件或个人目录。
- **归档。** 4,096 文件测试使用与上一版相同指纹的样本。2 万份文件测试为单次压力测量。内容全部不同时写入 81,920,000 字节，只有 1,000 份不同内容时写入 4,096,000 字节，即前者的 5%。去重组首次快照耗时为独立内容组的 33.9%。内容占用与时间节省应分别判断。
- **检索。** 100 万版本为合成元数据。反查发生在已打开的 SQLite 数据库中。血缘遍历使用 10 万次连续运行，分别重复 3 次核对返回节点和边。
- **视觉。** 同口径建库使用 1,024 张固定种子的合成图。新旧通用自动档均为 BF16、批量上限 24，重复更新均复用了 1,024 个向量。命中只对这 8 个问题成立。
- **向量。** 最初可用内存不足，脚本按保护阈值跳过。待其他工作结束后，在新进程中按原阈值成功重试。 Dorian 分块模式另测了 100 万条，首次读取及排序 13.14 秒，复查 12.05 秒，查询进程峰值 424 MiB。两次均重新读取向量，不与全缓存热查询比较。 全缓存首次查询包含候选读取和排序，热查询复用 7,812.5 MiB 的 FP32 矩阵。流式测试按 512 行分块，BLAS 线程设为 1。两次均找回目标向量，保留的矩阵块数为 0。向量实验不加载视觉模型，也不解码图片。

## 三、如何复核

软件核心对应 [v1.2.0beta1](https://github.com/Eric-huang799/TraceFS/tree/v1.2.0beta1)，测试使用 Python 3.12.7、SQLite 3.45.3 和同版本 Rust 磁盘程序。跨版对照来自 [1.1.5beta 历史报告](../final-2026-12-19/REPORT.md)。本轮只更新测量脚本、结果与文档。

从仓库根目录执行下列命令即可由已发布数据生成两份 CSV 和可离线查看的 `dashboard.html`。该步骤不需要模型或电源权限。

```powershell
python -B -m benchmarks.edition_summary --input performance/editions-1.2.0beta1/measurements.json --out work/report-1.2.0beta1
```

### 重新测量

下列命令用于单台 Windows x64 测试机。请使用带有对应 Rust 磁盘程序的源码目录，并准备 psutil、NumPy、Pillow、pywin32、现有离线视觉解释器与本机模型。设置 `TRACEFS_VISUAL_PYTHON`、`TRACEFS_MODELS`，保持交流供电。显卡计量使用 Windows 系统目录中的 NVIDIA NVML。各组按顺序执行，避免同时进行其他重负载。

原始结果写入专用工作目录。全盘阶段读取指定系统卷的文件元数据，原始日志可能包含本地路径，公开数据只保留字段白名单。带 `--temporary-power-plans` 的命令会在测量期间切换系统的交流电源方案，降低整台电脑的最高处理器状态。每次试验后还原原方案并清理自建副本。不希望切换电源方案时可以使用 `--native` 运行个别档位，结果需要另存，不能冒充限额对照。

```powershell
$run = Join-Path $PWD 'work\performance-120'
$base = Join-Path $run 'baseline'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
python -B -m benchmarks.disk_index --root 'C:\' --out $base
python -B -m benchmarks.index --out $base
python -B -m benchmarks.lineage_scale --scales 100000 --out $base
python -B -m benchmarks.vector_scale --sizes 1000000 --out $base
python -B -m benchmarks.snapshot_scale --scales 20000 --dedupe 20000:1000 --no-large --out $base
python -B -c "from benchmarks import disk;disk.CASES=[c for c in disk.CASES if c[0]=='many'];disk.main()" --out $base
python -B -m benchmarks.visual_stress --images 1024 --oom-batch 0 --out $base
python -B -m benchmarks.edition_limits --temporary-power-plans --preflight
python -B -m benchmarks.edition_limits --temporary-power-plans --workload core --out "$run\core"
python -B -m benchmarks.edition_limits --temporary-power-plans --workload visual --out "$run\visual"
python -B -m benchmarks.edition_limits --native --workload stress --out "$run\lydian"
python -B -m benchmarks.edition_limits --native --workload visual --tier Ionian --out "$run\ionian-native"
python -B -m benchmarks.edition_limits --native --workload visual --tier Dorian --out "$run\dorian-native"
if ((Get-Content "$base\vector_scale.json" -Raw | ConvertFrom-Json).cases[0].skipped) {
  python -B -m benchmarks.vector_scale --sizes 1000000 --out "$run\vector-retry"
  if ((Get-Content "$run\vector-retry\vector_scale.json" -Raw | ConvertFrom-Json).cases[0].skipped) {
    python -B -m benchmarks.vector_scale --sizes 500000 --out "$run\vector-500k"
  }
}
python -B -m benchmarks.vector_stream --sizes 1000000 --out "$run\stream-1m"
python -B -m benchmarks.edition_summary --runs $run --out "$run\report"
```

本轮的四档采样检查按这台 24 逻辑处理器主机校验。换电脑运行时请根据实际硬件调整实验设计，保留原始档位与试验条件。
