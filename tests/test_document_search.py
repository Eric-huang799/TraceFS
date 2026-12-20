"""Search never reads the live source, unverified bytes, or unrelated ZIP members."""
from io import BytesIO
import threading
import zipfile

from tracefs import catalog, document_search, store
from tracefs.document_search import search_documents
from tracefs.ops import OperationCancelled
from .test_archive import Workspace, digest


def office(parts):
    out = BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in parts.items():
            archive.writestr(path, content)
    return out.getvalue()


class DocumentSearchTests(Workspace):
    def setUp(self):
        super().setUp()
        self.docs = self.src / "测试"
        self.docs.mkdir()

    def snapshot(self, label="A", **options):
        catalog.snapshot(self.repo, self.docs, label, **options)

    def test_literal_unicode_search_in_one_snapshot_and_truncation(self):
        code = self.docs / "a.py"
        content = "print('demo')\n# " + "ß" * 160 + " 日志 Straße [x].*\n# STRASSE [X].*"
        code.write_bytes(content.encode("utf8"))
        (self.docs / "b.CSV").write_bytes("q,STRASSE [X].*".encode("utf-16"))
        (self.docs / "c.md").write_bytes(b"STRASSE x")
        self.snapshot()
        code.write_bytes(b"something else")
        self.snapshot("B")
        self.docs.rename(self.src / "gone")
        result = search_documents(self.repo, "A", "strasse [X].*", limit=1)
        self.assertEqual((result["scanned"], result["total"], result["skipped"]), (3, 2, 0))
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["rows"]), 1)
        row = result["rows"][0]
        self.assertEqual((row["path"], row["label"], row["line"]), ("a.py", "A", 2))
        self.assertEqual(row["sha256"], digest(content.encode("utf8")))
        self.assertIn("日志 Straße [x].*", row["snippet"])
        self.assertNotIn("print(", row["snippet"])
        self.assertEqual([r["path"] for r in search_documents(self.repo, "B", "straße")["rows"]],
                         ["b.CSV", "c.md"])

    def test_missing_hash_only_corrupt_binary_and_unsupported_are_skipped(self):
        for name, data in (("missing.txt", b"lost"), ("corrupt.csv", b"fine"),
                           ("binary.txt", b"bad\0word"), ("image.png", b"word"),
                           ("ok.txt", b"word"), ("hash.txt", b"missing bytes")):
            (self.docs / name).write_bytes(data)
        self.snapshot(limit=10)
        store.object_path(self.repo, digest(b"lost")).unlink()
        store.object_path(self.repo, digest(b"fine")).write_bytes(b"word")
        result = search_documents(self.repo, "A", "word")
        self.assertEqual([r["path"] for r in result["rows"]], ["ok.txt"])
        self.assertEqual((result["scanned"], result["skipped"]), (1, 5))
        self.assertEqual(result["skip_reasons"],
                         dict(unavailable=2, index_only=1, unreadable=1, unsupported=1))
        # Index-only snapshots can still resolve bytes archived in an earlier version.
        self.snapshot("metadata", limit=-1)
        self.assertEqual(search_documents(self.repo, "metadata", "word")["scanned"], 1)

    def test_office_visible_text_and_shared_strings_without_formulas(self):
        (self.docs / "one.docx").write_bytes(office({
            "word/document.xml": '<w:document xmlns:w="urn:w"><w:p><w:r><w:t>HEL</w:t></w:r>'
                                 '<w:r><w:t>LO</w:t></w:r></w:p></w:document>',
            "word/settings.xml": "<settings>ignored</settings>"}))
        (self.docs / "two.pptx").write_bytes(office({
            "ppt/slides/slide2.xml": '<p xmlns:a="urn:a"><a:t>hello</a:t></p>',
            "ppt/notesSlides/notesSlide1.xml": "<p><t>ignored</t></p>"}))
        (self.docs / "three.xlsx").write_bytes(office({
            "xl/worksheets/sheet1.xml": '<ws><c t="s"><v>1</v></c><c t="inlineStr"><is><t>'
                                        '中文</t></is></c><c><f>ignored</f><v>1234</v></c></ws>',
            "xl/sharedStrings.xml": "<sst><si><t>ignored</t></si><si><t>Hello</t></si></sst>"}))
        self.snapshot()
        result = search_documents(self.repo, "A", "hello")
        self.assertEqual(result["total"], 3)
        self.assertEqual({r["part"] for r in result["rows"]},
                         {"word/document.xml", "ppt/slides/slide2.xml", "xl/worksheets/sheet1.xml"})
        self.assertEqual(search_documents(self.repo, "A", "ignored")["total"], 0)
        self.assertEqual(search_documents(self.repo, "A", "中文")["total"], 1)
        self.assertEqual(search_documents(self.repo, "A", "1234")["total"], 1)

    def test_office_rejects_entities_expansion_and_malformed_input(self):
        bad = {
            "entity.docx": '<!DOCTYPE p [<!ENTITY text "unsafe">]><p><t>&text;</t></p>',
            "external.docx": '<!DOCTYPE p SYSTEM "file:///never"><p><t>unsafe</t></p>',
            "bad.docx": "<p><t>unsafe</t>",
            "large.docx": "<p><t>unsafe" + "x" * document_search.MAX_PART + "</t></p>",
        }
        for name, xml in bad.items():
            (self.docs / name).write_bytes(office({"word/document.xml": xml}))
        (self.docs / "invalid.docx").write_bytes(b"unsafe")
        (self.docs / "traversal.docx").write_bytes(office({"../word/document.xml": "unsafe"}))
        (self.docs / "word.txt").write_bytes(b"unsafe")
        self.snapshot()
        result = search_documents(self.repo, "A", "unsafe")
        self.assertEqual(result["skip_reasons"], {"unreadable": 6})
        self.assertEqual([r["path"] for r in result["rows"]], ["word.txt"])
        self.assertFalse((self.docs / "word").exists())

    def test_oversize_archive_member_and_file_caps_are_enforced(self):
        (self.docs / "huge.csv").write_bytes(b"x" * (document_search.MAX_FILE + 1))
        sheet = "<ws>" + '<c t="s"><v>0</v></c>' * 100 + "</ws>"
        strings = "<sst><si><t>" + "x" * 24000 + "</t></si></sst>"
        (self.docs / "huge.xlsx").write_bytes(office({
            "xl/sharedStrings.xml": strings, "xl/worksheets/sheet1.xml": sheet}))
        self.snapshot()
        result = search_documents(self.repo, "A", "x")
        self.assertEqual(result["skip_reasons"], {"oversize": 1, "unreadable": 1})
        self.assertEqual(result["total"], 0)

    def test_progress_cancellation_and_argument_validation(self):
        (self.docs / "a.txt").write_text("ok")
        self.snapshot()
        event = threading.Event()
        with self.assertRaises(OperationCancelled):
            search_documents(self.repo, "A", "ok", cancel=event, progress=lambda *args: event.set())
        done = []
        search_documents(self.repo, "A", "ok", progress=lambda *args: done.append(args))
        self.assertEqual(done[-1][2:], (1, 1))
        for query in ("", " ", "!" * 201, None):
            with self.assertRaises(ValueError):
                search_documents(self.repo, "A", query)
        for limit in (0, 201, False):
            with self.assertRaises(ValueError):
                search_documents(self.repo, "A", "ok", limit=limit)
        with self.assertRaises(ValueError):
            search_documents(self.repo, "other", "ok")
