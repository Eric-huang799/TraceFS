# TraceFS {version} · Windows x64

双击 `TraceFS.exe` 可直接搜索文件、创建快照、追溯和恢复。桌面版需要 WebView2 和 .NET Framework 4.8。程序未签名。

在「视觉搜图」选择文件夹并建立索引，即可用文字、参考图或两者组合检索。首次使用按提示点击「下载并配置」，程序会先检测本机已有的 Miniconda/Anaconda 环境，没有可用环境时再下载便携运行时和 Qwen3-VL-Embedding-2B 权重。点开图片后按 Esc 或点「返回结果」回到原页。索引和快照保存在本机，未加密。

`TraceFS-Agent.exe` 供支持 MCP 的客户端启动。按需授权指定目录即可使用相应的只读搜索工具。桌面版「选项 → Agent 接入（MCP）…」默认关闭；开启后生成可粘贴给 Agent 的提示词和配置片段，不会自动写入客户端配置。

[搜索说明](使用说明.md) · [右键快照](右键快照.md) · [配置本机模型](本地推理说明.md) · [接入 Agent](Agent接入.md) · [断电与清理](一致性、断电与垃圾回收.md) · [完整使用说明](https://github.com/Eric-huang799/TraceFS/blob/v{version}/README.md)
