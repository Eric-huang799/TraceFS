# 右键建立快照

`TraceFS-Snapshot.exe` 是与桌面版同语言的 C# 轻量前端，负责右键菜单、原生进度对话框和结果提示；快照核心由同目录的 `TraceFS-Snapshot-Worker.exe` 完成。在资源管理器里右键文件夹，选择「用 TraceFS 建立快照」后直接建立一份本地快照，不打开主窗口，也不加载视觉模型或全磁盘引擎。

## 注册与卸载

把便携包解压后，在 `TraceFS.exe` 同目录运行：

```powershell
.\TraceFS-Snapshot.exe --register
```

它会写入当前用户的经典右键菜单：

```
HKCU\Software\Classes\Directory\shell\TraceFS.Snapshot
```

不需要管理员权限。如果从自动化脚本调用，可加 `--quiet` 跳过结果提示。重复注册不会产生重复项；卸载用：

```powershell
.\TraceFS-Snapshot.exe --unregister
```

卸载只会删除右键菜单项，**不会删除归档库、快照或其它 TraceFS 数据**。移动解压目录后需要重新运行 `--register`。Windows 11 中该项位于「显示更多选项」内。

不想写注册表时，可以把 `TraceFS-Snapshot.exe` 的快捷方式放到 `shell:sendto`（发送到）目录；右键文件夹后选择「发送到」中的快捷方式。它和右键菜单调用同一个入口。

## 默认行为

- **源目录**：资源管理器传入的文件夹。文件、快捷方式和链接不能直接建立快照。
- **归档库**：依次使用环境变量 `TRACEFS_REPO`、主程序上次打开的库（`%LOCALAPPDATA%\TraceFS\desktop-library.txt`）、默认库 `%LOCALAPPDATA%\TraceFS\.tracefs`。
- **快照名**：`<文件夹名>-YYYYMMDD-HHMMSS`；非法字符替换为 `-`，过长时截断。重名时自动尝试 `-2`、`-3`……最多 10 次。
- **模式**：尽力模式，跳过链接、无法读取和采集时变化的项目；跳过项数量和前几项原因显示在结果提示中，并写入日志。
- **单文件上限**：64 MiB，超过上限的文件只记录摘要。
- **环境**：仅本机 `local`；右键入口不支持 WSL。
- **归档库关系**：右键入口拒绝源目录与归档库相互包含。

前端启动隐藏的 Worker，双方通过标准输入输出交换进度和结果。成功后使用 Windows 原生 Shell 进度对话框（与资源管理器复制文件时的进度页同一风格），完成后弹出系统原生的结果提示；失败或取消时弹出原因。取消按钮会通知 Worker 置位取消事件，由现有核心清理本次新写入的对象。前端和 Worker 都是短命进程：提示确认后即退出，不常驻、不打开主窗口、不显示终端，也不在任务栏显示按钮。结果提示需要用户点击确认，不自动关闭，也不提供「在 TraceFS 中打开」按钮；这是为了避免自动关闭时来不及看清结果。

## 并发

右键快照和主程序、CLI 的快照/删除/清理/恢复共用归档库的维护锁。归档库正在被其它整理操作占用时，右键入口不会等待或损坏库，而是提示「归档库正在进行其它整理操作，请稍后重试」。Agent 的只读查询通过 SQLite WAL 继续工作，不获取维护锁。

日志在 `%LOCALAPPDATA%\TraceFS\context-snapshot.log`，只保留最近 100 行，不写进归档库。

## Agent 与 Skill 建立快照

Agent/Skill 使用同一套快照核心，但需要显式写入授权：

- 桌面受管模式使用 `--managed` 标识，权限可设有效期，可在「Agent 权限管理」撤销。
- 手工指定 `--folder <源目录> --repo <归档库> --allow-snapshot` 时须在客户端单独停用。
- Skill：`setup --folder ... --repo ... --snapshot`；
- 桌面「Agent 接入（MCP）」对话框也有「允许 Agent 建立快照」复选框。

授权后对应工具为 `tracefs_snapshot_create`（Skill 为 `snapshot` 子命令）。它只能对已授权文件夹建立快照写入已授权归档库，不提供删除、GC、恢复或执行代码。仍然遵守 64 MiB、维护锁、取消清理和尽力模式规则。
