"""万象馆图鉴版式的 OCR：左上标题区 + 底部页签。

为什么不用整条 OCR：这两块都是"又宽又矮"的横条，整条喂进去会被降采样到认不出。
所以按模板切成小框分别识别，坐标都是原图绝对坐标，校对页可以直接裁图对照。

通用资料分两种。收藏纪录仅在本机回看原图，个人数据不写入资料栏。
  基础信息  地区/出没地/活跃季节/出没时间/活跃天气 + 一句注解
  万象科普  学名 + 科普正文（长文可能跨两张截图，由 pipeline 负责拼接）
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path
from unicodedata import normalize

import cv2
import numpy as np
from PIL import Image

from cutout import scale_box
from ocr_desc import get_ocr

ROOT = Path(__file__).resolve().parents[1]
TPL = json.loads((ROOT / "templates/ui03.json").read_text(encoding="utf-8"))

INFO_FIELDS = ["地区", "出没地", "活跃季节", "出没时间", "活跃天气"]
# 字库不含这些字。编号会重用，只有尺寸、版面底色、可识别字和标题字数也吻合才补字。
RARE_HEADINGS = {
    ("043", "8.00-16.00"): ("blue", ("红纹",), "红纹鳜"),
    ("051", "20.00-40.00"): ("blue", ("", "银"), "银鲳"),
    ("013", "1.50-2.50"): ("blue", ("青",), "青鳉"),
    ("021", "1.50-2.50"): ("blue", ("黄金",), "黄金鳉"),
    ("038", "8.00-16.00"): ("blue", ("彩石劈皱", "彩石皱","彩石"), "彩石鳑鲏"),
    ("052", "75.00-150.00"): ("blue", ("花尾燕",), "花尾燕魟"),
    ("061", "8.00-16.00"): ("blue", ("花",), "花鮨"),
    ("067", "2.00-3.40"): ("green", ("螂",), "蜣螂"),
    ("074", "3.00-5.00"): ("blue", ("鱼",), "鳀鱼"),
    ("090", "100.00-190.00"): ("blue", ("鱼",), "鳇鱼"),
    ("095", "16.00-32.00"): ("blue", ("虎河",), "虎河鲀"),
    ("100", "1.50-2.50"): ("blue", ("彩虹",), "彩虹鱥"),
    ("122", "60.00-95.00"): ("blue", ("赤",), "赤魟"),
    ("053", "13.00-21.00"): ("teal", ("脊尾齿指虾",), "脊尾齿指虾蛄"),
}


def _ocr_raw(img: Image.Image):
    res, _ = get_ocr()(np.asarray(img.convert("RGB")))
    out = []
    for box, txt, score in (res or []):
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        t = txt.strip()
        if not t:
            continue
        out.append({"text": t, "top": float(min(ys)), "bottom": float(max(ys)),
                    "left": float(min(xs)), "right": float(max(xs)),
                    "height": float(max(ys) - min(ys))})
    out.sort(key=lambda x: (x["top"], x["left"]))
    return out


def _read_box(img, box):
    """读一个小框，返回绝对坐标的行。"""
    x0, y0, x1, y1 = box
    out = []
    for ln in _ocr_raw(img.crop((x0, y0, x1, y1))):
        out.append({"text": ln["text"],
                    "left": ln["left"] + x0, "top": ln["top"] + y0,
                    "right": ln["right"] + x0, "h": max(6.0, ln["height"])})
    return out


def _format_date(text):
    for year, month, day in re.findall(r"(?<![\d./])\b(\d{4}|\d{2})[./-](\d{1,2})[./-](\d{1,2})(?![\d./])", text):
        try:
            return date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day)).strftime("%y.%m.%d")
        except ValueError:
            continue
    return ""


def _heading_retry(img, name, reference):
    narrow = img.width / img.height < 1.49
    x0, y0, x1, y1 = scale_box(img, (146, 110, 742, 185 if narrow else 182), TPL["ref_size"])
    crop = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"))
    light = crop.min(axis=2) >= 150
    columns = np.flatnonzero(light.sum(axis=0) >= max(3, round(light.shape[0] * 0.12)))
    if not len(columns):
        return name, None, "OCR"
    # Ignore detached UI or subject pixels after the first title line.
    gaps = np.flatnonzero(np.diff(columns) > light.shape[0] * 0.30)
    left, right = int(columns[0]), int(columns[gaps[0]] if len(gaps) else columns[-1]) + 1
    ys = np.flatnonzero(light[:, left:right].any(axis=1))
    top, bottom = int(ys[0]), int(ys[-1]) + 1
    if bottom - top < light.shape[0] * 0.45:
        return name, None, "OCR"
    aspect = (16 / 9) / (img.width / img.height) if narrow else 1
    length = round((right - left) / (bottom - top) * aspect)
    pad = max(2, round(light.shape[0] * (0.24 if narrow else 0.08)))
    line = crop[:, max(0, left - pad):right + pad]
    results, _ = get_ocr().text_recognizer([np.ascontiguousarray(line[:, :, ::-1])])
    fragment = re.sub(r"[^\u3400-\u9fff]", "", normalize("NFKC", results[0][0])) if results else ""
    chosen, source = name, "OCR"
    if reference:
        color, fragments, complete = reference
        red, green, blue = np.median(crop[:, crop.shape[1] // 2:], axis=(0, 1))
        theme = ("green" if green > blue + 20 else
                 "blue" if blue > green + 23 else "teal" if green > red + 25 else "")
        if (theme == color and length == len(complete)
                and (fragment in fragments or (name and name in fragments and fragment.startswith(name)))
                and (not name or name in fragments)):
            chosen, source = complete, "OCR 字库补全"
    if not chosen and 2 <= len(fragment) <= 10 and abs(len(fragment) - length) <= 1:
        chosen = fragment
    if chosen == name:
        return name, None, "OCR"
    return chosen, {"text": chosen, "original": fragment, "method": source, "field":"名称",
                    "left": x0 + left, "right": x0 + right,
                    "top": y0 + top, "h": bottom - top}, source


def parse_title(img: Image.Image):
    lines = _read_box(img, scale_box(img, TPL["title_box"], TPL["ref_size"]))
    txt = normalize("NFKC", " ".join(l["text"] for l in lines))

    from title_evidence import title_candidate
    selected, badge = title_candidate(lines)
    name = selected[1] if selected else ""
    for line in lines:
        text = normalize("NFKC",line["text"])
        if selected and line is selected[0]:
            line["field"] = "名称"
        elif re.search(r"(?:厘|cm\b)",text,re.I):
            line["field"] = "尺寸"
        elif re.search(r"(?<!\d)\d{3}(?!\d)",text):
            line["field"] = "编号"

    num = re.search(r"(?<!\d)(\d{3})(?!\d)", txt)
    size = re.search(r"(\d+(?:\.\d+)?)\s*[-~–—至]\s*(\d+(?:\.\d+)?)\s*(?:厘|cm\b)", txt, re.I)
    pts = re.search(r"积分\s*\+?\s*(\d+)", txt)
    number = num.group(1) if num else ""
    if not number:
        # 编号在左上色块里。单独放大白字，避免把星星当作字符。
        rec=getattr(get_ocr(),"text_recognizer",None)
        if rec and img.width/img.height>1.60:
            inputs = []
            for coords in [(150,45,279,108),(164,53,276,109)]:
                region=scale_box(img,coords,TPL["ref_size"])
                a=np.asarray(img.crop(region).convert("RGB"))
                digits=((a.min(axis=2)<195)*255).astype(np.uint8)
                inputs.extend([np.ascontiguousarray(a[:,:,::-1]), cv2.cvtColor(digits,cv2.COLOR_GRAY2BGR)])
            recognized,_=rec(inputs)
            candidates = [t for t,c in recognized if c>.60 and re.fullmatch(r"\d{3}",t)]
            if len(candidates)>=3 and len(set(candidates))==1:
                number=candidates[0]
                x0,y0,x1,y1 = scale_box(img,(150,45,279,109),TPL["ref_size"])
                lines.append(dict(field="编号",text=number,method="编号复读",left=x0,top=y0,right=x1,h=y1-y0))
    range_text = f"{size.group(1)}-{size.group(2)}" if size else ""
    original_title = name
    reference = RARE_HEADINGS.get((number, range_text))
    source = "OCR"
    if not badge and (not name or (reference and name in reference[1])):
        name, extra, source = _heading_retry(img, name, reference)
        if extra:
            lines.append(extra)
            lines.sort(key=lambda line: (line["top"], line["left"]))
    d = {"名称": name, "原始标题": original_title, "编号": number, "名称来源": source, "尺寸": range_text,
         "积分": pts.group(1) if pts else "",
         "日期": _format_date(txt),
         "稀有度": txt.count("◆") + txt.count("◇")}
    if badge:
        d["备注"] = "仅识别到活动标签，请对照原图核实名称"
    return d, lines


def _info_icon(img, label, field):
    height = label["h"]
    x, y = label["left"], label["top"] + height
    box = (max(0, int(x - .18 * height)), int(y + .02 * height),
           int(x + 1.66 * height), int(y + 1.76 * height))
    crop = np.asarray(img.crop(box).convert("RGB"), dtype=np.int16)
    dark = ((np.median(crop, axis=(0, 1)) - crop).mean(axis=2) > 28).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    blobs = sorted((b for b in stats[1:] if b[4] >= max(2, height**2 * .009)),
                   key=lambda b: b[4], reverse=True)
    if not blobs:
        return None
    _, _, w, h, area = blobs[0]
    rest = blobs[1:]
    result = ""
    if field == "出没时间":
        if .50 <= w / height <= .86 and .50 <= h / height <= .86 and area >= .62 * w * h:
            if sum(.08 <= b[2] / height <= .36 and .08 <= b[3] / height <= .36 for b in rest) >= 6:
                result = "白天"
        elif .92 <= h / height <= 1.48 and .64 <= w / height <= 1.45 and .26 <= area / (w * h) <= .62:
            if any(.26 <= b[2] / height <= .57 and .26 <= b[3] / height <= .57 for b in rest):
                result = "夜晚"
    elif 1.35 <= w / h <= 2.35 and w >= height and area >= .65 * w * h:
        if sum(b[1] >= blobs[0][1] + h and .08 <= b[2] / height <= .22 for b in rest) in (2, 3):
            result = "雨天"
    if result:
        return {"text": result, "left": box[0], "right": box[2], "top": box[1], "h": box[3] - box[1]}
    return None


def _table_anchor(img):
    """Locate the dotted horizontal rule, allowing for a captured window frame."""
    w, h = img.size
    if w < 900 or not 1.49 <= w / h <= 2.35:
        return None
    start = round(h*.70)
    band = np.asarray(img.crop((0, start, w, round(.89*h))).convert("L"), np.int16)
    edges = np.diff(band, axis=1) > 18
    y = int(edges.sum(axis=1).argmax())
    xs = np.flatnonzero(edges[y])
    if len(xs) < 140:
        return None
    # A few text strokes must not count as a rule. Require a regular run
    # across almost the full width, ignoring the large end dots.
    step = np.diff(xs)
    dense = np.flatnonzero((step >= w*.0018) & (step <= w*.006))
    if len(dense) < 140:
        return None
    left, right = int(xs[dense[0]]), int(xs[dense[-1]+1])
    scale = (right-left) / 2200
    if not (.79*w < right-left < .98*w and .025*w < left < .105*w):
        return None
    return left, start+y, scale


def _table_box(box, anchor, size):
    left, top, scale = anchor
    x, y, r, b = box
    # Positions in the reference image are measured from the first small dot.
    return (max(0, round(left+(x-179)*scale)), max(0, round(top+(y-1100)*scale)),
            min(size[0], round(left+(r-179)*scale)), min(size[1], round(top+(b-1100)*scale)))


def _info_columns(img, anchor=None):
    """五列固定顺序，标签读不全也不影响：按列号对字段。"""
    d = {k: "" for k in INFO_FIELDS}
    d["简介"] = ""
    lines = []
    narrow = anchor is None and img.width / img.height < 1.49
    for i, box in enumerate(TPL["info_cols"]):
        x0, y0, x1, y1 = scale_box(img, box, TPL["ref_size"])
        if anchor:
            x0, y0, x1, y1 = _table_box(box, anchor, img.size)
        if narrow:
            y0, y1 = round(img.height * .835), round(img.height * .918)
        ls = _read_box(img, (x0, y0, x1, y1))
        lines += ls
        texts = [l["text"] for l in ls]
        if not texts:
            continue
        val = texts[1] if len(texts) > 1 else ""
        if not val:
            val = texts[0] if texts[0] not in INFO_FIELDS else ""
        field = INFO_FIELDS[i]
        if val:
            ls[1 if len(ls)>1 else 0]["field"] = field
        if not val and field in {"出没时间", "活跃天气"} and texts[0] == field:
            icon = _info_icon(img, ls[0], field)
            if icon:
                val = icon["text"]
                icon.update(field=field,method="图形",original="")
                lines.append(icon)
        d[field] = val.strip()

    x0, y0, x1, y1 = scale_box(img, TPL["info_note"], TPL["ref_size"])
    if anchor:
        x0, y0, x1, y1 = _table_box(TPL["info_note"], anchor, img.size)
    if narrow:
        x0 = max(0, x0 - round(img.width * .0015))
        y0, y1 = round(img.height * .928), round(img.height * .965)
        note_crop = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.int16)
        bg = np.median(note_crop[:, -max(3, note_crop.shape[1] // 8):], axis=1)
        ink = ((bg[:, None] - note_crop).mean(axis=2) > 20).sum(axis=0)
        columns = np.flatnonzero(ink >= 2)
        if len(columns):
            x1 = min(x1, x0 + int(columns[-1]) + round(4.2 * (y1 - y0)))
    note = _read_box(img, (x0, y0, x1, y1))
    if note:
        for line in note:
            line["field"] = "简介"
        d["简介"] = "".join(l["text"] for l in note).strip()
        lines += note
    return d, lines


def _realign_info(img):
    anchor = _table_anchor(img)
    if anchor:
        info, lines = _info_columns(img, anchor)
        headers = {l["text"] for l in lines if l["text"] in INFO_FIELDS and not l.get("field")}
        if (len(headers) >= 3 and sum(bool(info[k]) for k in INFO_FIELDS) >= 3
                and not any(info[k] in INFO_FIELDS or info[k] in ("基础信息","万象科普","收藏纪录")
                            for k in INFO_FIELDS)):
            for line in lines:
                if line.get("field"):
                    line["method"] = "表格重定位 · " + line.get("method", "OCR")
            return info, lines
    return None


def _missing_cell(img, label, field):
    """Read an isolated short value only when a verified heading has no value."""
    x, y, h = label["left"], label["top"], label["h"]
    ref_x = TPL["info_cols"][INFO_FIELDS.index(field)][0] / TPL["ref_size"][0]
    if (h < 6 or not 48 <= img.width/h <= 80 or abs(x/img.width-ref_x) > .05
            or not .70*img.height < y < .91*img.height):
        return None
    x0, y0 = round(x-.17*h), round(y+1.14*h)
    x1, y1 = round(x+.14*img.width), round(y+2.79*h)
    if x0 < 0 or y1 > img.height or x1 > img.width:
        return None
    band = np.asarray(img.crop((x0,y0,x1,y1)).convert("RGB"), np.int16)
    ink = (np.median(band,axis=1,keepdims=True)-band).mean(axis=2) > 35
    yy, xx = np.where(ink)
    if not len(xx):
        return None
    l, t, r, b = int(xx.min()), int(yy.min()), int(xx.max())+1, int(yy.max())+1
    if not (.08*h <= l <= .52*h and t > 0 and r < band.shape[1] and b < band.shape[0]):
        return None
    box = dict(left=x0+l, top=y0+t, right=x0+r, h=b-t, field=field)
    if field == "出没时间" and 1.05*h < b-t < 1.45*h and abs((r-l)-(b-t)) < .15*h:
        # The outer rays of the sun can extend past the first, narrow icon crop.
        stats = cv2.connectedComponentsWithStats(ink.astype(np.uint8))[2][1:]
        parts = sorted((p for p in stats if p[4] >= .009*h*h), key=lambda p:p[4], reverse=True)
        if len(parts) == 9:
            cx, cy, w, height, area = parts[0]
            if (.50*h <= w <= .86*h and .50*h <= height <= .86*h and area >= .62*w*height
                    and abs(cx+w/2-(l+r)/2) < .12*h and abs(cy+height/2-(t+b)/2) < .12*h
                    and all(.08*h <= min(p[2:4]) <= max(p[2:4]) <= .36*h for p in parts[1:])):
                return dict(box, text="白天", method="图形补读", original="")
    if not (.62*h <= b-t <= 1.02*h and 1.45*h <= r-l <= 4.4*h):
        return None
    cuts = []
    for pad in (round(.10*h), round(.23*h)):
        tile = img.crop((x0+l-pad, y0+t-pad, x0+r+pad, y0+b+pad)).convert("RGB")
        cuts.append(np.ascontiguousarray(np.asarray(tile)[:,:,::-1]))
    results, _ = get_ocr().text_recognizer(cuts)
    if len(results) != 2 or results[0][0] != results[1][0] or not all(c >= .45 for _,c in results):
        return None
    value = results[0][0]
    if (re.fullmatch("[一-鿿]{2,4}", value) and .72*h <= (r-l)/len(value) <= 1.1*h
            and value not in (*INFO_FIELDS, "基础信息", "万象科普", "收藏纪录")):
        return dict(box, text=value, method="空白格补读")
    return None


def parse_info(img):
    info, lines = _info_columns(img)
    invalid = set(INFO_FIELDS) | {"基础信息", "万象科普", "收藏纪录"}
    if any(info[k] in invalid for k in INFO_FIELDS) or sum(bool(info[k]) for k in INFO_FIELDS)<3:
        aligned = _realign_info(img)
        if aligned:
            initial_note = info.get("简介")
            info, lines = aligned
            if info.get("简介") and not initial_note:
                info["简介补读"] = True
        for k in INFO_FIELDS:
            if info[k] in invalid:
                info[k] = ""
                for line in lines:
                    if line.get("field") == k:
                        line.pop("field")
    if sum(bool(info[k]) for k in INFO_FIELDS) >= 3:
        for field in INFO_FIELDS:
            if info[field]:
                continue
            headings = [l for l in lines if l["text"] == field and not l.get("field")]
            if len(headings) == 1:
                cell = _missing_cell(img, headings[0], field)
                if cell:
                    info[field] = cell["text"]
                    lines.append(cell)
    return info, lines


def latin_words(img, parts, text):
    """只在可见空隙和重新识别的文字一致时恢复被 OCR 吃掉的空格。"""
    if not re.fullmatch("[A-Z][a-zA-Z. ]{5,}",text):
        return text
    x,y = int(parts[0]["left"]), int(min(a["top"] for a in parts))
    right = int(parts[-1]["right"])
    h = int(max(a["h"] for a in parts))
    line = img.crop((x,y,right,y+h)).convert("RGB")
    gray = np.asarray(line.convert("L"),dtype=float)
    ink = ((np.percentile(gray,89,axis=1)[:,None]-gray)>33).any(axis=0)
    cols = np.flatnonzero(ink)
    spans = [(int(r-l),int((l+r)//2)) for l,r in zip(cols,cols[1:])
             if l>1.5*h and r-l>max(.245*h, img.width*.0046)]
    gaps = [pos for _,pos in spans]
    # The dots of the label's colon can form their own OCR block on small
    # screenshots. Do not send that fragment as the first Latin word.
    if (len(spans)==3 and re.fullmatch("[A-Z][a-z]{5,}",text)
            and gaps[1]-gaps[0] < h and gaps[1] < 3.5*h and gaps[2]-gaps[1] > 2*h
            and spans[1][0] >= 1.5*spans[0][0]):
        gaps = gaps[1:]
        parts[0]["间距核验"] = True
    if len(gaps)<2 or len(gaps)>5:
        return text
    # 第一段为“学名”标签。
    blocks = [np.ascontiguousarray(np.asarray(line.crop((a,0,b,h)))[:,:,::-1])
              for a,b in zip(gaps,gaps[1:]+[line.width]) if b-a>0]
    reader = getattr(get_ocr(), "text_recognizer", None)
    if reader and blocks:
        result,_ = reader(blocks)
        words = [x[0].strip() for x in result]
        if len(words)>1 and "".join(words)=="".join(text.split()) and all(re.fullmatch("[A-Za-z.]+",w) for w in words):
            return " ".join(words)
    return text


def parse_edu(img: Image.Image):
    d = {"学名": "", "科普": "", "万象馆分区": ""}
    lines = []
    for box in TPL.get("edu_halves", []):
        x0, y0, x1, y1 = scale_box(img, box, TPL["ref_size"])
        if img.width / img.height < 1.49:
            y0, y1 = round(img.height * .835), round(img.height * .978)
        lines += _read_box(img, (x0, y0, x1, y1))
    # 同一视觉行会被左右两半各识别出一段，先按 y 聚行再按 x 拼回去
    lines.sort(key=lambda l: (l["top"], l["left"]))
    rows = []
    tolerance = max(4, 18 * img.height / TPL["ref_size"][1])
    for l in lines:
        if rows and abs(l["top"] - rows[-1]["y"]) <= tolerance:
            rows[-1]["items"].append(l)
        else:
            rows.append({"y": l["top"], "items": [l]})

    body = []
    for row in rows:
        row["items"].sort(key=lambda l: l["left"])
        t = "".join(x["text"] for x in row["items"]).strip()
        m = re.match(r"^学\s*名(?:\s*[:：]+\s*|\s+)([a-zA-Z].+)$", t)
        if m:
            for part in row["items"]:
                part["field"] = "学名"
            sci = " ".join(m.group(1).split())
            if " " not in sci:           # Onthophagusgagates -> Onthophagus gagates
                sci = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sci)
            d["学名"] = latin_words(img, row["items"], sci)
            if row["items"][0].get("间距核验") and d["学名"] != sci:
                d["学名初读"] = sci
                row["items"][0]["method"] = "学名间距复核"
            continue
        area = re.search(r"万象馆[>＞一—\s·:/：-]*([一-鿿]{1,10}区)$", t)
        if area:
            for part in row["items"]:
                part["field"] = "万象馆分区"
            d["万象馆分区"] = area.group(1)
            continue
        if t.startswith("万象馆"):        # 面包屑不算正文
            continue
        for part in row["items"]:
            part["field"] = "科普"
        body.append(t)

    # Only detach a standalone tab bar above the scientific name. Retain the
    # line and its coordinates for review, including misread characters.
    leading = [row["items"][0].get("field") for row in rows[:3]]
    if (leading[:2] == ["科普", "学名"] or leading == ["科普", "万象馆分区", "学名"]) and (
            re.fullmatch(r"基础信息收藏[纪记]录万[象家]科普", "".join(body[0].split()))):
        d["科普页签"] = "".join(body.pop(0).split())
        for part in rows[0]["items"]:
            part["field"] = "科普页签"
    text = ""
    for part in body:
        part = re.sub(r"\s+", "", part)
        if not part:
            continue
        if text:
            for k in range(min(6, len(text), len(part)), 1, -1):
                if text[-k:] == part[:k]:
                    part = part[k:]
                    break
        text += part
    d["科普"] = text

    # 校对页要"一行一图"：把同一视觉行的左右片段合成一条，裁图才不会断成两截
    rows2, merged = [], []
    for l in lines:
        if rows2 and abs(l["top"] - rows2[-1]["top"]) <= tolerance:
            rows2[-1]["parts"].append(l)
        else:
            rows2.append({"top": l["top"], "parts": [l]})
    for row in rows2:
        parts = sorted(row["parts"], key=lambda x: x["left"])
        merged.append({"text": "".join(x["text"] for x in parts), "field": parts[0].get("field",""),
                       "left": min(x["left"] for x in parts),
                       "right": max(x["right"] for x in parts),
                       "top": min(x["top"] for x in parts),
                       "h": max(x["top"]+x["h"] for x in parts)-min(x["top"] for x in parts)})
        if parts[0].get("method"):
            merged[-1]["method"] = parts[0]["method"]
    return d, merged


def _spacing_agrees(pages, text):
    """A boxed re-read and a different source page must agree exactly."""
    if not re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+)+", text):
        return False
    joined = text.replace(" ", "")
    reread, separate = set(), set()
    for page in pages:
        value = page.get("学名")
        if not value:
            if page.get("学名间距复核"):
                return False
            continue
        digest = page.get("原图摘要")
        boxes = page.get("字段来源", {}).get("学名", [])
        if not digest or not any(b.get("box") for b in boxes):
            return False
        if value == joined and page.get("学名间距复核") == text:
            reread.add(digest)
        elif value == text and not page.get("学名间距复核"):
            separate.add(digest)
        else:
            return False
    return bool(reread and separate and reread.isdisjoint(separate))


def apply_spacing(groups):
    """Keep old page conflicts and first readings intact when formatting the display."""
    for row in groups:
        pages = row.get("证据页") or [row]
        readings = {p["学名间距复核"] for p in pages if p.get("学名间距复核")}
        if len(readings) != 1:
            continue
        text = readings.pop()
        if "学名" in (row.get("字段冲突") or {}):
            # Fill an empty display only. Preserve both original readings,
            # the conflict and its manual resolution requirement.
            if not row.get("学名") and _spacing_agrees(pages, text):
                row.update(学名初读=text.replace(" ", ""), 学名=text, 学名跨页复核=True)
            continue
        if (row.get("学名") and text != row["学名"] and text.replace(" ", "") == row["学名"]
                and all(not p.get("学名") or p.get("学名间距复核")==text for p in pages)):
            row.update(学名初读=row["学名"], 学名=text)


def infer_kind(img):
    """万象馆三套背景的左侧渐变，未知主题留空。"""
    patch = img.crop((round(img.width*.04),round(img.height*.35),
                      round(img.width*.14),round(img.height*.39)))
    colors = np.asarray(patch.convert("RGB").resize((8,6)),dtype=np.float32)
    r,g,b = np.median(colors,axis=(0,1))
    if not 68<=g<=227 or np.std(colors,axis=(0,1)).max()>20:
        return ""
    if b-g>18 and b-r>38:
        return "鱼"
    if g-b>30 and g-r>12:
        return "昆虫"
    if abs(g-b)<16 and min(g,b)-r>26:
        return "海岸生物"
    return ""


def _collection_selected(img):
    """A hovered tab also lights up. Check the small marker above the tab."""
    if img.width < 900 or abs(img.width / img.height - 16/9) > .02:
        return False
    box = scale_box(img, (0, 990, 1050, 1080), TPL["ref_size"])
    strip = np.asarray(img.crop(box).convert("L").resize((1050, 90), Image.Resampling.BILINEAR))
    left, middle, right = (np.mean(strip[4:26, x-17:x+17] > 210) for x in (303, 598, 893))
    return (left < .06 and right < .06 and .10 < middle < .38
            and np.mean(strip[36:85, 478:718] > 210) > .45)


def _locked_education(img, lines):
    """The centered unlock message can otherwise span two basic table cells."""
    if len(lines) != 1:
        return False
    line = lines[0]
    text = re.sub(r"\s+", "", line["text"])
    return (bool(re.fullmatch(r"完成万象馆捐赠手续后将解锁更多内容[。！!]?", text))
            and .75 <= line.get("top", 0) / img.height <= .93
            and .26 <= line.get("left", 0) / img.width < .50
            and .50 < line.get("right", 0) / img.width <= .74)


def _collection_page(img, title, title_lines, lines):
    """Keep personal catch statistics out of both the five-column table and article."""
    # The two wide OCR crops can miss a character at their shared boundary.
    # Trust only a row of distinct headings. A mention in prose is not a header.
    band = [line for line in lines if .73 <= line.get("top", 0) / img.height <= .87]
    headers = 0
    for line in band:
        text = re.sub(r"\s+", "", line["text"])
        if len(text) > 32 or not re.match(r"^(首次捕获|累[积计]捕获|最佳捕获|最佳[纪记]录时间)", text):
            continue
        row = sorted((other for other in band if abs(other["top"] - line["top"]) < img.height*.016),
                     key=lambda x:x["left"])
        combined = re.sub(r"\s+", "", "".join(part["text"] for part in row))
        if len(combined) <= 36:
            headers = max(headers, sum(bool(re.search(pattern, combined)) for pattern in
                                      ("首次捕获", "累[积计]捕获", "最佳捕获", "最佳[纪记]录时间")))
    selected = _collection_selected(img)
    if not selected and headers < 2:
        return None
    known = bool(selected and headers >= 3 and (title.get("编号") or title.get("名称")))
    result = dict(title)
    result.update(标签页="收藏纪录" if known else "未知页", 收藏栏=True,
                  _lines=title_lines, 类别=infer_kind(img))
    if not result.get("名称") and result.get("编号"):
        result["名称"] = "未命名" + result["编号"]
    note = "个人收藏纪录" if known else "疑似收藏纪录，页签待核"
    result["备注"] = "。".join(filter(None, [title.get("备注"), note+"，请另用基础信息或万象科普页填写资料"]))
    return result


def parse(img: Image.Image) -> dict:
    """返回字段 + _lines（原图绝对坐标，供校对页裁图）。

    按需识别：先看科普区，有"学名"就到此为止（省掉 6 次信息列 OCR）；
    没有才去读信息列。整批能快 3 倍。
    """
    title, title_lines = parse_title(img)
    from capture_watch import analyze
    if analyze(img).startswith("已收基础页"):
        edu, edu_lines = {"学名":"","科普":""}, []
    else:
        edu, edu_lines = parse_edu(img)

    # Check before the article length heuristic. On a basic-tab shortcut there
    # are no article lines, so check the actual column headers below instead.
    if _locked_education(img, edu_lines):
        locked = dict(title, 标签页="未解锁", 类别=infer_kind(img), _lines=title_lines)
        if not locked.get("名称") and locked.get("编号"):
            locked["名称"] = "未命名" + locked["编号"]
        locked["备注"] = "。".join(filter(None, [title.get("备注"), "科普未解锁，请解锁后补拍"]))
        return locked
    if edu_lines:
        record = _collection_page(img, title, title_lines, edu_lines)
        if record:
            return record

    # A shifted basic page can put all five headers in the long-text band.
    table = (not edu["学名"] and len(edu["科普"]) > 60 and any("".join(l["text"].split()) == "".join(INFO_FIELDS)
                                    for l in edu_lines))
    if table:
        info, info_lines = _realign_info(img) or ({k: "" for k in INFO_FIELDS}, [])
        if info.get("简介"):
            info["简介补读"] = True
        edu["科普"] = ""
    elif bool(edu["学名"]) or len(edu["科普"]) > 60:
        info, info_lines = {k: "" for k in INFO_FIELDS} | {"简介": ""}, []
    else:
        info, info_lines = parse_info(img)
        if not edu_lines or info_lines:
            record = _collection_page(img, title, title_lines, info_lines)
            if record:
                return record

    has_edu = bool(edu["学名"]) or len(edu["科普"]) > 60
    has_info = any(info[k] for k in INFO_FIELDS)

    d = dict(title)
    # 先看有没有"学名"：科普页的正文会串到信息列里，不能靠 has_info 先判
    if has_edu and edu["学名"]:
        d["标签页"] = "万象科普"
        d.update(edu)
        lines = title_lines + edu_lines
    elif has_info:
        d["标签页"] = "基础信息"
        d.update(info)
        lines = title_lines + info_lines
    elif has_edu:
        d["标签页"] = "万象科普"
        d.update(edu)
        lines = title_lines + edu_lines
    else:
        d["标签页"] = "未知页"
        d["备注"] = "页签未核实，请对照原图"
        lines = title_lines + [{k:v for k,v in line.items() if k!="field"}
                               for line in edu_lines+info_lines]

    if not d.get("名称"):
        d["名称"] = f"未命名{d['编号']}" if d.get("编号") else ""
    d["类别"] = infer_kind(img)
    # 只有编号、颜色、标题残片和学名都吻合时才能补齐罕见字。
    if d.get("类别")=="鱼":
        names = {("038","rhodeussinensis"):("彩石","彩石鳑鲏"),
                 ("043","sinipercachuatsi"):("红纹","红纹鳜"),
                 ("051","pampusargenteus"):("未命名051","银鲳")}
        ref = names.get((d["编号"],"".join(d.get("学名","").lower().split())))
        if ref and d.get("名称")==ref[0]:
            d["名称"], d["名称来源"] = ref[1], "编号与学名复核"
    d["_lines"] = lines
    return d


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "wiki截图" / "万象馆图鉴"
    files = [p for p in folder.rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg")]
    for p in sorted(files):
        d = parse(Image.open(p).convert("RGB"))
        print(f"\n=== {p.name[:22]} === {d['标签页']} | {d['名称']} | {d['编号']}")
        if d["标签页"] == "万象科普":
            print("   学名:", d["学名"])
            print("   科普:", d["科普"][:70])
        else:
            print("   ", {k: d[k] for k in INFO_FIELDS})
