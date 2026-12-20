# TraceFS 1.3.0 正式版 · 版本选择

不确定选哪一档时，下载 [**Auto 自动安装器**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Auto-win-x64.exe)。它内含全部八档。选择「桌面版」或「Agent 内核」后，安装器会检测本机硬件并推荐档位。已确定档位时，可直接下载下表中的安装包。两种方式都会在安装非推荐档位前要求单独确认。

| 电脑 | 桌面版 | 仅 Agent 内核 | 快照并发上限 | 视觉策略 |
| --- | --- | --- | ---: | --- |
| 高性能独显，显存 8 GiB 起 | [**Lydian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Lydian-win-x64.exe) | [**Lydix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Lydix-win-x64.exe) | 4 | 支持预热、驻留和较大批次 |
| 中低配独显，显存 4 至不足 8 GiB | [**Ionian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Ionian-win-x64.exe) | [**Ionix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Ionix-win-x64.exe) | 3 | 按需加载，缩小批次，空闲释放 |
| 核显轻薄本或显存不足 4 GiB | [**Dorian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Dorian-win-x64.exe) | [**Dorix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Dorix-win-x64.exe) | 2 | 仅用本地已有模型，CPU 单张处理 |
| 低内存或旧电脑 | [**Locrian**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Locrian-win-x64.exe) | [**Locrix**](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/TraceFS-1.3.0-Locrix-win-x64.exe) | 1 | 关闭视觉与模型下载，保留搜索、快照、追溯和 MCP |

快照并发上限指同一次本地快照中同时处理的文件数，取决于实际生效的档位和逻辑处理器数。大于 1 MiB 的文件每次只处理一个。所有档位都保留 SHA-256 回读校验。

## 安装与更换版本

九个安装器都面向 Windows x64，可离线安装到当前用户可写的新目录，需要 .NET Framework 4.8。桌面版另需 WebView2。程序未签名。安装前可从 [1.3.0 发布页](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0) 下载 [SHA256.txt](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/SHA256.txt)，用 PowerShell 的 `Get-FileHash` 核对所选文件。

安装完成后，桌面版双击 `TraceFS.exe`，内核版在安装目录的 PowerShell 中运行 `.\TraceFS-Agent.exe cli --help`。两者都可运行 `.\TraceFS-Agent.exe cli edition` 查看所选版本、建议版本、实际资源档位及下载权限。Agent 内核采用和桌面版相同的运行策略，`tier` 对应左侧桌面版名称。

升级或换档时请安装到新目录，保留旧目录和归档库备份，退出旧进程后再连接原库。随程序保留 `TraceFS.edition.json`。手动配置的 MCP 客户端需要将程序路径指向新目录。卸载前停用自动保护和右键菜单，断开客户端，随后移除程序目录和对应快捷方式。归档库、用户设置、索引和模型独立保留。

## 资源与下载

- 可识别的物理内存低于 7.5 GiB 或逻辑处理器少于 4 个时，优先推荐 Locrian 或 Locrix。探测失败时关闭视觉和模型下载。
- 选低档会降低运行上限。选高档仍会按实际资源限制。程序还会检查 CUDA 可用性，非 CUDA 显卡或驱动不兼容时最多使用 Dorian 的 CPU 策略。CUDA 显存不足 5 GiB 且内存低于 12 GiB 时也采用该策略。
- 只有实际运行在 Lydian 或 Ionian 策略下，才提供 Qwen 下载窗口与显式配置命令。安装器不包含模型，也不会自动拉取权重。Dorian 和 Dorix 仅使用已有的本机环境，完成编码后释放。CPU 加载 Qwen 需要至少 10 GiB 可用系统内存，空闲显存不足 4.75 GiB 时回退 CPU 也受此限制。Locrian 和 Locrix 关闭视觉检索及图片 OCR。
- Lydian 优先采用支持的高性能精度，Ionian 采用较小批次。可用显存、驱动和模型会影响最终批次、精度及内存占用。推荐档位不代表速度承诺。
