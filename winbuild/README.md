# TraceFS 1.2.0beta1 · Windows x64

## 直接使用

双击 TraceFS.exe。Windows 端需要 Microsoft Edge WebView2 运行时及 .NET Framework 4.8。此版本已在本机 Windows 11 x64 验证。程序未签名，不要求管理员权限。若系统缺少 WebView2，可从 [Microsoft 官方下载页](https://developer.microsoft.com/microsoft-edge/webview2/) 安装 Evergreen Runtime。无需本地 HTTP 服务、Node.js 或额外的 Windows Python 运行时。

前述免安装说明适用于普通检索及归档核心。可选「视觉搜图」可在程序内点击「下载并配置」：先检测本机已有的 Miniconda/Anaconda 环境，没有可用环境时再下载便携运行时与模型；也可按 [本地推理说明](../docs/local-ai.md)手动指定解释器和权重。使用 `--self-test --visual` 复验四张临时生成图片的建库、文字、后缀、参考图、组合检索和放大预览。可加 `--ai` 验证原有本地推理。

## 九个 Windows x64 安装包

先按下方步骤编译四个程序并核对实测记录。桌面和 Agent 构建会编译并嵌入同一份硬件探测程序。生成源码包和更新 Skill 校验值后，将源码包复制到单独的安装器输出目录。

```powershell
python -B -m winbuild.package_release --update-skill-pin
New-Item -ItemType Directory -Force work/editions | Out-Null
Copy-Item work/release/TraceFS-1.2.0beta1-source.zip work/editions/
python -B -m winbuild.release_editions --out work/editions --source work/editions/TraceFS-1.2.0beta1-source.zip
```

最后一步校验四个程序的版本及自检摘要，试装八个档位，检查 Auto 与八个固定安装包内嵌的文件和错档提示，生成发布校验清单。对外发布 `work/editions` 中的九个 EXE、源码包与校验清单。旧的便携 ZIP 留作中间产物。详见[版本选择](../docs/editions.md)。

## 构建与实测

新增组件需要 Windows SDK、64 位 .NET Framework 编译器与 `pypdfium2==4.30.0`，见 [PDF/OCR 构建步骤](../docs/pdf-ocr.md)。编译桌面版时构建离线识别进程。WSL 端所需的 Python 文本模块由 `WSL_SOURCES` 统一列出。真实打包验证命令见[验证记录](../docs/verification.md)。

## 结构

- `web/` 提供本地 HTML、CSS、JavaScript 和内嵌的矢量图标。快照与文件内容按纯文本或经过大小限制的图像显示。界面不执行外部项目代码。
- `tracefs/visual.py` 启动本机独立 Python 进程。`visual_worker.py`、`visual_qwen.py` 和 `visual_model.json` 作为数据打包，避免将 PyTorch 与模型嵌入 EXE。Windows 端单线程轮询命令管道，避免加载动态库时另一个线程阻塞读取标准输入。
- `winbuild/Shell.cs` 负责顶层窗口、文件选择、剪贴板、窗口控制、WebView2 渲染和本地通信。窗口只加载随包页面。
- `winbuild/studio.py` 通过匿名管道连接窗口与 Python，先前的 Tk 窗口及其拖放组件均未打进本版 EXE。
- `tracefs/semantic/native.py` 在独立进程中加载随包的推理扩展和本地模型。仅使用图文推理和向量编码，未启用工具调用、联网下载或音频功能。
- `tracefs/workbench.py` 管理库选择、筛选、排序、文件预览及一次性恢复预检。原有 SHA-256、SQLite、WSL 采集器和恢复校验沿用旧项目。
- 旧版兼容入口为 `python -m tracefs.desktop`，旧构建脚本为 `winbuild/build.py`。

## 从源码构建

先检查 `runtime/tracefs-disk.exe`。重建 Rust 子进程的方法见 [全磁盘说明](../disk-rs/README.md)。Git 仓库和源码压缩包均只提供该组件的源码，Windows 便携版已包含子进程。

在 Windows x64 项目根目录运行以下 PowerShell 命令。本次使用 Python 3.12.7、PyInstaller 6.18.0、Pillow 11.3.0、系统 .NET Framework 64 位编译器和 WebView2 SDK 1.0.3537.50。

```powershell
python -m pip install PyInstaller==6.18.0 Pillow==11.3.0 numpy
python -B -m winbuild.prepare_native
python -B -m winbuild.compile_ui
```

输出为 `work\studio\TraceFS.exe`。首次构建会从 NuGet 获取指定版本 WebView2 SDK，并核对 SHA-256。已下载时可指定 `--sdk 路径\文件.nupkg`。添加 `--host-only` 只编译原生宿主和复制前端资源，随后运行 `python -B -m winbuild.studio`。修改前端后重新执行构建命令更新资源。

右键快照使用另一个窗口程序，构建命令为：

```powershell
python -B -m winbuild.snapshot
```

输出 `work\studio\TraceFS-Snapshot.exe`（C# 原生前端）和 `work\studio\TraceFS-Snapshot-Worker.exe`（Python 快照核心，隐藏运行）。前端不打包 Tk，也不加载 WebView2、磁盘引擎、视觉 worker 或模型；进度窗和结果提示不占任务栏，两个进程都只短暂出现。前端需要同目录的 Worker 提供快照核心，并由 `TraceFS.exe` 提供图标。运行 `TraceFS-Snapshot.exe --register` / `--unregister` 写入或删除当前用户的经典菜单；自动化可追加 `--quiet`。

Pillow 11.3.0 亦用于 WebP 首帧解码和 PNG 编码，构建环境应支持 WebP。打包自检包含同名的 WebP 和 JPG，核对自动识别、下拉筛选、缩略图和空结果。加上 `--ai` 时还会验证 WebP 实际模型推理。

### 可选的 Agent 程序

使用独立的 Python 3.12 环境构建。需要同一份 `runtime\tracefs-disk.exe`。

```powershell
python -m venv work\agent-env
& .\work\agent-env\Scripts\python.exe -m pip install PyInstaller==6.18.0 -r requirements-agent.txt
& .\work\agent-env\Scripts\python.exe -B -m winbuild.agent
```

输出为 `work\studio\TraceFS-Agent.exe`。桌面程序、Agent、Windows 文件属性和 MCP 握手使用 `tracefs/version.py` 中的版本。使用方式见 [Agent 接入](../docs/agent.md)。

### 发布打包

在全部 EXE 都已生成、且工作树干净时，从项目根目录运行：

```powershell
python -B -m winbuild.package_release
```

脚本会先断言 `work\studio` 中同时存在 `TraceFS.exe`、`TraceFS-Agent.exe`、`TraceFS-Snapshot.exe` 和 `TraceFS-Snapshot-Worker.exe`，并核对四者的 Windows `ProductVersion`、Agent 的 `--version` 输出和 `VERSION` 一致；随后读取 `performance/self-test-<版本>.json` 的 EXE 哈希，不一致时拒绝干净工作树出包。再生成 `TraceFS-<版本>-win-x64.zip`、`TraceFS-<版本>-source.zip` 和 `SHA256.txt`，并检查便携包中的四个 EXE 与文档齐全。`--allow-dirty` 会在两个 ZIP 中写入 `BUILD-INFO.txt`（提交号、脏树输出、EXE 哈希和自测记录状态），仅用于本地测试构建。源码包按 v1.1.0 以来的惯例不含 `skills/`；加 `--update-skill-pin` 可在生成源码包后自动把 Skill 的 `connection.py` 中 `CORE_SHA`、`ZIP_SHA`、版本前缀和安装文档链接更新到新版本（随后应提交这些变更）。发布文档模板在 `winbuild/package_docs`，便携包的推理/Agent 文档在打包时从 `docs/` 生成并改写链接。

桌面自检覆盖默认关闭的受管 MCP、生成标识、权限管理界面及撤销。使用 `tests.managed_mcp_live` 核验运行中的客户端。`tests.mcp_live` 核验显式目录参数及视觉调用。

## 复查

源码构建可用 `python -B -m winbuild.prepare_native --wheel 文件路径` 离线解出固定版本的扩展，程序核验 wheel 和二进制的 SHA-256。打包程序不会重分发模型。可在「视觉搜图」中点击「下载并配置」：程序先检测本机已有的 Miniconda/Anaconda 环境并优先复用，没有可用环境时再下载便携运行时与模型；也可手动将 `models` 与生成的 EXE 放在一起，或指定 `TRACEFS_MODELS` 为模型目录的绝对路径。用 `--self-test --ai` 增加真实图片推理、查询、版本选择与重复索引检查，可叠加 `--wsl Ubuntu-24.04`。

```powershell
python -B -m unittest discover
$p = Start-Process -FilePath .\TraceFS.exe -ArgumentList '--self-test' -Wait -PassThru -WindowStyle Hidden
$p.ExitCode
Get-Content -LiteralPath "$env:LOCALAPPDATA\TraceFS\ui-check\result.json" -Encoding UTF8
```

请按实际位置修改 EXE 路径。返回 0 表示通过。自检使用临时库，核对图像、代码和表格预览、运行证据、恢复清单失效、恢复、反查及新建快照。结果与界面截图保留在 `%LOCALAPPDATA%\TraceFS\ui-check`。可使用 `--self-test --wsl Ubuntu-24.04` 联调 Linux 端，只采集自检时生成的三个临时文件。

## 设计参考

[Apple 的 Mac 搜索设计](https://developer.apple.com/videos/play/wwdc2026/292/) 用于确定检索框与结果列表的相对位置。[Emil Kowalski 的设计工程建议](https://github.com/emilkowalski/skills/blob/main/skills/emil-design-eng/SKILL.md) 用于按钮反馈、弹层和键盘操作。Windows 窗口保留本机的关闭、最大化及最小化习惯。
