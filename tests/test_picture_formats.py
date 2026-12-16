"""Format constraints must survive candidate limits, grouping and visual reranking."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tracefs import catalog, store
from tracefs.disk import DiskIndex
from tracefs.picture_formats import EXTENSIONS, picture_filter, model_image
from tracefs.semantic import LocalSearch, ModelKey, NativeProvider
from tracefs.workbench import dimensions, Session

try:
    from PIL import Image, features
    HAS_WEBP = features.check("webp")
except ImportError:
    HAS_WEBP = False


def image(fmt="WEBP", size=(93, 47), mode="RGB", color="#2267ba", **options):
    data = BytesIO()
    Image.new(mode, size, color).save(data, format=fmt, **options)
    return data.getvalue()


class Formats(unittest.TestCase):
    def test_description_tokens(self):
        for query in ("后缀是webp的蓝色图", "WebP格式图片", "蓝色 .WEBP", "ext:WebP",
                      "找*.webp", "foo.webp", "扩展名为 .webp", "图片后缀：WEBP",
                      "只看webp，不要jpg和png", "不是jpg，是webp", "webp !ext:jpg"):
            with self.subTest(query=query):
                self.assertEqual(picture_filter(query)[0], ("webp",))
        self.assertEqual(picture_filter("雪山 ext:webp"), (("webp",), "雪山"))
        self.assertEqual(picture_filter("有 JPG 标志的图片，后缀为 WebP")[0], ("webp",))
        self.assertEqual(picture_filter("ext:jpg;jpeg")[0], ("jpg","jpeg"))
        self.assertEqual(picture_filter("webp或PNG")[0], ("png","webp"))
        self.assertEqual(picture_filter("jpg")[0], ("jpg",))
        self.assertEqual(picture_filter("mountainwebp webp2 big_gif_file")[0], EXTENSIONS)
        self.assertEqual(picture_filter("蓝色", "WebP")[0], ("webp",))
        self.assertNotIn("jpg", picture_filter("风景 !ext:jpg")[0])

    def test_never_widen_unsupported_and_conflicting_filters(self):
        for query, ext in (("蓝色 .webp", "jpg"), ("不含webp", "webp"),
                           ("ext:fake",""), ("蓝色 heic",""), ("图片","webp;png")):
            with self.subTest(query=query):
                with self.assertRaises(ValueError):
                    picture_filter(query, ext)


@unittest.skipUnless(HAS_WEBP, "Pillow with WebP support required")
class WebP(unittest.TestCase):
    def test_lossless_lossy_alpha_and_riff_bounds(self):
        for data, kind in [(image(lossless=True), b"VP8L"), (image(), b"VP8 "),
                           (image(mode="RGBA", color=(5,10,15,100)), b"VP8X")]:
            self.assertEqual(data[12:16], kind)
            self.assertEqual(dimensions(data), ("webp", 93, 47))
            self.assertEqual(dimensions(model_image(data)), ("png", 93, 47))
            self.assertIsNone(dimensions(data[:-1])[0])
            with self.assertRaises(ValueError):
                model_image(data[:-1])
        with self.assertRaises(ValueError):
            model_image(image(size=(4097, 1)))
        png = image("PNG")
        self.assertIs(model_image(png), png)

    def test_native_boundary_uses_first_frame_and_preserves_input(self):
        data = image(save_all=True, duration=300, lossless=True,
                     append_images=[Image.new("RGB",(93,47),"red")])
        old = sha256(data).hexdigest()
        native = NativeProvider.__new__(NativeProvider)
        with patch.object(native,"request",return_value={"caption":"图","vector":[1]}) as request:
            native.encode_image(data)
        msg = request.call_args.args[0]
        self.assertTrue(msg.startswith(b"i\x89PNG"))
        with Image.open(BytesIO(msg[1:])) as im:
            self.assertEqual(im.getpixel((0,0)), (34,103,186))
        self.assertEqual(sha256(data).hexdigest(), old)

    def test_disk_filters_dates_duplicates_preview_and_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            src=base/"data"
            src.mkdir()
            p=src/"图.WEBP"
            data=image()
            (src/"photo.jpg").write_bytes(image("JPEG"))
            (src/"misnamed.jpg").write_bytes(data)
            (src/"blue.m").write_text("%% 蓝色图\nimwrite(X,'图.WEBP');",encoding="utf8")
            for k,day in enumerate((datetime(2026,1,1),datetime(2026,7,1,23,59,59),datetime(2026,7,2))):
                file=p if k==0 else src/f"copy{k}.webp"
                file.write_bytes(data)
                os.utime(file,(day.timestamp(),day.timestamp()))
            idx=DiskIndex(base/"profile",[src])
            try:
                until=time.monotonic()+12
                while not idx.status()["ready"]:
                    if time.monotonic()>until:self.fail("index timeout")
                    time.sleep(.04)
                self.assertEqual(idx.pictures("蓝色图")["total"],5)
                with patch.object(idx,"query",wraps=idx.query) as request:
                    result=idx.pictures("蓝色图 MATLAB ext:webp",start="2026-01-01",end="2026-07-01")
                    self.assertEqual(request.call_args.args[0],"file: ext:webp")
                    self.assertEqual(request.call_args.kwargs["limit"],4096)
                self.assertEqual((result["total"],len(result["rows"])),(2,1))
                row=result["rows"][0]
                self.assertEqual({v["name"] for v in [row,*row["copies"]]}, {"图.WEBP","copy1.webp"})
                self.assertIn("脚本提及",row["clue"])
                self.assertTrue(idx.preview(str(p))["image"].startswith("data:image/webp;base64,"))
                self.assertEqual(idx.pictures("",extension="webp")["total"],3)
                with self.assertRaises(ValueError):
                    idx.analyze(None,str(src/"photo.jpg"),"webp")
                self.assertEqual(idx.pictures("不存在的 .png")["rows"],[])
                self.assertFalse(idx.allowed)
            finally:
                idx.close()

    def test_archive_version_before_digest_grouping(self):
        class Fixture:
            key=ModelKey("fake","1","test",2)
            def encode_image(self, data):
                return ("无关",[0,1]) if data.startswith(b"RIFF") else ("目标",[1,0])
            def encode_text(self, text):
                self.text=text
                return [1,0]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"src"
            src.mkdir()
            repo=root/"archive"
            data=image()
            (src/"target.WEBP").write_bytes(data)
            (src/"alias.jpg").write_bytes(data)
            (src/"wrong.jpg").write_bytes(image("JPEG"))
            catalog.snapshot(repo,src,"A")
            app=Session(root/"profile")
            app.open(repo)
            provider=Fixture()
            engine=LocalSearch(repo,provider)
            self.assertEqual(engine.query("ext:webp")["status"],"index_not_ready")
            info=engine.build()
            self.assertEqual((info["ready"],info["versions"]),(2,3))
            self.assertEqual(engine.build()["encoded"],0)
            self.assertEqual(engine.query("目标")["hits"][0]["versions"][0]["path"],"wrong.jpg")
            res=engine.query("目标 .WebP")
            self.assertEqual(provider.text,"目标")
            self.assertEqual(res["total"],1)
            hit=res["hits"][0]
            self.assertEqual([v["path"] for v in hit["versions"]],["target.WEBP"])
            d=sha256(data).hexdigest()
            self.assertEqual(hit["sha256"],d)
            self.assertEqual(store.object_path(repo,d).read_bytes(),data)
            v=hit["versions"][0]
            self.assertTrue(app.ai("thumbnail",snapshot=v["snapshot"],path=v["path"],sha256=d)
                            .startswith("data:image/webp;base64,"))
            with patch.object(provider,"encode_text",side_effect=AssertionError("empty prompt")):
                self.assertEqual(engine.query("",extension="webp")["total"],1)
                self.assertEqual(engine.query("ext:webp",expression="ext:jpg")["total"],0)
                self.assertEqual(engine.query("ext:gif")["status"],"no_match")
