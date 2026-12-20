"""Optional Windows text reader. Only a verified object's bytes enter the child."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from . import store
from .ops import OperationCancelled

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(getattr(sys, "_MEIPASS", ROOT)) / "runtime"
WORKER = "TraceFS.Ocr.exe"
PDFIUM_SHA = "b2c15cd4537d8efaf23b85b3353abe7a0b863e9c52b2f017dd87bb86a55f9c72"
NOTICE = "LicenseRef-PdfiumThirdParty.txt"
MAX_FILES = 128
TIMEOUT = 25
IMAGES = frozenset(("png", "jpg", "jpeg", "bmp", "tif", "tiff"))
_CJK_GAPS = re.compile(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])")


class ReaderError(Exception):
    """A fixed reason code for a skipped item, without paths or document data."""


def build_worker(target, *, with_pdf=True):
    """Build into a staging directory. No download or installation is performed."""
    from importlib.metadata import distribution
    import shutil

    target = Path(target).absolute()
    target.mkdir(parents=True, exist_ok=True)
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    sdk = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/UnionMetadata"
    versions = [p for p in sdk.glob("*/Windows.winmd")
                if re.fullmatch(r"\d+(?:\.\d+)+", p.parent.name)]
    if not versions:
        raise RuntimeError("构建 OCR 工具需要 Windows 10 或 11 SDK 的 Windows.winmd。")
    winmd = max(versions, key=lambda p: tuple(map(int, p.parent.name.split("."))))
    if with_pdf:
        wheel = distribution("pypdfium2")
        dll = Path(wheel.locate_file("pypdfium2_raw/pdfium.dll"))
        if wheel.version != "4.30.0" or not dll.is_file() or store.sha256(dll) != PDFIUM_SHA:
            raise RuntimeError("请确认已安装指定的 pypdfium2 4.30.0 Windows x64 版本。")
        metadata = Path(wheel.locate_file("pypdfium2-4.30.0.dist-info"))
        notice = "\n\n".join((metadata / name).read_text("utf8")
                             for name in ("dep5-wheel", "BSD-3-Clause.txt", NOTICE))
        (target / NOTICE).write_text(notice, encoding="utf8")
        shutil.copyfile(dll, target / "pdfium.dll")
    subprocess.run([str(csc), "/nologo", "/optimize+", "/codepage:65001", "/platform:x64",
                    "/target:exe", "/out:" + str(target / WORKER), "/r:" + str(winmd),
                    "/r:System.Runtime.dll", "/r:System.Runtime.WindowsRuntime.dll",
                    "/r:System.Runtime.InteropServices.WindowsRuntime.dll",
                    "/r:System.Web.Extensions.dll", str(ROOT / "winbuild/Ocr.cs")],
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return target / WORKER


def _run(worker, mode, data, cancel):
    # A watchdog can stop even a blocked stdin write while the .NET runtime starts.
    finished = threading.Event()
    expired = threading.Event()
    deadline = time.monotonic() + TIMEOUT
    with subprocess.Popen([str(worker), mode], cwd=worker.parent, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as child:
        def watch():
            while not finished.wait(0.05):
                if cancel is not None and cancel.is_set():
                    child.kill()
                    return
                if time.monotonic() >= deadline:
                    expired.set()
                    child.kill()
                    return

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            output, _ = child.communicate(data)
        finally:
            finished.set()
            thread.join()
            if child.poll() is None:
                child.kill()
        if cancel is not None and cancel.is_set():
            raise OperationCancelled()
        if expired.is_set():
            raise ReaderError("reader_timeout")
        if child.returncode:
            reasons = {2: "ocr_unavailable", 3: "reader_limit", 4: "pdf_unavailable"}
            raise ReaderError(reasons.get(child.returncode, "unreadable"))
        return output


def parts(data, ext, ocr, cancel):
    """Yield PDF pages or the first image frame, without persistent text caches."""
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()
    if not 0 < len(data) <= 4 * 1024 * 1024:
        raise ReaderError("reader_limit")
    if ext == "pdf":
        if not data.startswith(b"%PDF-"):
            raise ReaderError("unreadable")
        mode = "pdf-ocr" if ocr else "pdf"
    elif ocr and ext in IMAGES:
        if not data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"BM", b"II*\0", b"MM\0*")):
            raise ReaderError("unreadable")
        mode = "image"
    else:
        raise ReaderError("unsupported")
    worker = RUNTIME / WORKER
    unavailable = "pdf_unavailable" if ext == "pdf" else "ocr_unavailable"
    try:
        store.reject_links(worker)
        if sys.platform != "win32" or not worker.is_file():
            raise ReaderError(unavailable)
        if ext == "pdf":
            dll = worker.with_name("pdfium.dll")
            store.reject_links(dll)
            if not dll.is_file() or store.sha256(dll, cancel) != PDFIUM_SHA:
                raise ReaderError(unavailable)
        output = _run(worker, mode, data, cancel)
    except (OSError, ValueError):
        raise ReaderError(unavailable) from None
    if len(output) > 4 * 1024 * 1024:
        raise ReaderError("reader_limit")
    pages = json.loads(output.decode("utf8"))
    found = False
    for item in pages:
        text = item["text"].replace("\x00", "")
        if not text.strip():
            continue
        found = True
        if item["ocr"]:
            # Windows emits a separator between individual Han characters.
            text = _CJK_GAPS.sub("", text)
        part = "图片 OCR"
        if ext == "pdf":
            part = f"PDF 第 {item['page']} 页" + (" · OCR" if item["ocr"] else "")
        yield part, text
    if not found:
        raise ReaderError("no_text")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Build TraceFS offline PDF/OCR helper")
    parser.add_argument("--ocr-only", action="store_true")
    args = parser.parse_args()
    print(build_worker(RUNTIME, with_pdf=not args.ocr_only))
