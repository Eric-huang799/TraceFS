"""Image formats shared by disk search, archived versions and local inference."""
from io import BytesIO
import re

EXTENSIONS = ("png", "jpg", "jpeg", "gif", "webp")
_OTHER_IMAGES = ("avif", "heic", "heif", "bmp", "tif", "tiff", "svg", "ico", "jxl", "apng", "psd")
_KNOWN = "|".join(EXTENSIONS + _OTHER_IMAGES)
_FORMAT = re.compile(
    r"(?P<exclude>!|不要|别要|排除|除了?|不含|不是|非|不包括|(?<![a-z0-9_])(?:not|except|exclude)\s+)?\s*"
    r"(?:(?:(?<![a-z0-9_])ext\s*[:：]|(?:后缀名?|扩展名|文件格式)\s*(?:是|为|[:：=])?|格式\s*(?:是|为|[:：=]))"
    r"""\s*["'“]?(?:\*?\.)?(?P<explicit>[a-z0-9]+)(?![a-z0-9_])["'”]?"""
    r"|(?:\*?\.|(?<![a-z0-9_]))(?P<known>" + _KNOWN + r")(?![a-z0-9_]))"
    r"(?P<more>(?:\s*(?:或者|[;；/、,，|和或及])\s*(?:\*?\.)?(?:" + _KNOWN + r")(?![a-z0-9_]))*)",
    re.IGNORECASE | re.ASCII,
)


def picture_filter(text, extension=""):
    """Select suffixes before any result cap or digest grouping. Never widen an empty filter."""
    explicit, inferred, exclude = set(), set(), set()

    def collect(match):
        target = exclude if match["exclude"] else (explicit if match["explicit"] else inferred)
        target.add((match["explicit"] or match["known"]).lower())
        target.update(re.findall("[a-z0-9]+", match["more"].lower()))
        return " "

    description = _FORMAT.sub(collect, text).strip(" \t\r\n，,、。;；")
    # An explicit ext: or suffix clause wins over incidental format words.
    include = explicit or inferred
    unsupported = sorted(include.difference(EXTENSIONS))
    if unsupported:
        raise ValueError(f"按描述找图暂不支持 {unsupported[0]}，请用普通搜索 ext:{unsupported[0]}")
    allowed = (include or set(EXTENSIONS)) - exclude
    if extension:
        allowed.intersection_update({extension.lower().removeprefix(".")})
    filters = tuple(ext for ext in EXTENSIONS if ext in allowed)
    if not filters:
        raise ValueError("图片后缀条件冲突，请检查格式选择和描述中的后缀")
    return filters, description


def webp_size(data):
    """Check the RIFF envelope and dimensions before allocating a frame buffer."""
    if (len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP"
            or int.from_bytes(data[4:8], "little") + 8 != len(data)):
        return None
    chunk = data[12:16]
    n = int.from_bytes(data[16:20], "little")
    if n + (n & 1) + 20 > len(data):
        return None
    if chunk == b"VP8X" and n == 10:
        return (1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little"))
    if chunk == b"VP8L" and n >= 5 and data[20] == 0x2f:
        bits = int.from_bytes(data[21:25], "little")
        return (1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff))
    if chunk == b"VP8 " and n >= 10 and data[23:26] == b"\x9d\x01\x2a":
        return (int.from_bytes(data[26:28], "little") & 0x3fff,
                int.from_bytes(data[28:30], "little") & 0x3fff)
    return None


MAX_BYTES = 4 * 1024 * 1024


def model_image(data):
    """Convert only the first WebP frame for the native model. Keep source bytes for hashes."""
    if not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        return data
    size = webp_size(data)
    limit = MAX_BYTES
    if not size or len(data) > limit or not all(0 < n <= 4096 for n in size):
        raise ValueError("WebP 数据无效或超过尺寸限制")
    try:
        from PIL import Image
        with Image.open(BytesIO(data), formats=["WEBP"]) as frame:
            if frame.size != size:
                raise ValueError("WebP 尺寸与文件头不符")
            frame.load()
            rgb = Image.new("RGB", size, "white")
            rgb.paste(frame, mask=frame.getchannel("A") if "A" in frame.getbands() else None)
            out = BytesIO()
            rgb.save(out, format="PNG")
            if out.tell() > limit:
                # The existing model pipe accepts up to 4 MiB per image.
                rgb.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                out = BytesIO()
                rgb.save(out, format="PNG")
            return out.getvalue()
    except ImportError as exc:
        raise ValueError("WebP 分析需要带 WebP 解码器的 Pillow") from exc
    except (OSError, EOFError, RuntimeError, SyntaxError, ValueError) as exc:
        raise ValueError("WebP 图片解码失败") from exc
