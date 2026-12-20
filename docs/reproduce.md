# 实验材料迁移和环境比对

TraceFS 可以把一次成功运行登记的脚本、输入、配置和依赖清单复制到全新目录。另一台电脑即使没有原归档库，也能核对文件。检查、比对、导出和校验都不会执行项目脚本、安装包或访问软件源。

## 为运行关联环境清单

在实验实际使用的 Python 环境中运行以下示例。这个解释器需要能导入 TraceFS。建议从项目之外的可信目录调用，并把示例中的路径换成自己的路径。环境采集读取 Python 发行包元数据，不会导入项目模块。桌面程序自带的解释器不能代表实验环境。

假设 `D:\study` 中已有 `train.py`、`data\train.csv`、`settings.json` 和上一次运行的 `results\metrics.json`。使用 `record` 可以只补录已有结果。确认环境仍与实验当时一致后再添加清单。如果已经变化，请使用原始清单或省略环境配置，避免把今天的环境误标为历史环境。

```powershell
python -m tracefs environment --out D:\study\tracefs-environment.json
python -m tracefs --repo D:\archive snapshot D:\study --label S01
python -m tracefs --repo D:\archive record S01 --run trial01 --script train.py --input data/train.csv --config settings.json --config tracefs-environment.json --output results/metrics.json
python -m tracefs --repo D:\archive --json check-run S01 trial01
```

- 清单文件必须尚不存在。采集结果含 Python、系统和架构信息、包名和版本、跳过项数。包名本身也可能暴露项目细节。
- 已采用 `run` 或 Python 实验记录接口的项目可以把同一份清单加入配置列表。`run` 会执行指定脚本，仅在明确需要运行可信代码时使用。每个脚本引用的本地模块、配置和数据需逐个登记。
- 只从这次运行登记为配置的 JSON 中查找唯一一份格式正确且通过内容校验的清单，单份上限 4 MiB。推荐使用 `tracefs-environment.json`。未登记、未归档、无效或存在歧义时，界面会提示无法确定依赖版本。无法补回过往未采集的信息。
- `inputs_ready` 表示已登记的上游文件可从库内恢复。仅存摘要、对象缺失、损坏或路径冲突会阻止导出。输出文件本身不参与这项检查。

## 比较另一台电脑

在目标解释器中单独采集 `candidate.json`，将它复制到检查电脑，再执行第二行。桌面端在运行记录中选择“检查实验材料” → “比对环境”，选中同一份 JSON 即可。

```powershell
python -m tracefs environment --out D:\candidate.json
python -m tracefs --repo D:\archive compare-env S01 trial01 --against D:\candidate.json
```

源码环境下省略 `--against` 可直接比对当前解释器。打包版需要显式选择外部清单。`missing` 表示目标缺少的包，`extra` 表示目标新增的包，`changed` 表示版本字符串有差异，`runtime` 给出 Python 或系统差异。包名忽略大小写，点、横线和下划线按统一形式处理。`matching` 仅针对已记录的字段。即便相同也需核查跳过项、多个版本、驱动、模型和其它外部依赖。

## 导出与接收

在“检查实验材料”中选择“导出实验材料”，或执行下方命令。父目录必须存在，目标目录必须尚不存在且位于原项目及归档库以外。若快照来源是整盘，请另选可控的存放位置。先审阅脚本、配置、数据和包名，确认可以分享。导出会保留这些文件的原始字节，其中可能有凭据或隐私数据。

```powershell
python -m tracefs --repo D:\archive export-run S01 trial01 --to D:\transfer\trial01
```

| 材料 | 用途 |
| --- | --- |
| `project/` | 按相对路径保存脚本、输入和配置。同一文件声明多个角色时只复制一次 |
| `REPRODUCE.txt` | 手动复现步骤与安全提醒 |
| `environment.json` | 有唯一合法清单时，保留归档中清单的原始字节 |
| `requirements.txt` | 有清单时生成的版本参考。多个版本共存的包只列为注释。可能含无关包，不是最小依赖集 |
| `manifest.json` | 快照与运行标识、记录方式、材料路径、角色、大小和 SHA-256，以及原输出的路径、大小和摘要 |
| `manifest.sha256` | `manifest.json` 的摘要，供离线检查传输错误 |

导出先在目标父目录内生成临时副本，逐文件复核后才发布。导出结果中的 `files` 和 `bytes` 统计清单列出的材料，不含清单及其摘要文件。单独保存返回的 `manifest_sha256`，通过可信渠道另行告知接收方。无需发送整个归档库。请保持原始文件的换行符和编码。

接收方可以从桌面菜单选择“校验实验材料包”，或在材料目录以外通过命令行检查。命令提示时粘贴另行收到的清单摘要。

```powershell
$digest = Read-Host "请输入提供方单独发送的 64 位 SHA-256"
python -m tracefs verify-bundle E:\received\trial01 --sha256 $digest
```

校验失败时命令返回非零状态。`issue_count` 是发现的问题数，`issues` 最多列出 100 项。未登记的新文件、链接、缺失或篡改文件会导致校验失败。省略外部摘要时，仅确认包内文件和清单相互一致。清单和材料一起被改写时，包内摘要无法证明来源。

确认材料可信后，阅读 `REPRODUCE.txt`，在隔离环境中的工作副本上手动核对依赖来源、启动参数、随机种子及数据权限。请保留原始材料包不变。新输出可以与 `expected_outputs` 的 SHA-256 对照，非确定性实验仍需要用原始实验指标评估。
