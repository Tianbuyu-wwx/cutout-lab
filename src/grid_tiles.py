"""Local grid crops. Never trust browser filenames or infer an item from a cell."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import re

from PIL import Image, PngImagePlugin

MARKER = "CutoutLab.Grid"
MAX_BODY = 64 * 1024 * 1024


def is_tile(image):
    return str(image.info.get(MARKER, "")).startswith("v1 ")


def axis(a, b, count, limit):
    if not all(type(n) is int for n in (a[0], a[1], b[0], b[1], count, limit)):
        raise ValueError("格子坐标和行列数必须是整数")
    if not (2 <= count <= 12 and 0 <= a[0] < a[1] <= b[0] < b[1] <= limit <= 8192):
        raise ValueError("请从左上到右下框选完整的两个角格")
    p, q = a[1]-a[0], b[1]-b[0]
    if min(p, q) < 20 or max(p, q) > 1024 or abs(p-q)*10 > max(p, q):
        raise ValueError("两格尺寸不一致或超出 20 至 1024 像素")
    size = (p+q+1)//2
    span = sum(b)-sum(a)
    steps = count-1
    if not 2*size*steps <= span <= 3.5*size*steps:
        raise ValueError("格子重叠或间距过大，请核对完整行列数")
    starts = [((sum(a)-size)*steps+span*i+steps)//(2*steps) for i in range(count)]
    if starts[0] < 0 or starts[-1]+size > limit:
        raise ValueError("网格超出截图范围")
    return starts, size


def boxes(plan):
    if not isinstance(plan, dict):
        raise ValueError("需要网格参数")
    a, b = plan["first"], plan["last"]
    if any(not isinstance(r, list) or len(r) != 4 for r in (a, b)):
        raise ValueError("需要两个角格")
    xs, w = axis(a[::2], b[::2], plan["cols"], plan["width"])
    ys, h = axis(a[1::2], b[1::2], plan["rows"], plan["height"])
    if (len(xs)*len(ys) > 120 or max(w,h)*3 > min(w,h)*4
            or plan["width"]*plan["height"] > 24000000):
        raise ValueError("只支持规则近方格，最多 120 格、2400 万像素")
    return [(x,y,w,h) for y in ys for x in xs]


def _save(file, path, position, digest):
    raw = file.stream.read(6*1024*1024+1)
    if len(raw) > 6*1024*1024 or sha256(raw).hexdigest() != digest:
        raise ValueError("画面内容与预览不符，请重新框选")
    x,y,w,h = position
    with Image.open(BytesIO(raw), formats=["PNG"]) as original:
        if original.size != (w,h) or original.is_animated:
            raise ValueError("单格尺寸不符或含动画")
        image = original.convert("RGBA")
    if not image.getbbox() or all(lo == hi for lo,hi in image.getextrema()):
        raise ValueError("选中项包含纯色或全透明空格，请取消勾选")
    image.info.clear()
    marker = PngImagePlugin.PngInfo()
    marker.add_text(MARKER, f"v1 {x} {y} {w} {h}")
    with path.open("xb") as out:
        image.save(out, "PNG", pnginfo=marker)


@contextmanager
def stage(plan, files, uploads):
    positions = boxes(plan)
    picks, digests = plan["selected"], plan["digests"]
    if (not isinstance(picks, list) or not isinstance(digests, list)
            or not 1 <= len(picks) == len(files) == len(digests) <= 120
            or any(type(i) is not int or not 0 <= i < len(positions) for i in picks)
            or picks != sorted(set(picks))):
        raise ValueError("所选格子重复、缺失或次序不一致")
    token = plan["token"]
    if not isinstance(token,str) or not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("本批标记无效")
    # Exclusive creation prevents a retried POST after an ambiguous reply from importing twice.
    folder = uploads/("grid-"+token)
    folder.mkdir(parents=True)
    paths = []
    try:
        for i,file,digest in zip(picks, files, digests, strict=True):
            r,c = divmod(i, plan["cols"])
            path = folder/f"未命名-格图-R{r+1:02}C{c+1:02}.png"
            paths.append(path)
            _save(file, path, positions[i], digest)
        yield paths
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
        folder.rmdir()
        raise
