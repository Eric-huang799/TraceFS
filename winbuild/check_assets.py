"""Create disposable fixtures only for an explicitly requested --self-test."""
from pathlib import Path


def generate(root: Path) -> Path:
    from PIL import Image, ImageDraw
    samples = root / "samples"
    samples.mkdir()
    for label, color, points in (
        ("V1", "#087F87", [22,65,55,110,104,134,120,166,184]),
        ("V2", "#735AC6", [27,48,62,77,100,110,119,149,164]),
        ("formats", "#1764d1", [44,98,82,146,205]),
    ):
        folder = samples / label
        folder.mkdir()
        chart = Image.new("RGB", (440,260), "white")
        pen = ImageDraw.Draw(chart)
        pen.line([(28,18),(28,230),(416,230)], fill="#768197", width=3)
        pen.line([(30 + 376*i//(len(points)-1),y) for i,y in enumerate(points)],
                 fill=color, width=7)
        if label == "formats":
            chart.save(folder/"curve.WEBP", format="WEBP", lossless=True)
            chart.save(folder/"curve.jpg", format="JPEG")
        else:
            chart.save(folder/"loss.png")
            (folder/"scores.csv").write_text("step,loss\n1,10\n2,7\n", encoding="utf8")
            (folder/"plot.py").write_text(f"color = '{color}'\n", encoding="utf8")
    return samples
