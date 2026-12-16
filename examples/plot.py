"""A small, deterministic loss chart. Run next to scores.csv with Python 3.12."""
from pathlib import Path
import struct
import zlib


WINDOW = 1
ROOT = Path(__file__).resolve().parent
W, H = 480, 240
data = (ROOT / "scores.csv").read_text(encoding="utf-8").splitlines()
scores = [float(row) for row in data[1:]]
curve = []
for i in range(len(scores)):
    recent = scores[max(0, i + 1 - WINDOW):i + 1]
    curve.append(sum(recent) / len(recent))

canvas = [bytearray([249, 251, 253] * W) for _ in range(H)]


def dot(x, y, radius, rgb):
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx*dx + dy*dy <= radius*radius:
                offset = (x+dx) * 3
                canvas[y+dy][offset:offset+3] = bytes(rgb)


for y in range(24, H, 48):
    for x in range(24, W-23):
        dot(x, y, 0, (205, 216, 226))

points = [(24+round(i*(W-48)/(len(curve)-1)), H-24-round(value*(H-48)))
          for i, value in enumerate(curve)]
color = (16, 116, 122) if WINDOW == 1 else (86, 79, 186)
for (x, y), (u, v) in zip(points, points[1:]):
    steps = max(u-x, abs(v-y))
    for i in range(steps+1):
        dot(round(x+(u-x)*i/steps), round(y+(v-y)*i/steps), 2, color)
for x, y in points:
    dot(x, y, 5, color)
    dot(x, y, 2, (255, 255, 255))


def chunk(tag, payload):
    crc = zlib.crc32(tag + payload)
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


header = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
raw = b"".join(b"\0" + row for row in canvas)
png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
png += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
(ROOT / "loss.png").write_bytes(png)
