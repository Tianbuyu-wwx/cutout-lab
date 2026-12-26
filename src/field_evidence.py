"""Pixel coordinates originate in a parser. Never infer a field from its display order."""
import base64
import hashlib
import io
import math
import re
import unicodedata
from PIL import Image, ImageDraw
from title_evidence import Originals, file_bytes


def annotate(lines, size, origin=(0, 0)):
    """Return half-open, original-pixel boxes grouped by field on one source page."""
    out = {}
    w, h = size
    dx, dy = origin[:2]
    for line in lines:
        if not isinstance(line, dict) or not line.get("field"):
            continue
        if line["left"] < 0 or line["top"] < 0:
            continue
        left, top = math.floor(line["left"] + dx), math.floor(line["top"] + dy)
        right = math.ceil(line["right"] + dx)
        bottom = math.ceil(line["top"] + line["h"] + dy)
        if not (0 <= left < right <= w and 0 <= top < bottom <= h):
            continue
        if len(origin)>=4 and (right>origin[2] or bottom>origin[3]):
            continue
        out.setdefault(line["field"], []).append(dict(box=[left, top, right, bottom],
            raw=line.get("original", line["text"]), kind=line.get("method","OCR")))
    return {"原图尺寸": list(size), "字段来源": out}


def read_bytes(page, rows):
    p = Originals(rows).find(page)
    if p is None:
        raise ValueError("未定位到这一页原图。请检查原始截图位置。")
    blob = file_bytes(p)
    if page.get("原图摘要") and hashlib.sha256(blob).hexdigest() != page["原图摘要"]:
        raise ValueError("原图内容已变化，请核对原始截图。")
    return blob


def fragments(page, field, size):
    lines = page.get("字段来源", {}).get(field, [])
    if not lines or tuple(page.get("原图尺寸", ())) != size:
        return []
    w, h = size
    if not isinstance(lines, list) or len(lines) > 100:
        raise ValueError("字段坐标无效")
    for line in lines:
        box = line.get("box") if isinstance(line, dict) else None
        if not (isinstance(box, list) and len(box)==4 and all(type(n) is int for n in box)
                and 0 <= box[0] < box[2] <= w and 0 <= box[1] < box[3] <= h):
            raise ValueError("字段坐标超出原图")
    return lines


def encode(im):
    im.thumbnail((1344, 800), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out,format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def excerpt(page, rows, field, reread=False):
    with Image.open(io.BytesIO(read_bytes(page, rows))) as im:
        if im.width*im.height > 32*1024*1024 or getattr(im,"is_animated",False):
            raise ValueError("原图尺寸或帧数超出限制")
        lines = fragments(page, field, im.size)
        if not lines:
            if reread:
                raise ValueError("此页没有可信字段坐标，无法局部重读")
            return dict(image=encode(im.convert("RGB")), boxes=[], raw="", notice="未记录有效坐标，显示完整页")
        boxes = [line["box"] for line in lines]
        left, top, right, bottom = zip(*boxes)
        pad = max(5,round(.35*max(b-t for b,t in zip(bottom,top))))
        x,y = max(0,min(left)-pad),max(0,min(top)-pad)
        crop = im.crop((x,y,min(im.width,max(right)+pad),min(im.height,max(bottom)+pad))).convert("RGB")
        if reread:
            from ocr_desc import _lines, get_ocr
            if field in ("名称","编号","尺寸") and len(boxes)==1:
                # The detector often discards tightly cropped two-character lines.
                import numpy as np
                a=np.ascontiguousarray(np.asarray(crop)[:,:,::-1])
                candidates,_=get_ocr().text_recognizer([a])
                proposal=candidates[0][0].strip() if candidates else ""
            else:
                proposal = "".join(line["text"] for line in _lines(crop))
            if not proposal:
                raise ValueError("未读到文字，请查看原图")
            return dict(proposal=proposal, boxes=boxes)
        draw = ImageDraw.Draw(crop)
        for l,t,r,b in boxes:
            draw.rectangle((max(0,l-x-3),max(0,t-y-3),r-x+2,b-y+2),outline="#009e84",width=2)
        return dict(image=encode(crop),boxes=boxes,raw="\n".join(str(l.get("raw","")) for l in lines),
                    method="、".join(dict.fromkeys(l.get("kind","OCR") for l in lines)),
                    extent=[x,y,crop.width,crop.height])


def latin_warnings(text):
    if not text:
        return []
    value = unicodedata.normalize("NFKC", text)
    warnings=[]
    if re.search(r"[㐀-鿿]",value):
        warnings.append("学名混入中文")
    if not re.match("[A-Z]",value) or re.search(r"\s{2,}|^\s|\s$",value):
        warnings.append("学名首字母或空格待核")
    if value.count('"')%2 or value.count("“") != value.count("”"):
        warnings.append("学名引号未配对")
    return warnings
