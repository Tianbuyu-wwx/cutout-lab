"""Local screenshot evidence. The raw OCR pass never sees the library or the corrected title."""
from __future__ import annotations

import base64
from collections import OrderedDict
from functools import lru_cache
import os
import hashlib
import io
import re
from pathlib import Path
import unicodedata

import cv2
import numpy as np
from PIL import Image, ImageFont

# Content-keyed and process-local. Never trust a work bundle to populate this cache.
_CACHE = OrderedDict()
MAX_FILE = 64 * 1024 * 1024
SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def title_candidate(lines):
    """Return the winning OCR line and whether it is an event badge."""
    candidates = []
    for line in lines:
        word = re.sub(r"[^\u3400-\u9fff]", "", line["text"])
        if 2 <= len(word) <= 10 and not any(s in line["text"] for s in ("积分","收藏","厘","学名","稀有","编号")):
            candidates.append((line["h"], word, line))
    if not candidates:
        return None, False
    height, word, best = max(candidates, key=lambda x:x[:2])
    if word.endswith("限定"):
        # The seasonal badge sits beside the number. Never promote a second
        # line or use the catalogue to fill a missing title.
        same_row = "top" in best and any(
            "top" in line and abs(line["top"]-best["top"]) < height
            and re.search(r"(?<!\d)\d{3}(?!\d)", unicodedata.normalize("NFKC",line["text"]))
            for line in lines)
        if same_row or word.endswith("季限定"):
            return None, True
    return (best, word), False


def raw_fields(lines):
    text = unicodedata.normalize("NFKC", " ".join(line["text"] for line in lines))
    selected, _ = title_candidate(lines)
    number = re.search(r"(?<!\d)(\d{3})(?!\d)", text)
    size = re.search(r"(\d+(?:\.\d+)?)\s*[-~–—至]\s*(\d+(?:\.\d+)?)\s*(?:厘|cm\b)", text, re.I)
    return dict(title=selected[1] if selected else "",
                number=number[1] if number else "", size="-".join(size.groups()) if size else "")


def title_region(im):
    """Return the uncompressed title mask, aspect ratio and half-open pixel box."""
    w, h = im.size
    if min(w, h) < 360 or not 1.2 <= w/h <= 2.6:
        return None
    # The museum panel scales with width on 16:10 and 16:9. Locate the dark
    # gaps above and below the title to allow for cropped window borders.
    sy = w/2560 if 1.49 <= w/h <= 1.86 else h/1440
    band = im.crop((round(w*146/2560), round(sy*94), round(w*742/2560), round(sy*235)))
    a = np.asarray(band.convert("RGB")).min(axis=2)
    light = (a[:,:round(w*110/2560)]>=150).sum(axis=1)
    # Windowed captures sometimes include the title bar. Look for a second
    # baseline only when the putative title line is visibly split.
    offset = 0
    if np.count_nonzero(light[round(45*sy):round(65*sy)] < 2) > 9*sy:
        offset = round(40*sy)
    start = round(34*sy)+offset
    end = round(72*sy)+offset
    y0 = start-1-int(np.argmin(light[:start][::-1]))
    y1 = end+int(np.argmin(light[end:end+round(28*sy)]))
    a = a[y0:y1+1]
    cols = np.flatnonzero((a >= 150).sum(axis=0) >= max(3, round(a.shape[0]*.10)))
    if len(cols) < 2:
        return None
    gaps = np.flatnonzero(np.diff(cols) > a.shape[0]*.33)
    title = a[:, cols[0]:cols[gaps[0] if len(gaps) else -1]+1]
    y = np.flatnonzero((title >= 150).any(axis=1))
    if len(y) < a.shape[0]*.40:
        return None
    mask = np.clip((title[y[0]:y[-1]+1].astype(np.float32)-125)/100, 0, 1)
    ratio = mask.shape[1]/mask.shape[0]*((16/9)/(w/h) if w/h < 1.49 else 1)
    if not 1.3 < ratio < 11 or not .06 < mask.mean() < .85:
        return None
    x = round(w*146/2560) + int(cols[0])
    top = round(sy*94) + y0 + int(y[0])
    return mask, ratio, [x, top, x+mask.shape[1], top+mask.shape[0]]


def glyph(im):
    """Fixed title band only. Store a small 2-bit mask, without the screenshot or its path."""
    region = title_region(im)
    if region is None:
        return None
    mask, ratio, _ = region
    return _pack_glyph(mask, ratio)


def _pack_glyph(mask, ratio):
    raw = cv2.resize(mask, (192,32), interpolation=cv2.INTER_AREA)
    values = np.rint(raw*3).astype(np.uint8).reshape(-1,4)
    packed = (values[:,0]<<6) | (values[:,1]<<4) | (values[:,2]<<2) | values[:,3]
    return dict(width=round(ratio,4), bits=base64.b64encode(packed.tobytes()).decode("ascii"))


def unpack(record):
    raw = base64.b64decode(record["bits"], validate=True)
    if len(raw) != 1536 or not 1.3 <= float(record["width"]) <= 11:
        raise ValueError("标题样本无效")
    a = np.frombuffer(raw, dtype=np.uint8)[:,None]
    mask = ((a >> np.array([6,4,2,0], dtype=np.uint8)) & 3).reshape(32,192).astype(np.float32)/3
    if not .04 < mask.mean() < .9:
        raise ValueError("标题样本为空或背景过多")
    return cv2.GaussianBlur(mask,(5,3),.85)


def same_print(first, second):
    """Strict visual veto for narrowing an intake folder, never a match score."""
    if not first or not second:
        return False
    try:
        width = float(first["width"])
        if abs(width-float(second["width"])) > .25:
            return False
        a, b = unpack(first), unpack(second)
    except (KeyError, TypeError, ValueError):
        return False
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    if lo.sum() < .90 * hi.sum():
        return False
    # A near-identical long title can still have one completely different character.
    cells = max(2, round(width))
    return all(part.sum() >= .80 * max(1., limit.sum())
               for part, limit in zip(np.array_split(lo, cells, axis=1), np.array_split(hi, cells, axis=1)))


def preview(record):
    buf = io.BytesIO()
    Image.fromarray(np.uint8(255*unpack(record))).save(buf, format="PNG")
    return buf.getvalue()


def checked_template(template, name):
    if not isinstance(template,dict) or not re.fullmatch(r"[0-9a-f]{64}",str(template.get("sha",""))):
        raise ValueError("标题样本缺少来源")
    if not usable(template, name):
        raise ValueError("标题笔画不清，请换一张更清晰的截图")
    if abs(float(template["width"])-len(name)) > .55:
        raise ValueError("标题字数与物品名称不符，请检查原图")
    return {k:template[k] for k in ("width","bits","sha","number","size","category")}


def file_bytes(path):
    if path.suffix.lower() not in SUFFIXES or path.is_symlink():
        raise ValueError("请使用本地静态截图")
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        if size > MAX_FILE:
            raise ValueError("原图超过 64 MiB")
        # Do not allocate a 64 MiB read buffer for each small screenshot on Windows.
        blob = f.read(size + 1)
        if len(blob) != size:
            raise ValueError("原图正在写入，请稍后重试")
    return blob


def panel_preview(blob, expected=""):
    """Manual inspection only. Never supply this enhanced crop to OCR or the matcher."""
    if expected and hashlib.sha256(blob).hexdigest() != expected:
        raise ValueError("原图内容已变化")
    with Image.open(io.BytesIO(blob)) as im:
        if im.width * im.height > 32*1024*1024 or getattr(im, "is_animated", False):
            raise ValueError("截图尺寸或帧数无效")
        # Estimate the active frame on a small preview. Only remove contiguous dark
        # borders, and always leave room for a window caption and shifted panels.
        small = np.asarray(im.convert("L").resize((320, 180), Image.Resampling.BOX))
        rows, cols = np.where(small > 16)
        if not len(rows) or np.ptp(rows) < 110 or np.ptp(cols) < 195:
            raise ValueError("画面过暗或遮挡，请查看完整原图")
        x = int(cols.min()) * im.width // 320
        y = int(rows.min()) * im.height // 180
        w = (int(np.ptp(cols)) + 1) * im.width / 320
        h = (int(np.ptp(rows)) + 1) * im.height / 180
        box = (x, y, min(im.width, x+round(.37*w)), min(im.height,y+round(.32*h)))
        if box[2]-x < 96 or box[3]-y < 48:
            raise ValueError("截图太小，请查看完整原图")
        crop = im.crop(box).convert("RGB")
    crop.thumbnail((760, 410), Image.Resampling.LANCZOS)
    gray = np.asarray(crop.convert("L"))
    lo, hi = np.percentile(gray, (.5,99.5))
    def encode(img):
        out = io.BytesIO()
        img.save(out, format="PNG")
        return base64.b64encode(out.getvalue()).decode("ascii")
    result = dict(original=encode(crop), box=box, low_contrast=bool(hi-lo < 48))
    if hi-lo >= 5:
        stretch = np.clip((gray.astype(np.float32)-lo)*255/(hi-lo),0,255).astype(np.uint8)
        result["enhanced"] = encode(Image.fromarray(stretch))
    return result


def read(path, expected=""):
    """Read the actual title panel again. This intentionally bypasses rule completions."""
    blob = file_bytes(path)
    digest = hashlib.sha256(blob).hexdigest()
    if expected and digest != expected:
        raise ValueError("原图内容已变化")
    if digest not in _CACHE:
        import ocr_museum
        import ocr_desc
        with Image.open(io.BytesIO(blob)) as im:
            if im.width*im.height > 32*1024*1024 or getattr(im, "is_animated", False):
                raise ValueError("原始截图尺寸或帧数无效")
            ocr_desc.limit_ocr_cpu(3)
            box = ocr_museum.scale_box(im, ocr_museum.TPL["title_box"], ocr_museum.TPL["ref_size"])
            lines = ocr_museum._read_box(im,box)
            result = raw_fields(lines)
            result.update(sha=digest, category=ocr_museum.infer_kind(im), glyph=glyph(im))
        _CACHE[digest] = result
        if len(_CACHE) > 1200:
            _CACHE.popitem(last=False)
    _CACHE.move_to_end(digest)
    return _CACHE[digest]


def as_template(reading, name):
    if not reading or not reading.get("glyph"):
        raise ValueError("未找到万象馆标题")
    if not all(reading.get(k) for k in ("number","size","category")):
        raise ValueError("原图编号、尺寸或类别未读全")
    return checked_template({**reading, **reading["glyph"]}, name)


def path_key(path):
    return hashlib.sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()[:24]


class Originals:
    """Resolve legacy pages by the exact path-derived ID, never by basename alone."""
    def __init__(self, rows):
        self.parents = set()
        for r in rows:
            hint = r.get("源文件路径")
            if isinstance(hint,str) and hint and not hint.startswith(("\\\\","//")):
                p = Path(hint)
                if p.is_absolute() and p.name == r.get("源文件"):
                    self.parents.add(p.parent)

    def find(self, row):
        name, hint = row.get("源文件"), row.get("源文件路径")
        if not isinstance(name,str) or not name or Path(name).name != name or ":" in name:
            return None
        if isinstance(hint,str) and hint and not hint.startswith(("\\\\","//")):
            p = Path(hint)
            if p.is_absolute() and p.name == name and p.is_file():
                if not row.get("原图摘要") and path_key(p)!=row.get("id"):
                    return None
                return p
        for parent in self.parents:
            p = parent / name
            if path_key(p) == row.get("id") and p.is_file():
                return p
        return None

    def inspect(self, row):
        try:
            path = self.find(row)
            if path is None:
                return None
            return read(path,row.get("原图摘要",""))
        except Exception:
            # A decoder, OCR provider or missing original must not block manual review.
            return None

    def native_characters(self, row, reading):
        """Verify the unquantized band from the exact page, without a proposed name."""
        digest = reading.get("sha")
        g = reading.get("glyph")
        if not digest or digest != row.get("原图摘要") or not g:
            return ""
        try:
            length = _character_count(g)
            if not length or _alphabet() is None:
                return ""
            path = self.find(row)
            if path is None or path_key(path) != row.get("id"):
                return ""
            blob = file_bytes(path)
            if hashlib.sha256(blob).hexdigest() != digest:
                return ""
            with Image.open(io.BytesIO(blob)) as im:
                if im.width * im.height > 32 * 1024 * 1024 or getattr(im, "is_animated", False):
                    return ""
                region = title_region(im)
            if region is None:
                return ""
            mask, ratio, _ = region
            if mask.shape[0] < 40 or _pack_glyph(mask, ratio) != g:
                return ""
            # Require stable winners and a larger lead than for stored 2-bit masks.
            raw = _read_mask(mask, length, .03)
            if raw and raw == _read_mask(cv2.GaussianBlur(mask, (5,5), 1), length, .03):
                return raw
        except (OSError, ValueError, TypeError, KeyError, cv2.error, Image.DecompressionBombError):
            pass
        return ""


# A second, independent read for rare characters. Compare each position with the
# full basic CJK block, never with a shortlist derived from the user's catalogue.
def _vector(mask):
    y, x = np.where(mask > .4)
    if not len(y):
        return np.zeros(400,np.float32)
    crop = mask[y.min():y.max()+1, x.min():x.max()+1]
    tile = cv2.resize(crop,(20,20),interpolation=cv2.INTER_AREA)
    v = cv2.GaussianBlur(tile,(3,3),.72).flatten()
    v -= v.mean()
    return v / max(np.linalg.norm(v),1e-7)


@lru_cache(maxsize=1)
def _alphabet():
    try:
        face = ImageFont.truetype(str(Path(os.environ["WINDIR"])/"Fonts"/"msyhbd.ttc"),42)
        chars = np.empty((0xa000-0x4e00,400),np.float32)
        for i in range(len(chars)):
            mask = face.getmask(chr(i+0x4e00),mode="L")
            chars[i] = _vector(np.asarray(mask,dtype=np.float32).reshape(mask.size[::-1])/255)
        return chars
    except (KeyError, OSError, ValueError, MemoryError):
        return None


def _character_count(g):
    if not g or not 1.7 <= g["width"] <= 9.3:
        return 0
    length = round(g["width"])
    return length if abs(g["width"]-length) <= .34 else 0


def read_characters(reading):
    g = reading.get("glyph")
    length = _character_count(g)
    if not length or _alphabet() is None:
        return ""
    return _recognize(g["bits"], g["width"], length)


@lru_cache(maxsize=512)
def _recognize(bits, width, length):
    mask = unpack(dict(bits=bits, width=width))
    return _read_mask(mask, length, .008)


def _read_mask(mask, length, margin):
    alphabet = _alphabet()
    parts = [_vector(x) for x in np.array_split(mask,length,axis=1)]
    scores = np.stack(parts) @ alphabet.T
    two = np.partition(scores,-2,axis=1)[:,-2:]
    if np.min(two[:,1]) < .75 or np.min(two[:,1]-two[:,0]) < margin:
        return ""
    return "".join(chr(int(i)+0x4e00) for i in scores.argmax(axis=1))


def can_verify_characters(reading):
    return bool(reading.get("glyph")) and _alphabet() is not None


def usable(g, name):
    """An empty character cannot count as agreement even if all font scores tie at zero."""
    if not g or not 1 <= len(name) <= 10:
        return False
    try:
        parts = np.array_split(unpack(g),len(name),axis=1)
    except (ValueError,TypeError,KeyError):
        return False
    return all(np.count_nonzero(part > .4) >= 4 for part in parts)


def contradicts(reading, name):
    """Negative evidence only. A near-identical OCR transcript can still be a different word."""
    g = reading.get("glyph")
    if not g or not re.fullmatch(r"[\u4e00-\u9fff]{2,10}", name):
        return False
    if abs(g["width"]-len(name)) > .65:
        return True
    if _alphabet() is None:
        return False
    return _disagrees(g["bits"], g["width"], name)


@lru_cache(maxsize=512)
def _disagrees(bits, width, name):
    alphabet = _alphabet()
    mask = unpack(dict(bits=bits, width=width))
    slices=np.array_split(mask,len(name),axis=1)
    for c,part in zip(name,slices):
        y = np.where(part>.4)[0]
        if len(y) and y.max()-y.min() < .25*part.shape[0]:
            continue
        # Ignore slight bleed from the next character before measuring disagreement.
        costs = []
        for trim in (0,1):
            patch = part[:,trim:part.shape[1]-trim]
            scores = alphabet @ _vector(patch)
            costs.append(scores.max()-scores[ord(c)-0x4e00])
        if min(costs) > .17 and (min(costs)>.30 or scores.max()>.7):
            return True
    return False


def clear_cache():
    """Discard screenshot-derived readings only. The alphabet is a system font."""
    _CACHE.clear()
    _recognize.cache_clear()
    _disagrees.cache_clear()


class Titles:
    """Rank different active items, excluding the query screenshot as its own evidence."""
    def __init__(self, index):
        self.items = {}
        self.sources = {}
        self.glyph_owners = {}
        for row in index.rows:
            template = row.get("title_sample")
            if template and row["item_id"] not in self.items:
                self.items[row["item_id"]] = (row, template, unpack(template))
                self.sources.setdefault(template["sha"], set()).add(row["item_id"])
                self.glyph_owners.setdefault(template["bits"], set()).add(row["item_id"])

    def conflicting_source(self, reading, key):
        """Registered sources and identical shapes can veto, never supply the query's own proof."""
        if not reading:
            return False
        owners = self.sources.get(reading.get("sha"), set())
        bits = (reading.get("glyph") or {}).get("bits")
        return bool(owners - {key}) or len(self.glyph_owners.get(bits, ())) > 1

    def identify(self, reading):
        # Removing the source first would let a nearly identical runner-up
        # appear to be the only independent template for this screenshot.
        if not reading or not reading["glyph"] or len(self.items)<2 or reading["sha"] in self.sources:
            return None
        query = reading["glyph"]
        mask = unpack(query)
        scores = []
        for key, (row, template, target) in self.items.items():
            if abs(query["width"]-template["width"])>.4:
                continue
            overlap = np.minimum(mask,target).sum()/np.maximum(mask,target).sum()
            scores.append((1-float(overlap),key))
        if not scores:
            return None
        scores.sort()
        cost,key = scores[0]
        second = scores[1][0] if len(scores)>1 else 1.
        if cost>.28 or cost>=.50*second:
            return None
        row,template,target = self.items[key]
        length = len(row["name"])
        if abs(query["width"]-length)>.55:
            return None
        parts = np.array_split(np.minimum(mask,target),length,axis=1)
        union = np.array_split(np.maximum(mask,target),length,axis=1)
        if any(a.sum()/max(1.,b.sum())<.66 for a,b in zip(parts,union)):
            return None
        if any(not reading.get(k) or reading[k]!=template[k] for k in ("number","size","category")):
            return None
        return key
