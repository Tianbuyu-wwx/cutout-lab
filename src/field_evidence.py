"""Pixel coordinates originate in a parser. Never infer a field from its display order."""
import base64
import io
import math
import re
import unicodedata
from PIL import Image, ImageDraw
import info_row
import originals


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
    return originals.read(page, rows=rows)[1]


def fragments(page, field, size):
    lines = page.get("字段来源", {}).get(field, [])
    second = page.get("字形复读")
    if field == "名称" and isinstance(second, dict):
        lines = [dict(box=second.get("box"), raw=second.get("初读", ""), kind="原图标题区")]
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


def changed_letters(im, second, box):
    """Magnify changed positions in the original title, never render a guessed glyph."""
    word, edits = second.get("读数"), second.get("字位")
    if (not isinstance(word, str) or not re.fullmatch(r"[一-鿿]{2,9}", word)
            or not isinstance(edits, list) or not 1 <= len(edits) <= 2):
        return []
    x, y, u, v = box
    step = (u-x)/len(word)
    result = []
    for edit in edits:
        pos = edit.get("position") if isinstance(edit, dict) else None
        if type(pos) != int or not 1 <= pos <= len(word) or edit.get("char") != word[pos-1]:
            return []
        l, r = int(x+(pos-1)*step), math.ceil(x+pos*step)
        if r <= l:
            return []
        tile = im.crop((l, y, r, v)).convert("RGB")
        tile.thumbnail((144, 144), Image.Resampling.LANCZOS)
        result.append(dict(position=pos, image=encode(tile)))
    return result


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
        row = info_row.locate(im, page, field, lines)
        if any("first_box" in line for line in lines) and (not row or boxes != [row.box]):
            raise ValueError("整行范围与原图不符，请核对原始截图")
        if row:
            boxes = [row.box]
            if reread:
                from ocr_desc import get_ocr
                return dict(proposal=info_row.reread(row, get_ocr().text_recognizer), boxes=boxes)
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
        gap=(field=="名称" and not page.get("字形复读") and page.get("版式")=="万象馆图鉴" and bool(page.get("原图摘要"))
             and page.get("名称来源","OCR")=="OCR" and page.get("原始标题")==page.get("名称")
             and possible_gap(im,page.get("原始标题")) is not None)
        draw = ImageDraw.Draw(crop)
        for l,t,r,b in boxes:
            draw.rectangle((max(0,l-x-3),max(0,t-y-3),r-x+2,b-y+2),outline="#009e84",width=2)
        context = {}
        if field == "名称" and isinstance(page.get("字形复读"), dict):
            context["letter_images"] = changed_letters(im, page["字形复读"], boxes[0])
        if row:
            context["row"] = dict(warning=row.warning, first=row.first)
            if row.warning:
                context["row"]["image"] = encode(im.crop(row.first).convert("RGB"))
        return dict(image=encode(crop),boxes=boxes,raw="\n".join(str(l.get("raw","")) for l in lines),
                    method="、".join(dict.fromkeys(l.get("kind","OCR") for l in lines)),
                    extent=[x,y,crop.width,crop.height],possible_gap=gap, **context)


def title_preview(page, rows):
    """Use the original title pixels, including both ends of a possibly truncated line."""
    import title_evidence
    with Image.open(io.BytesIO(read_bytes(page, rows))) as im:
        if (im.width * im.height > 32 * 1024 * 1024 or getattr(im, "is_animated", False)
                or list(im.size) != page.get("原图尺寸")):
            raise ValueError("原图尺寸或帧数不符，请逐页核对")
        # A window caption may push a number into the usual title band.
        # Prefer the exact box used for a second reading, never a nearby number.
        lines = fragments(page, "名称", im.size)
        region = None if page.get("字形复读") else title_evidence.title_region(im)
        if region is not None:
            box = region[2]
        elif len(lines) == 1:
            box = lines[0]["box"]
        else:
            raise ValueError("无法定位完整标题，请逐页核对")
        x, y, u, v = box
        if not (0 <= x < u <= im.width and 0 <= y < v <= im.height):
            raise ValueError("标题区超出原图")
        pad = max(6, round((v-y) * .4))
        # The OCR box may miss the first or last character.
        side = max(pad, v-y)
        tile = im.crop((max(0, x-side), max(0, y-pad), min(im.width, u+side), min(im.height, v+pad))).convert("RGB")
        tile.thumbnail((880, 172), Image.Resampling.LANCZOS)
    second = page.get("字形复读")
    word = second.get("读数") if isinstance(second, dict) else None
    if not isinstance(word, str) or not re.fullmatch(r"[一-鿿]{2,9}", word):
        word = ""
    return dict(image=encode(tile), tab=page.get("标签页") or "", initial=page.get("原始标题") or "",
                reading=word, hint=bool(word and second.get("仅供对照")))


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


def possible_gap(im, reading):
    """Count square title cells only. Not evidence of identity or an OCR result."""
    import title_evidence as te
    if not isinstance(reading,str) or not re.fullmatch(r"[\u4e00-\u9fff]{1,8}",reading):
        return None
    try:
        g=te.glyph(im)
        # White strokes are slightly shorter than the square advance of a character.
        if g and abs(g["width"]/1.05-(len(reading)+1))<=.25 and te.usable(g,"字"*(len(reading)+1)):
            return g
    except (ValueError,MemoryError,IndexError,OSError):
        return None
    return None


def locate_gap(reading,scores):
    """Align existing characters in order, allowing exactly one insertion and no replacement."""
    import numpy as np
    count=len(reading)+1
    if (not re.fullmatch(r"[\u4e00-\u9fff]{1,8}",reading) or scores.shape!=(count,0xa000-0x4e00)
            or not np.isfinite(scores).all()):
        return None
    alignments=[]
    for skip in range(count):
        values=[float(scores[i+(i>=skip),ord(ch)-0x4e00]) for i,ch in enumerate(reading)]
        alignments.append((sum(values),skip,min(values)))
    first,second=sorted(alignments,reverse=True)[:2]
    if first[0]-second[0]<.10 or first[2]<.46:
        return None
    line=scores[first[1]]
    indices=np.argsort(-line)[:4]
    if line[indices[0]]<.78 or line[indices[0]]-line[indices[1]]<.008:
        return None
    letters=[chr(int(i)+0x4e00) for i in indices if line[i]>=.75]
    # Similar radicals can change the top match. No preselection or ranking in the editor.
    return dict(position=first[1],letters=sorted(letters))


def spelling(page,rows):
    """Read pixels from the original only, without a catalogue, edits or a correction dictionary."""
    import numpy as np
    import title_evidence as te
    reading=page.get("原始标题","")
    if (not page.get("原图摘要") or not reading or reading!=page.get("名称")
            or page.get("名称来源","OCR")!="OCR"):
        return None
    with Image.open(io.BytesIO(read_bytes(page,rows))) as im:
        if im.width*im.height>32*1024*1024 or getattr(im,"is_animated",False):
            return None
        g=possible_gap(im,reading)
    if not g:
        return None
    alphabet=te._alphabet()
    if alphabet is None:
        return None
    pieces=np.array_split(te.unpack(g),len(reading)+1,axis=1)
    scores=np.stack([te._vector(part) for part in pieces]) @ alphabet.T
    result=locate_gap(reading,scores)
    if not result:
        return None
    part=pieces[result["position"]]
    preview=Image.fromarray(np.uint8(np.clip(part,0,1)*255)).resize((96,96),Image.Resampling.BILINEAR)
    return dict(original=reading,image=encode(preview),**result)
