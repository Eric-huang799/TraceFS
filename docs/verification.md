# TraceFS 本机验证

## 1.3.0 正式版

| 检查 | 1.3.0 本机结果 |
| --- | --- |
| 自动化测试 | Windows 上 403 项 Python 测试通过，跳过 1 项仅适用于其他平台的测试。39 项 Rust 测试通过 |
| 桌面程序 | 四档基础自检通过。Lydian 另测离线视觉、语义检索、PDF 和图片 OCR、WSL 恢复 |
| 快照与内核 | 四个桌面快照工作进程配置、四个 Agent CLI 配置各恢复 25 个文件，逐个核对 SHA-256 |
| MCP | 受管模式、默认只读模式和显式授权的视觉与快照模式均通过 |
| 后台保护 | 连续启停 20 次通过。另测临时占用后的恢复、持续拒绝访问和无效状态文件 |
| 旧版兼容 | 两版交替写入同一测试库，另一版各恢复 131 个文件，三轮均与源文件一致 |

程序未做代码签名。安装前可用 PowerShell 的 `Get-FileHash` 与发布附件 [SHA256.txt](https://github.com/Eric-huang799/TraceFS/releases/download/v1.3.0/SHA256.txt) 核对。

[逐项自检与程序摘要](../performance/self-test-1.3.0.json) · [Windows CI](https://github.com/Eric-huang799/TraceFS/actions/workflows/ci.yml) · [下载与校验](https://github.com/Eric-huang799/TraceFS/releases/tag/v1.3.0)

四档在同一台 Windows 11 x64 电脑上运行。安装推荐的显存与内存边界另用模拟值覆盖。可查阅[性能样本和复测方法](../performance/editions-1.3.0/REPORT.md)与[历史版本 1.2.0beta1 自检](../performance/self-test-1.2.0beta1.json)。

在已有相应模型、语言包和发行版的机器上可运行以下自检。测试使用临时样例。`--readers` 需要简体中文 OCR 语言和微软雅黑字体。未配置相关功能时可省略对应参数。

```powershell
.\TraceFS.exe --self-test --readers --visual --ai --wsl Ubuntu-24.04
python -B -m tests.managed_mcp_live --exe .\TraceFS-Agent.exe
python -B -m tests.mcp_live --visual --snapshot --exe .\TraceFS-Agent.exe
```

[历史版本 1.2.0alpha1 自检](../performance/self-test-1.2.0alpha1.json)

## TraceFS 1.1.5beta 历史验证记录

Windows 11 x64，Python 3.12，NVIDIA GeForce RTX 5080 Laptop GPU。应用程序的 SHA-256 与自检输出见[原始记录](../performance/self-test-1.1.5beta.json)。

| 检查 | 结果 |
| --- | --- |
| `python -B -m unittest discover -v` | 206 项核心测试通过（另有 10 项 Skill 测试，合计 216 项），包括空库启动、只读查询、路径限制、视觉环境验证与安装、验证缓存过期宽限/包文件指纹/失败候选回退、启动前验证门禁、模型分阶段加载、归档恢复（含后台预检/取消与文件刷盘）、快照删除/重命名/清理、取消后的部分结果与对象回收、重命名默认库锁、整盘扫描容错与仅按查询进度判断卡死、强杀快照后的回滚与垃圾回收、维护锁、后台任务取消、WAL 并发读、WSL 流取消、对象刷盘顺序、MCP 提示词/多授权位置选择、异常脱敏、MCP 超时策略、CLI 信号取消、右键快照共享服务、Worker JSON 协议、视觉算力档位、Agent 显式快照写权限、成功运行构成的数据血缘（上下游/深度/失败运行/比较/Mermaid）和 Python 独立打包 |
| `TraceFS.exe --self-test` | 通过，覆盖版本号、预览返回、全盘搜索、后缀过滤、反查与恢复、MCP 开关默认关闭与提示词生成/关闭 |
| `TraceFS.exe --self-test --ai --visual` | 通过，实测视觉环境后台验证、文字、参考图、组合查询、WebP 筛选、归档模型和释放模型 |
| 第二页返回 | Edge 使用模拟的多页结果，验证视觉搜图和线索搜索返回后仍在第二页，保留滚动位置与筛选，不重复请求 |
| `python -B -m tests.mcp_live --exe .\work\studio\TraceFS-Agent.exe --visual` | 官方 Python MCP 客户端通过 stdio 调用四个查询工具，10 项检查通过，包含从图像摘要追溯到运行的查询；追加 `--snapshot` 后 5 个工具、10 项检查通过 |
| 右键快照手动冒烟 | C# 前端启动隐藏 Worker；原生进度、成功/错误、取消、注册/卸载和任务栏隐藏检查通过；冻结包 Worker 的 stdout JSON 行可达 |

本次视觉自检中，加载文字部分耗时 4.790 秒，补载视觉部分耗时 0.647 秒。关闭搜图窗口后，推理进程的显存占用从 3477.3 MiB 降至 2697.4 MiB，随后手动释放成功。这些是单次分阶段测量，未涵盖完整冷启动和界面绘制。设备差异和测试范围见[历史性能实验](performance.md)。快照的提交顺序、断电后可能留下的垃圾以及清理方式见[一致性、断电与垃圾回收](reliability.md)。

自检在独立目录生成临时数据。视觉测试使用本机已安装的 Python、依赖和权重。此次未复测真实 WSL 发行版、Intel 核显推理或不同厂商的 Agent 客户端。核显实验未启用为桌面加速后端。

手动关闭检查：在 `CUDA_VISIBLE_DEVICES=-1` 下用本机 Anaconda Python 加载完整 CPU 模型（stage=standard）并发送 `dismiss`，视觉进程约 **1.83 秒**后退出；不再忙循环到 60 秒语言空闲。

不在默认 `unittest discover` 计数内的手动检查：

```powershell
python -B -m tests.skill_live --core .
python -B -m tests.live_wsl
python -B -m tests.mcp_live --exe .\work\studio\TraceFS-Agent.exe --visual
```

`skill_live` 需要本机 Skill 安装/源码，`live_wsl` 需要可用的 WSL 发行版（可用 `TRACEFS_DISTRO` 指定），`mcp_live` 需要 Agent EXE 和可选视觉环境；它们未计入上面的 216 项。本次本地复审中 `tests.skill_live --core .` 通过，`tests.mcp_live --visual` 10 项通过；`python -B -m unittest -v tests.live_wsl` 在 Windows 11 + Ubuntu-24.04 上通过（1 项，约 10 秒）。Rust 引擎另有 1 项进度单元测试（`cargo test --bin tracefs-disk`）通过。
