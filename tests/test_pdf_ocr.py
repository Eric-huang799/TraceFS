"""Offline document readers. Only local, generated files and temporary libraries."""
from io import BytesIO
from pathlib import Path
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tracefs import catalog, pdf_ocr, store
from tracefs.document_search import search_documents
from tracefs.ops import OperationCancelled
from .test_archive import Workspace, digest


class ReaderBoundaryTests(Workspace):
    def setUp(self):
        super().setUp()
        self.docs = self.src / "docs"
        self.docs.mkdir()
        (self.docs / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (self.docs / "notes.pdf").write_bytes(b"%PDF-fake")
        (self.docs / "notes.txt").write_bytes(b"matched")
        catalog.snapshot(self.repo, self.docs, "A")

    def test_readers_are_off_by_default_and_independent(self):
        with patch.object(pdf_ocr, "parts", return_value=[("part", "matched")]) as read:
            self.assertEqual(search_documents(self.repo, "A", "matched")["total"], 1)
            read.assert_not_called()
            for flag, ext in (("pdf", "pdf"), ("ocr", "png")):
                result = search_documents(self.repo, "A", "matched", **{flag: True})
                self.assertEqual(result["total"], 2)
                read.assert_called_once()
                self.assertEqual(read.call_args.args[1], ext)
                self.assertIsInstance(read.call_args.args[0], bytes)
                read.reset_mock()
            with self.assertRaises(ValueError):
                search_documents(self.repo, "A", "matched", ocr="false")

    def test_no_reader_for_corrupt_object_or_missing_component(self):
        store.object_path(self.repo, digest(b"%PDF-fake")).write_bytes(b"%PDF-bad!")
        with patch.object(pdf_ocr, "RUNTIME", self.base / "missing"), patch.object(pdf_ocr, "_run") as run:
            result = search_documents(self.repo, "A", "matched", pdf=True, ocr=True)
        self.assertEqual(result["skip_reasons"], {"unavailable": 1, "ocr_unavailable": 1})
        self.assertEqual(result["total"], 1)
        run.assert_not_called()

    def test_reader_budget_and_cancel(self):
        with patch.object(pdf_ocr, "MAX_FILES", 1), patch.object(
                pdf_ocr, "parts", return_value=[("part", "other")]) as read:
            result = search_documents(self.repo, "A", "matched", pdf=True, ocr=True)
            self.assertEqual(result["skip_reasons"], {"reader_limit": 1})
            self.assertEqual(result["total"], 1)
            read.assert_called_once()
        with patch.object(pdf_ocr, "parts", side_effect=OperationCancelled()):
            with self.assertRaises(OperationCancelled):
                search_documents(self.repo, "A", "matched", ocr=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only process flags")
    def test_watchdog_terminates_blocked_workers(self):
        for cancelled, error in ((True, OperationCancelled), (False, pdf_ocr.ReaderError)):
            event = threading.Event()
            finished = threading.Event()
            if cancelled:
                event.set()
            with patch.object(pdf_ocr, "TIMEOUT", 0), patch.object(pdf_ocr.subprocess, "Popen") as popen:
                child = popen.return_value.__enter__.return_value
                child.kill.side_effect = finished.set
                child.communicate.side_effect = lambda _: (b"", finished.wait(3))
                with self.assertRaises(error):
                    pdf_ocr._run(self.base / "worker.exe", "image", b"", event)
                child.kill.assert_called_once()
                self.assertTrue(finished.is_set())


@unittest.skipUnless(sys.platform == "win32" and importlib.util.find_spec("pypdfium2")
                     and importlib.util.find_spec("reportlab"), "Optional Windows PDF/OCR build")
class NativeReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sdk = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/UnionMetadata"
        if not any(sdk.glob("10.*/Windows.winmd")):
            raise unittest.SkipTest("Windows SDK not installed")
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.base = Path(work.name)
        worker = pdf_ocr.build_worker(cls.base / "runtime")
        mock = patch.object(pdf_ocr, "RUNTIME", worker.parent)
        mock.start()
        cls.addClassCleanup(mock.stop)

    def test_pdf_text_and_page_limit(self):
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        data = BytesIO()
        doc = canvas.Canvas(data)
        doc.setFont("STSong-Light", 24)
        doc.drawString(40, 450, "实验数据")
        doc.showPage()
        doc.drawString(40, 450, "TraceFS Archive")
        doc.showPage()
        doc.save()
        parts = list(pdf_ocr.parts(data.getvalue(), "pdf", False, None))
        self.assertIn("实验数据", parts[0][1])
        self.assertEqual(parts[1][0], "PDF 第 2 页")
        self.assertIn("TraceFS Archive", parts[1][1])
        data = BytesIO()
        doc = canvas.Canvas(data)
        for _ in range(65):
            doc.showPage()
        doc.save()
        with self.assertRaisesRegex(pdf_ocr.ReaderError, "reader_limit"):
            list(pdf_ocr.parts(data.getvalue(), "pdf", False, None))

    def test_chinese_english_image_and_scanned_pdf(self):
        from PIL import Image, ImageDraw, ImageFont
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas
        windows = Path(os.environ["WINDIR"])
        if not (windows / "OCR/zh-cn").is_dir() or not (windows / "Fonts/msyh.ttc").is_file():
            self.skipTest("Simplified Chinese OCR language pack and Microsoft YaHei required")
        img = Image.new("RGB", (1400, 400), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype(str(windows / "Fonts/msyh.ttc"), 74)
        draw.text((40, 25), "实验数据 文件搜索", font=font, fill="black")
        draw.text((40, 175), "TraceFS Archive Test 2026", font=font, fill="black")
        src, repo = self.base / "docs", self.base / "library"
        src.mkdir()
        img.save(src / "image.png")
        doc = canvas.Canvas(str(src / "scan.pdf"), pagesize=(720, 240))
        doc.drawImage(ImageReader(img), 10, 20, width=700, height=200)
        doc.showPage()
        doc.save()
        catalog.snapshot(repo, src, "A")
        plain = search_documents(repo, "A", "实验数据", pdf=True)
        self.assertEqual(plain["total"], 0)
        self.assertEqual(plain["skip_reasons"]["no_text"], 1)
        for needle in ("实验数据", "archive test"):
            data = search_documents(repo, "A", needle, pdf=True, ocr=True)
            self.assertEqual([r["part"] for r in data["rows"]], ["图片 OCR", "PDF 第 1 页 · OCR"])
            self.assertNotIn(str(self.base), json.dumps(data))
