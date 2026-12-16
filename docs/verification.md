# TraceFS 1.0.0 验证记录

2026 年 12 月 16 日，Windows 11 x64，Python 3.12.7，NVIDIA GeForce RTX 5080 Laptop GPU。界面测试只读内置样例，所有写入都在临时测试库中完成。

| 检查 | 结果 |
| --- | --- |
| `python -B -S -X utf8 demo.py` | 通过，包括两版归档、改名反查、独立进程恢复与损坏拦截 |
| `python -B -X utf8 -m unittest discover -v` | 93 项通过 |
| `TraceFS.exe --self-test` | 首次出现 `sample library`，在原目录重跑和另外两次独立测试均通过。未确定首次失败原因 |
| `TraceFS.exe --self-test --ai --visual` | 通过，包含 9 条演示版本、2 个反查结果、3 个恢复文件、WebP 与空结果筛选、图文组合和归档模型复用 |
| `TraceFS.exe --self-test --visual` | 独立样例目录验证通过，文字和组合查询首位为 curve.WEBP，参考图首位为 curve.jpg |

[本次程序自检数据](../performance/self-test-1.0.0.json)含 EXE 的 SHA-256 和通过时的检查结果。[性能实验](../benchmarks/README.md)使用发布前的独立开发构建及合成图，和本次发行自检分开保存。CPU 回退、文字优先和 OpenVINO 的对照属于独立实验。本次没有重跑真实 WSL 联调。
