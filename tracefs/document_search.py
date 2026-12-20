"""Local literal search over verified objects in one archived snapshot."""
from collections import Counter
import hashlib
from io import BytesIO, StringIO
from pathlib import Path, PureWindowsPath
import re
import stat
import time
from xml.parsers import expat
import zipfile
import zlib

from . import catalog, pdf_ocr, store
from .ops import OperationCancelled


MAX_FILE = 4 * 1024 * 1024
MAX_PART = 2 * 1024 * 1024
MAX_EXPANDED = 8 * 1024 * 1024
TEXT = frozenset((
    "txt md rst tex log csv tsv json jsonl xml toml ini cfg yaml yml sql html css "
    "py pyw js jsx ts tsx m c cpp cs rs java go sh ps1 r h hpp lua rb jl swift kt"
).split())
OFFICE = {
    "docx": re.compile(r"word/document\.xml"),
    "pptx": re.compile(r"ppt/slides/slide[0-9]+\.xml"),
    "xlsx": re.compile(r"xl/(?:sharedStrings|worksheets/sheet[0-9]+)\.xml"),
}


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


def _reject_entities(*args):
    raise ValueError("不支持包含 DTD 或实体声明的文档")


def _xml_text(xml, part, shared, cancel):
    """Collect paragraph or cell values without building a tree or following links."""
    strings = part == "xl/sharedStrings.xml"
    sheet = part.startswith("xl/worksheets/")
    boundary = "si" if strings else "c" if sheet else "p"
    cell_type = ""
    pieces, depth, elements = [], 0, 0
    active = False
    out = StringIO()

    def start(name, attrs):
        nonlocal cell_type, active, depth, elements
        depth += 1
        elements += 1
        if depth > 64 or elements > 150_000:
            raise ValueError("XML 文档过于复杂")
        tag = name.rpartition("}")[2]
        if sheet and tag == "c":
            cell_type = attrs.get("t", "")
        active = tag == "t" or (sheet and tag == "v")

    def data(value):
        if active:
            pieces.append(value)

    def end(name):
        nonlocal active, depth
        active = False
        depth -= 1
        if name.rpartition("}")[2] != boundary:
            return
        value = "".join(pieces)
        pieces.clear()
        if strings:
            shared.append(value)
            return
        if sheet and cell_type == "s":
            index = int(value)
            if not 0 <= index < len(shared):
                raise ValueError("共享字符串引用无效")
            value = shared[index]
        # Many cells may reference one very long shared string.
        if out.tell() + len(value) + 1 > MAX_PART:
            raise ValueError("单个文档部件的正文过长")
        out.write(value)
        out.write("\n")

    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator="}")
    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = _reject_entities
    parser.ExternalEntityRefHandler = _reject_entities
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = data
    for pos in range(0, len(xml), 65536):
        _check_cancel(cancel)
        parser.Parse(xml[pos:pos+65536], False)
    parser.Parse(b"", True)
    return out.getvalue()


def _parts(body, ext, cancel):
    if ext in TEXT:
        encoding = "utf-16" if body.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = body.decode(encoding)
        if "\x00" in text:
            raise ValueError("二进制文件")
        yield "", text
        return

    # No extraction, relationship traversal, macros, formula evaluation or network.
    with zipfile.ZipFile(BytesIO(body)) as archive:
        entries = archive.infolist()
        if len(entries) > 1024:
            raise ValueError("压缩包条目过多")
        parts = [p for p in entries if OFFICE[ext].fullmatch(p.filename)]
        if (not parts or len({p.filename for p in parts}) != len(parts)
                or sum(p.file_size for p in parts) > MAX_EXPANDED):
            raise ValueError("文档部件缺失、重复或过大")
        shared = []
        extracted = 0
        # Load sharedStrings first, but only return strings actually used in cells.
        for member in sorted(parts, key=lambda p: (len(p.filename), p.filename)):
            _check_cancel(cancel)
            if (member.file_size > MAX_PART or member.flag_bits & 1
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("文档部件过大、已加密或压缩格式不支持")
            with archive.open(member) as stream:
                raw = stream.read(MAX_PART + 1)
            if len(raw) != member.file_size:
                raise ValueError("文档部件大小异常")
            text = _xml_text(raw, member.filename, shared, cancel)
            extracted += len(text)
            if extracted > MAX_EXPANDED:
                raise ValueError("文档正文过长")
            yield member.filename, text


def _snippet(text, needle):
    folded = text.casefold()
    pos = folded.find(needle)
    if pos < 0:
        return None
    if len(folded) != len(text):
        # Unicode folds such as ß -> ss can shift the original match position.
        remaining = pos
        for pos, char in enumerate(text):
            width = len(char.casefold())
            if remaining < width:
                break
            remaining -= width
    start, end = max(0, pos - 60), pos + len(needle) + 80
    snippet = " ".join(text[start:end].split())
    return dict(snippet=("…" if start else "") + snippet + ("…" if end < len(text) else ""),
                line=text.count("\n", 0, pos) + 1)


def _read(repo, row):
    obj = store.object_path(repo, row["sha256"])
    store.reject_links(obj)
    info = obj.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != row["size"]:
        raise ValueError("归档对象大小或类型异常")
    with obj.open("rb") as stream:
        raw = stream.read(row["size"] + 1)
    if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("归档对象校验失败")
    return raw


def search_documents(repo, label, query, *, cancel=None, progress=None, limit=50,
                     pdf=False, ocr=False):
    """Return one first-match excerpt per file. Counts include matches beyond limit."""
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        raise ValueError("请输入 1 到 200 个字符的正文关键词")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("返回条数应在 1 到 200 之间")
    if type(pdf) is not bool or type(ocr) is not bool:
        raise ValueError("PDF 和 OCR 选项必须显式开启或关闭")
    needle = query.casefold()
    repo = Path(repo)
    rows, skipped = [], Counter()
    scanned = hits = reader_files = 0
    _check_cancel(cancel)
    with catalog.catalog(repo) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        sid = catalog.by_label(db, label)["id"]
        count = db.execute("SELECT count(*) FROM versions WHERE snapshot=?", (sid,)).fetchone()[0]
        files = db.execute("""
            SELECT v.path,v.sha256,v.extension,c.size,c.archived
            FROM versions v LEFT JOIN contents c ON c.sha256=v.sha256
            WHERE v.snapshot=? ORDER BY v.path""", (sid,))
        last = 0
        for done, row in enumerate(files):
            now = time.monotonic()
            if progress is not None and (not done or now-last >= 0.2):
                progress("documents", f"已检查 {done} / {count} 个文件", done, count)
                last = now
            _check_cancel(cancel)
            ext = row["extension"]
            use_reader = (pdf and ext == "pdf") or (ocr and ext in pdf_ocr.IMAGES)
            if not use_reader and ext not in TEXT and ext not in OFFICE:
                skipped["unsupported"] += 1
                continue
            if not row["archived"]:
                skipped["index_only" if row["archived"] == 0 else "unavailable"] += 1
                continue
            if not 0 <= row["size"] <= MAX_FILE:
                skipped["oversize"] += 1
                continue
            if use_reader and reader_files >= pdf_ocr.MAX_FILES:
                skipped["reader_limit"] += 1
                continue
            try:
                path = PureWindowsPath(row["path"])
                if path.anchor or ".." in path.parts:
                    raise ValueError("无效的归档相对路径")
                raw = _read(repo, row)
            except (OSError, ValueError):
                skipped["unavailable"] += 1
                continue
            match = None
            try:
                if use_reader:
                    reader_files += 1
                    parts = pdf_ocr.parts(raw, ext, ocr, cancel)
                else:
                    parts = _parts(raw, ext, cancel)
                for part, text in parts:
                    if match is None and (excerpt := _snippet(text, needle)):
                        match = dict(excerpt, part=part)
            except pdf_ocr.ReaderError as exc:
                skipped[str(exc)] += 1
                continue
            except (ValueError, OSError, RuntimeError, expat.ExpatError, zipfile.BadZipFile, zlib.error):
                skipped["unreadable"] += 1
                continue
            scanned += 1
            if match:
                hits += 1
                if len(rows) < limit:
                    rows.append(dict(match, label=label, path=row["path"], sha256=row["sha256"]))
        _check_cancel(cancel)
        if progress is not None:
            progress("documents", f"已检查 {count} 个文件，命中 {hits} 个", count, count)
    return dict(rows=rows, total=hits, scanned=scanned, skipped=sum(skipped.values()),
                skip_reasons=dict(skipped), truncated=hits > len(rows))
