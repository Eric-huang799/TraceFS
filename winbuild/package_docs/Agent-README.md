# TraceFS {version} · Agent 内核

本目录提供 `TraceFS-Agent.exe` 和档位配置，支持命令行及 MCP 标准输入输出。请在 PowerShell 中进入此目录，将示例文件夹替换成自己允许读取的目录。

```powershell
.\TraceFS-Agent.exe cli edition
.\TraceFS-Agent.exe cli --help
.\TraceFS-Agent.exe cli --folder 'D:\Project' files README
```

MCP 客户端使用程序的绝对路径，参数示例为 `["--folder", "D:\\Project"]`。默认只读，创建快照需要另行授权。手工指定的路径授权由客户端配置控制。安装目录的 `TraceFS.edition.json` 请与程序一起保留。

`cli edition` 返回的 `tier` 表示实际生效的资源档位。Lydix、Ionix、Dorix 和 Locrix 对应 Lydian、Ionian、Dorian 和 Locrian。本地快照分别最多同时处理 4、3、2 和 1 个小文件，超出硬件承载能力时会降低档位。所有档位都保留 SHA-256 校验。

[版本选择](版本选择.md) · [命令行与 MCP](Agent接入.md) · [本地推理](本地推理说明.md) · [一致性与清理](一致性、断电与垃圾回收.md)
