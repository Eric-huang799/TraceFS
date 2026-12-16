"""Isolated quota regression. The fixture deliberately exceeds the 4096-candidate limit."""
import tempfile, time, json, os
from pathlib import Path
from io import BytesIO
from PIL import Image
from collections import Counter
from tracefs.disk import DiskIndex

def inspect(idx, text):
    result=idx.pictures(text)
    rows=result["rows"]
    return {"text":text,"total":result["total"],"considered":result["considered"],
            "first":rows[0]["name"] if rows else None,
            "extensions":dict(Counter(Path(i["path"]).suffix.lower() for r in rows for i in [r,*r["copies"]]))}

def run():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        src=base/"mixed"
        src.mkdir()
        p=src/"old.WEBP"
        Image.new("RGB",(120,80),"#1961db").save(p,format="WEBP",lossless=True)
        os.utime(p,(1700000000,1700000000))
        b=BytesIO()
        Image.new("RGB",(120,80),"#1961db").save(b,format="JPEG")
        for i in range(4097):
            (src/f"recent-{i}.jpg").write_bytes(b.getvalue())
        idx=DiskIndex(base/"profile",[src])
        try:
            until=time.monotonic()+60
            while not idx.status()["ready"]:
                if time.monotonic()>until: raise TimeoutError()
                time.sleep(.05)
            assert idx.status()["count"]==4098
            details={"webp":idx.query("ext:webp")["total"],"jpg":idx.query("ext:jpg")["total"],
                     "webp_preview":bool(idx.preview(str(p)).get("image")),
                     "queries":[inspect(idx,q) for q in ("找一张后缀是webp的蓝色图片","蓝色 .WEBP","ext:webp","只看PNG")]}
            print(json.dumps(details,ensure_ascii=False,indent=2))
            assert details["webp_preview"]
            for result in details["queries"][:3]:
                assert result["extensions"] == {".webp":1} and result["considered"] == 1
            assert details["queries"][-1]["total"] == 0
        finally:
            idx.close()

if __name__=="__main__":run()
