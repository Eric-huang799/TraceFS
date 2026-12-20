# 快照中的 PDF 正文和图片文字

在归档库选择一份快照，打开「搜索快照正文」。PDF 和 OCR 默认关闭，按本次任务需要勾选。两项都关闭时只搜索已有的文本、代码、CSV 及支持的 Office 文档。

| 选项 | 搜索内容 |
| --- | --- |
| PDF | PDF 的文字层，显示实际页码 |
| OCR | PNG、JPEG、BMP 和 TIFF 的首帧 |
| PDF 和 OCR | 以上两项，另对没有文字层或文字层全为空白的 PDF 页面做 OCR |

## PowerShell 命令行示例

```powershell
python -B -m tracefs --repo .\.tracefs --json grep V1 "实验数据" --pdf
python -B -m tracefs --repo .\.tracefs --json grep V1 "Archive Test" --ocr
python -B -m tracefs --repo .\.tracefs --json grep V1 "测试结果" --pdf --ocr
```

每个匹配文件返回首个片段。`part` 区分图片 OCR、PDF 正文页和 PDF 扫描识别页。`line` 表示提取结果中的行号。Windows OCR 常在相邻汉字间加入空格，程序会合并这种间隔。识别结果可能有误，重要数据请对照原件。含页眉文字和扫描图的混合页只搜文字层，暂不做版面理解或表格还原。

## 数据与限制

- 只读本次快照已归档的对象，先检查大小及 SHA-256，再经匿名管道向独立工作进程传入字节。工作进程没有收到原件路径、归档路径或查询词。整个流程在本机运行，无上传、无模型下载，也不保存临时原件或全文索引。
- 每个文件上限 4 MiB。每次最多处理 128 个 PDF 和图片，按相对路径排序。每个工作进程限制 512 MiB 内存、25 秒及 50 万个提取字符，可随任务取消。达到限制时跳过相应文件，继续搜索其他文件。
- PDF 最多 64 页，启用 OCR 时最多识别其中 8 张无文字页。需要密码的文件无法读取。图像长边最大 8192 像素，像素总数上限 1600 万。图片识别前按需缩小，扫描页按最长边不超过 2400 像素渲染。
- `skip_reasons` 报告未检索文件。`pdf_unavailable` 表示工作进程或指定的 PDFium 库不可用，`ocr_unavailable` 表示工作进程或本机 OCR 语言包不可用，`no_text` 表示未提取到文字，`reader_limit` 和 `reader_timeout` 表示达到处理上限或超时，`unreadable` 包含无效格式和解析失败。跳过文件时，零命中不能排除这些文件中含有关键词。

## 本机组件与开发验证

Windows x64 便携包中的组件由构建脚本准备。OCR 使用系统 Windows.Media.Ocr，优先采用已安装的简体中文识别语言，其次为其他中文、英文或其余可用语言。语言包由 Windows 管理，程序不自动安装。当前机器验证过简体中文和英文，其他语言及设备需要另测。

从源码构建需要 .NET Framework 4.8 的 64 位 C# 编译器、Windows 10 或 11 SDK 的 Windows.winmd，以及已准备好的 Windows x64 版 pypdfium2 4.30.0（仅取 PDFium 126.0.6462.0 原生库及许可文件）。工作进程不依赖 Python PDF 解析包。在源码开发目录中先构建工作进程，再运行测试。

```powershell
python -B -m tracefs.pdf_ocr
python -B -X utf8 -m unittest -v tests.test_pdf_ocr tests.test_document_search
```

只构建图片识别可在第一条命令后加 `--ocr-only`。真实样本回归使用 ReportLab 和 Pillow 在临时目录生成中英文 PDF、PNG 和扫描页。缺少可选构建工具或语言资源时，相关实机测试跳过。更新 PDFium 时应同时更新版本、原生库校验值与第三方许可记录，重新验证后再发布。
