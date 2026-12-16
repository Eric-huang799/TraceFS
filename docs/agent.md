# 用 Agent 搜索 TraceFS

把[首页的安装提示词](../README.md#让-agent-使用-tracefs)发给能运行本机命令的 Agent，再告诉它你允许搜索的文件夹。安装步骤由 Agent 完成。已有桌面程序可以保持关闭。

## 能问什么

| 可以这样问 | 所需范围 | 使用的工具 |
| --- | --- | --- |
| 找出文件名带 report 的 WebP 文件，排除 backup | 指定文件夹 | `files` |
| 找一张蓝色曲线先降后升的图，只看 WebP | 已建索引的图库 | `images` |
| 用图库里的「报告/封面.png」找相似图 | 已建索引的图库 | `images` |
| 找出各环境最新快照里的 loss.png | 归档库 | `archive` |
| 这张图由哪次实验生成，当时用了哪些脚本和数据 | 图像的 SHA-256 与归档库 | `trace` |

Skill 通过本机 Python 直接导入 TraceFS 核心。文件搜索在指定目录中按需读取文件名及属性，使用 TraceFS 的查询语法。归档查询关联本地 SQLite 记录。视觉搜索复用桌面版的向量索引，原图留在原处。无需安装独立的接口程序或常驻服务。

搜索只按文件内容摘要关联运行。图像相似度用来筛选候选。不同版本可以同名，多次运行也可能生成完全相同的文件。

## 安装与隐私

- 需要 Windows 本机 Python 3.12。文件名检索、归档和追溯使用标准库。搜图另需按[本地推理说明](local-ai.md)准备模型与依赖，在桌面版为所选文件夹建立索引。
- 便携版用户可由 Agent 下载 [v1.1.0 的源码包](https://github.com/Eric-huang799/TraceFS/releases/download/v1.1.0/TraceFS-1.1.0-source.zip)。安装脚本核对 SHA-256 后只缓存 Python 核心和模型配置，无需下载第二份模型。
- 只授权需要的目录。工具返回相对路径、摘要、相似度或运行元数据。Agent 可能将这些结果发送给它使用的模型，请按数据敏感程度选择范围。这些范围约束 TraceFS 工具本身，客户端原有的系统权限由客户端管理。
- 要停用时，告诉 Agent「断开这份 TraceFS Skill 的目录授权，保留桌面图库和归档」。断开不会清除历史对话中已有的结果。

[Skill 入口](../skills/tracefs/SKILL.md) · [安装、验证与撤销](../skills/tracefs/references/setup.md) · [联调测试](../tests/skill_live.py)
