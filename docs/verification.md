# TraceFS 1.1.1 验证记录

Windows 11 x64，Python 3.12，NVIDIA GeForce RTX 5080 Laptop GPU。应用程序的 SHA-256 与自检输出见[原始记录](../performance/self-test-1.1.1.json)。

| 检查 | 结果 |
| --- | --- |
| `python -B -m unittest discover -v` | 150 项通过，包括空库启动、只读查询、路径限制、视觉环境检测与安装、模型分阶段加载、归档恢复（含后台预检/取消）、快照删除/重命名/清理、整盘扫描容错、维护锁、后台任务取消、WAL 并发读和 WSL 流取消 |
| `TraceFS.exe --self-test` | 通过，覆盖版本号、预览返回、全盘搜索、后缀过滤、反查与恢复 |
| `TraceFS.exe --self-test --ai --visual` | 通过，实测文字、参考图、组合查询、WebP 筛选、归档模型和释放模型 |
| 第二页返回 | Edge 使用模拟的多页结果，验证视觉搜图和线索搜索返回后仍在第二页，保留滚动位置与筛选，不重复请求 |
| `python -B -m tests.mcp_live --exe .\work\studio\TraceFS-Agent.exe --visual` | 官方 Python MCP 客户端通过 stdio 调用四个工具，10 项检查通过，包含从图像摘要追溯到运行的查询 |

本次视觉自检中，加载文字部分耗时 4.767 秒，补载视觉部分耗时 0.641 秒。关闭搜图窗口后，推理进程的显存占用从 3477.3 MiB 降至 2697.4 MiB，随后手动释放成功。这些是单次分阶段测量，未涵盖完整冷启动和界面绘制。设备差异和测试范围见[历史性能实验](performance.md)。

自检在独立目录生成临时数据。视觉测试使用本机已安装的 Python、依赖和权重。此次未复测真实 WSL 发行版、Intel 核显推理或不同厂商的 Agent 客户端。核显实验未启用为桌面加速后端。
