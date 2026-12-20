# TraceFS 1.3.0 命令行

以下命令在源码根目录用 Python 3.12 运行。使用桌面版或 Agent 安装包时，可在安装目录中执行 `.\TraceFS-Agent.exe cli --help` 查看支持的命令和授权方式。详见 [Agent 接入](agent.md)。

## 搜索与保护

可按需读取 [PDF 与图片文字](pdf-ocr.md)，也可[迁移实验材料与对比环境](reproduce.md)。以下命令通过相同的本机用户配置启动、查询和停止单个独立保护进程。用现有库测试，源目录须与库互不包含。关闭终端后继续运行，注销或重启后停止。

```powershell
python -m tracefs --repo D:\Archive\.tracefs grep V2 "实验数据" --pdf --ocr
python -m tracefs --repo D:\Archive\.tracefs background start D:\Sample --minutes 30
python -m tracefs background status
python -m tracefs background stop
```

`protect` 与 `background start` 省略 `--keep` 时不清理。明确加上 `--keep N` 会在完整新快照提交后永久清理同一来源超出 N 份的受管版本。未启用策略时创建的版本、手动快照、重命名过的版本、已关联运行的版本、空快照和包含超出单文件上限项目的快照不会进入策略。建议先在测试目录验证。

## 归档工具

在源码目录运行。将 `$repo` 指向已有的测试库，把快照名、文件相对路径和登记的运行编号改成实际值。

```powershell
$repo = 'D:\Archive\.tracefs'
python -m tracefs --repo $repo diff V1 V2 --kind modified --offset 0 --limit 100
python -m tracefs --repo $repo history V2 src/plot.py
python -m tracefs --repo $repo grep V2 'learning_rate'
python -m tracefs --repo $repo health --limit 100
python -m tracefs --repo $repo check-run V2 L07
```

`health` 的 `--limit` 仅限制异常明细数量。`grep` 仅查一个快照中已归档且支持的正文。`check-run` 不执行实验。用 `python -m tracefs environment --out .\environment.json` 可新建当前 Python 环境清单，不能据此确定历史运行环境。

以下命令会写入归档库。请使用独立于该库的本地小目录。省略 `--minutes` 只检查一次，定时模式按 Ctrl+C 停止。每轮重新读取文件并比对路径和内容，单文件超过归档上限时仅保存摘要。

```powershell
python -m tracefs --repo $repo protect 'D:\Sample' --max-mib 64 --minutes 30
```

本地快照默认只保存不超过 64 MiB 的文件内容。超过上限的文件仍计算 SHA-256 并记入清单，仅凭摘要无法恢复文件。Windows 处理达到 16 MiB 的普通本地文件时，归档和恢复会尝试无缓冲写入，不支持时从头按常规方式复制。写入和校验故障会中止快照，`--best-effort` 也不会忽略这些故障。详见[提交顺序与中断处理](reliability.md)。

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

### 追溯数据血缘

成功运行里登记的脚本、输入、配置和输出构成按内容摘要连接的血缘图。下面的命令从一份输出向上游追溯，或从一份数据向下游查看受影响的输出；查询可以是现有文件，也可以是完整 SHA-256：

```powershell
python -m tracefs --repo "$repo" lineage "$demo\loss.png" --direction upstream
python -m tracefs --repo "$repo" lineage "$demo\loss.png" --direction downstream --depth 2
python -m tracefs --repo "$repo" lineage "$demo\loss.png" --compare "$demo\other.png"
python -m tracefs --repo "$repo" lineage "$demo\loss.png" --mermaid
```

- 默认同时查看上下游。上游包括脚本、输入和配置；下游是输出，也就是一旦该内容改变就需要重新生成的实验产物。
- `--depth` 限制追溯层数：`1` 只看直接依赖，省略时遍历到边界。遍历按内容摘要记忆节点，遇到循环也会终止。
- 边只来自已经提交的成功运行。普通快照不会自动产生运行记录，失败运行和静态扫描得到的候选依赖也不产生边；内容相同的不同路径、改名副本和不同快照共享同一个节点。
- `--compare` 比较两个内容各自的上游血缘（含自身），列出共同节点和各自独有的节点；`--mermaid` 在文本结果后追加 Mermaid 流程图源码，可粘贴到 Markdown 文档或 PPT 素材中。
- Python 接口在 `tracefs.lineage`：`trace_ancestors(db, sha256, depth=None)`、`trace_descendants(...)`、`find_affected_outputs(...)`、`compare_lineage(db, a, b)` 和 `mermaid(graph)`。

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

请先选择一个小的、允许保存其内容的目录。以下命令假设该目录叫 `sample`，含指定的三个文件。归档库可以放在采集目录之外，也可以放在采集目录之内；位于采集目录内时，归档库目录会被自动排除，不会进入快照。省略 `--repo` 时默认用当前工作目录下的 `.tracefs`。

```powershell
python -m tracefs snapshot sample --label S1 --env local
python -m tracefs record S1 --run R1 --script plot.py --input scores.csv --output loss.png
python -m tracefs trace sample\loss.png
python -m tracefs restore S1 --to recovered
```

- 默认归档不超过 64 MiB 的单个文件，大文件只记摘要。可显式指定 `--max-mib 256` 或对整次快照用 `--index-only`。若库中已有相同字节，旧清单也可复用。归档按原始字节保存，未加密。
- 快照标签在库内唯一。只采集普通文件，遇到链接、联接点或读取失败，整次快照不提交。加 `--best-effort` 后，链接、联接点、无法读取的目录/文件、脱机或占位文件以及采集时正在变化的文件会被跳过并记录在快照详情中，其余内容照常提交；整盘快照（如 `C:\`）建议使用此选项。归档保留相对路径和字节，未保存空目录、权限、时间属性或 NTFS 备用数据流。归档库目录位于采集目录内时会被自动排除。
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

本地 Windows 实验将 `$root` 换为本地路径，去掉 `--wsl Ubuntu-24.04`。归档库放在源目录外，或放在源目录内但会被自动排除。脚本和各角色路径都相对项目根目录，运行时也以它为工作目录。Linux 与 Windows 的位置分别记录，未自动合并挂载别名。

- `run` 在执行前记录脚本、输入、配置及已存在输出的摘要。运行后逐项判定输出新建、内容变化或文件实例替换，并核对快照。只修改时间和原地重写同样字节都不能证明生成，系统不会把旧文件归给本次运行。执行报错或输入发生变化时也不发布成功记录。用 `runs` 查看失败原因。
- 运行记录仅覆盖声明的角色。文件状态与摘要可以核对运行前后版本，不能证明某行代码确实读取过某个文件。脚本失败时，它本身已经写出的文件不会自动撤销。目录快照仍采集整个选定目录。
- `trace` 默认使用 WSL 最近一次完整快照，显示采集时间，不启动发行版。追加 `--live` 可向正在运行的发行版核对最新匹配项。发行版停止或路径不可访问时保留旧记录。时间使用 UTC。
- `restore --file` 精确选取一个相对路径，保留子目录层级。即使其他文件只有摘要，所选文件有完整对象就能恢复。缺省时要求整份快照都通过预检。Linux 中只有大小写不同的名称可分别采集和单独恢复，整份恢复到 Windows 会预先报告冲突。

## 管理快照

桌面端可右键快照打开管理菜单（详情、恢复、重命名、再建、删除）；命令行提供同样的操作：

```powershell
python -m tracefs --repo $repo info S1
python -m tracefs --repo $repo rename S1 S2
python -m tracefs --repo $repo delete S2 --dry-run
python -m tracefs --repo $repo delete S2
python -m tracefs --repo $repo gc --dry-run
python -m tracefs --repo $repo gc
```

- `delete` 同时删除快照的版本、运行记录、跳过记录；只删除不再被其它快照引用的归档对象，共享对象保留。`--keep-objects` 只删目录记录、保留对象文件，之后可用 `gc` 回收；`--vacuum` 删除后压缩 SQLite 文件。
- `gc` 清理没有任何版本引用的内容记录和对象，并报告已归档但缺少对象的条目（只报告，不删除版本记录）。
- `info` 显示文件数、不同内容数、归档占用、删除可释放字节、与其它快照共享的字节、运行数和跳过的项目。
- 删除不可撤销。桌面端删除前会显示可释放空间和共享空间，并要求二次确认。
- 同一归档库上的创建快照、恢复、重命名、删除快照和 `gc` 互斥：另一个进程正在进行这些操作时，后来的操作会提示「归档库正在进行其它整理操作，请稍后重试」。`info` 和查询不占用该维护锁。
- `snapshot`、`delete`、`gc` 和 `restore` 收到 Ctrl-C 时会先走取消检查并保留能写入的结果。中断或取消的长操作以退出码 1 结束，stdout 的 JSON 仍保留已完成的部分结果：删除快照记录已经提交时返回 `snapshot_removed=true`、`needs_gc=true`、`cancelled=true`，同时 `deleted=false`；清理返回已删除对象数和 `cancelled=true`。这两类情况都可以再运行一次 `gc` 回收剩余对象。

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
