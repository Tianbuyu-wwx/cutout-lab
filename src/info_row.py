"""Bound a single basic-table text row from its heading and visible strokes."""
from dataclasses import dataclass
import math
import re

import numpy as np


# Allowed heading positions in the UI03 layout. Never search by the field value.
HEADINGS = {"地区": (.04, .11), "出没地": (.21, .29), "活跃季节": (.39, .47),
            "出没时间": (.56, .68), "活跃天气": (.74, .86)}


@dataclass
class Row:
    first: list
    box: list
    warning: bool
    color: np.ndarray
    ink: np.ndarray


def _rect(line, width, height):
    x, y, r, h = (line.get(k) for k in ("left", "top", "right", "h"))
    if not all(type(n) in (float, int) and 0 <= n <= max(width, height) for n in (x, y, r, h)):
        return None
    if 0 <= x < r <= width and 0 <= y < y+h <= height:
        return math.floor(x), math.floor(y), math.ceil(r), math.ceil(y+h)


def locate(im, page, field, lines):
    """Return bounded pixels only. A missing anchor never authorizes a wider crop."""
    if (field not in HEADINGS or page.get("版式") != "万象馆图鉴" or page.get("标签页") != "基础信息"
            or not page.get("原图摘要") or len(lines) != 1 or "图形" in lines[0].get("kind", "")):
        return None
    raw = page.get("_raw")
    if not isinstance(raw, list) or len(raw) > 512 or not all(isinstance(x, dict) for x in raw):
        return None
    heads = [x for x in raw if x.get("text") == field and not x.get("field")]
    values = [x for x in raw if x.get("field") == field]
    if len(heads) != 1 or len(values) != 1:
        return None
    w, h = im.size
    head = _rect(heads[0], w, h)
    value = _rect(values[0], w, h)
    first = lines[0].get("first_box", lines[0]["box"])
    if not head or not value or list(value) != first:
        return None
    x, y, end, bottom = head
    step = bottom-y
    low, high = HEADINGS[field]
    if not (step >= 8 and 48*step <= w <= 80*step and low*w <= x <= high*w
            and .70*h <= y <= .91*h and 1.2*step <= end-x <= 5.2*step):
        return None
    x0, x1 = round(x-.18*step), round(x+.161*w)
    y0, y1 = round(y+1.14*step), round(y+2.79*step)
    # A neighbouring column, even in a shifted or narrow table, is off limits.
    boxes = []
    for line in raw:
        rect = _rect(line, w, h)
        if not rect or line is values[0]:
            continue
        left, top, right, base = rect
        if line.get("text") in HEADINGS and left > end and abs(top-y) < .45*step:
            x1 = min(x1, round(left-.18*step))
        boxes.append((line, rect))
    extra = False
    for line, (left, top, right, base) in boxes:
        if not (left < x1 and right > x0 and top < y1 and base > y0):
            continue
        if line.get("field"):
            return None
        if abs(top-value[1]) <= .36*step:
            extra = True
    l, t, r, b = first
    if not (0 <= x0 <= l < r <= x1 <= w and 0 <= y0 <= t < b <= y1 <= h):
        return None
    tile = im.crop((x0, y0, x1, y1)).convert("RGB")
    color = np.asarray(tile)
    gray = np.asarray(tile.convert("L"), dtype=np.float32)
    # In narrow columns the text can cover over half a scanline.
    ink = np.percentile(gray, 80, axis=1)[:, None] - gray
    ys, xs = np.where(ink > 41)
    if not len(xs):
        return None
    a, u, c, v = int(xs.min()), int(ys.min()), int(xs.max())+1, int(ys.max())+1
    if not (0 < a < c < x1-x0 and 0 < u < v < y1-y0 and .52*step <= v-u <= 1.24*step
            and c-a >= step and x0+a < r and x0+c > l and y0+u < b and y0+v > t):
        return None
    box = [min(l, x0+a), min(t, y0+u), max(r, x0+c), max(b, y0+v)]
    warning = extra or max(l-box[0], box[2]-r) >= .45*step
    pad = math.ceil(.1*step)
    region = np.s_[max(0,u-pad):v+pad, max(0,a-pad):c+pad]
    return Row(first, box, warning, color[region], ink[region])


def record(im, page):
    """Preserve the detector box and transcription. Only extend the source rectangle."""
    for field in HEADINGS:
        lines = page["字段来源"].get(field, [])
        row = locate(im, page, field, lines)
        if row and (row.box != row.first or row.warning):
            lines[0].update(box=row.box, first_box=row.first, row_warning=row.warning)


def reread(row, recognizer):
    """Both reads share pixels. Never promote this suggestion into raw evidence."""
    mask = np.clip(255-row.ink*2.2, 0, 255).astype(np.uint8)
    pair, _ = recognizer([np.ascontiguousarray(row.color[:, :, ::-1]), np.repeat(mask[:, :, None], 3, axis=2)])
    if len(pair) != 2:
        raise ValueError("整行复读不完整，请对照原图")
    texts = ["".join(s.split()).replace("，", ",") for s, _ in pair]
    if not all(math.isfinite(score) and score >= .45 for _, score in pair):
        raise ValueError("整行字迹不清，请对照原图")
    if texts[0] != texts[1]:
        raise ValueError("原色与增强图读数不同，请对照原图")
    if not re.fullmatch(r"[一-鿿A-Za-z0-9·、,（）()～~-]{1,24}", texts[0]) or texts[0] in HEADINGS:
        raise ValueError("未读到可靠的单行文字，请对照原图")
    return texts[0]
