"""Read suspicious museum titles from pixels only. Never establish item identity."""
from functools import lru_cache
from itertools import combinations
import os
from pathlib import Path
import re

import cv2
import numpy as np
from PIL import ImageFont

import title_evidence as te

FONTS = ("msyhbd.ttc", "simhei.ttf", "msyh.ttc")
METHOD = "OCR 字形复读"


@lru_cache(maxsize=4)
def _face(font, size):
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / font), size)


def _mask(font, size, char):
    glyph = _face(font, size).getmask(char, mode="L")
    return np.asarray(glyph, np.float32).reshape(glyph.size[::-1]) / 255


@lru_cache(maxsize=1024)
def _primary(char):
    return te._vector(_mask(FONTS[0], 42, char))


def _feature(mask):
    y, x = np.where(mask > .4)
    if not len(x):
        return np.zeros((36, 36), np.float32)
    crop = mask[y.min():y.max()+1, x.min():x.max()+1]
    tile = cv2.resize(crop, (36, 36), interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(tile, (5, 5), 1)
    return (a - a.mean()) / (a.std() + .00001)


@lru_cache(maxsize=3072)
def _template(font, char):
    # A missing glyph can render as a perfectly sharp rectangle. Compare
    # against each face's own placeholder before normalizing away its size.
    for face in ((font, "Dengb.ttf") if font == "simhei.ttf" else (font,)):
        try:
            mask = _mask(face, 54, char)
            if mask.any() and not np.array_equal(mask, _placeholder(face)):
                return _feature(mask)
        except OSError:
            if face == font:
                raise
    return np.zeros((36, 36), np.float32)


@lru_cache(maxsize=8)
def _placeholder(font):
    return _mask(font, 54, chr(0x10ffff))


def _rank(mask, scores):
    """Rerank the 24 closest CJK shapes. Permit one pixel's drift per 9x9 block."""
    indices = np.argpartition(-scores, 23)[:24]
    chars = [chr(0x4e00 + int(i)) for i in indices]
    refs = np.stack([_template(f, c) for f in FONTS for c in chars])
    base = _feature(mask)
    shifts = [(0, 0), (0, 1), (0, -1), (-1, 0), (1, 0)]
    field = np.stack([refs * np.roll(base, shift, (0, 1)) for shift in shifts])
    blocks = field.reshape(5, len(refs), 4, 9, 4, 9).mean((3, 5))
    blocks[1:] -= .055
    results = blocks.max(0).reshape(len(FONTS), len(chars), 4, 4).mean((2, 3))
    mean = results.mean(0)
    first, second = np.argsort(-mean)[:2]
    supported = (results.argmax(1) == first) & (results[:, first] > 0)
    return dict(char=chars[first], score=float(mean[first]), margin=float(mean[first]-mean[second]),
                votes=int(supported.sum()))


def _split(mask, n):
    # Cut at the nearest low-ink column, without letting a wide gap eat a cell.
    step = mask.shape[1] / n
    edges = []
    for i in range(1, n):
        k = round(i*step)
        radius = max(1, round(.11*step))
        edges.append(min(range(k-radius, k+radius+1),
                         key=lambda j: mask[:, j-1:j+1].sum() + .28*abs(k-j)))
    return np.split(mask, edges, axis=1)


def _select(prior, cells, scores):
    """Accept at most two changed cells and only one possible alignment."""
    word = "".join(c["char"] for c in cells)
    if (word == prior or not 0 <= len(word)-len(prior) <= 2
            or any(c["score"] < .65 for c in cells)):
        return None
    def aligned(pos):
        # Do not drop a well-supported original just because two local fits tie.
        chars = list(word)
        for ch, j in zip(prior, pos):
            support = scores[j, ord(ch)-0x4e00]
            if cells[j]["margin"] < .02 and support >= .80 and support == scores[j].max():
                chars[j] = ch
        return sum(ch != chars[j] for ch, j in zip(prior, pos)), pos, "".join(chars)

    alignments = sorted(aligned(pos) for pos in combinations(range(len(word)), len(prior)))
    errors, best, word = alignments[0]
    missing = len(word) - len(prior)
    if (errors > 1 or errors + missing > 2
            or (len(alignments) > 1 and errors == alignments[1][0])):
        return None
    changes = []
    before = dict(zip(best, prior))
    for j, c in enumerate(cells):
        old = before.get(j, "")
        if old == word[j]:
            continue
        s, gap, votes = c["score"], c["margin"], c["votes"]
        if old:
            # A substitution needs both a weak original and a clear alternative.
            deficit = scores[j].max() - scores[j, ord(old)-0x4e00]
            accept = deficit >= .14 and votes == 3 and s >= .80 and gap >= (.10 if missing else .025)
        elif missing == 2:
            accept = s >= .80 and votes == 3 and gap >= .035
        else:
            accept = (s >= .80 and gap >= .02 and votes >= 2) or (s >= .70 and gap >= .08 and votes == 3)
        if not accept:
            return None
        changes.append(dict(position=j+1, old=old, char=c["char"], score=round(s, 4),
                            margin=round(gap, 4), votes=votes))
    return dict(读数=word, 字位=changes) if changes else None


def _region(im, page):
    region = te.title_region(im)
    if region is None:
        return None
    fields = page.get("字段来源") or {}
    lines, numbers = fields.get("名称", []), fields.get("编号", [])
    if len(lines) != 1 or len(numbers) != 1:
        return region
    # A window bar can push the number into the fixed band. Only use a second
    # box if the detected number and title occupy two distinct, ordered rows.
    x, y, u, v = lines[0]["box"]
    l, t, r, b = numbers[0]["box"]
    left, top, right, bottom = region[2]
    if not (l <= (left+right)/2 < r and t <= (top+bottom)/2 < b <= y
            and x < r and u > l and v-y > b-t and v <= im.height*.22 and u < im.width*.32):
        return region
    pad = max(2, round(.1*(v-y)))
    x, y = max(x-pad, 0), max(y-pad, 0)
    a = np.asarray(im.crop((x, y, u+pad, v+pad)).convert("RGB")).min(2)
    yy, xx = np.where(a >= 150)
    if not len(xx):
        return None
    x0, y0, x1, y1 = int(xx.min()), int(yy.min()), int(xx.max()+1), int(yy.max()+1)
    mask = np.clip((a[y0:y1, x0:x1].astype(np.float32)-125)/100, 0, 1)
    if not .06 < mask.mean() < .85:
        return None
    return mask, mask.shape[1]/mask.shape[0], [x+x0, y+y0, x+x1, y+y1]


def _blank_hint(mask, ratio, cells, alphabet):
    """Require the compact and full-size readings to agree. One hint alone stays a suggestion."""
    if len(cells) != 2 or any(c["votes"] != 3 or c["score"] < .84 or c["margin"] < .02 for c in cells):
        return None
    compact = te.unpack(te._pack_glyph(mask, ratio))
    scores = np.stack([te._vector(part) for part in np.array_split(compact, 2, axis=1)]) @ alphabet.T
    top = np.partition(scores, -2, axis=1)[:, -2:]
    if np.min(top[:, 1]) < .86 or np.min(top[:, 1]-top[:, 0]) < .03:
        return None
    word = "".join(c["char"] for c in cells)
    if word != "".join(chr(0x4e00+int(i)) for i in scores.argmax(axis=1)):
        return None
    changes = [dict(position=i+1, old="", char=c["char"], score=round(c["score"], 4),
                    margin=round(c["margin"], 4), votes=c["votes"]) for i,c in enumerate(cells)]
    return dict(读数=word, 字位=changes, 仅供对照=True)


def _read(im, page):
    prior = page["名称"]
    if prior == "未命名" + page["编号"]:
        prior = ""
    elif not re.fullmatch(r"[\u4e00-\u9fff]{1,9}", prior):
        return None
    region = _region(im, page)
    if region is None:
        return None
    mask, ratio, box = region
    width = ratio / 1.05
    n = round(width)
    if (not 2 <= n <= 9 or abs(n-width) > .25 or not 0 <= n-len(prior) <= 2
            or mask.shape[0] < 18 or mask.shape[1] < n*14):
        return None
    parts = _split(mask, n)
    vectors = np.stack([te._vector(p) for p in parts])
    if n == len(prior) and all(v @ _primary(c) >= .70 for c, v in zip(prior, vectors)):
        return None
    alphabet = te._alphabet()
    if alphabet is None:
        return None
    scores = vectors @ alphabet.T
    cells = [_rank(p, s) for p, s in zip(parts, scores)]
    result = _select(prior, cells, scores)
    if not result and not prior:
        result = _blank_hint(mask, ratio, cells, alphabet)
    if result:
        result.update(初读=page["名称"], box=box)
    return result


def inspect(im, page):
    """Fail closed on missing fonts, weak layout or malformed pixels."""
    if (page.get("版式") != "万象馆图鉴" or page.get("名称来源") != "OCR"
            or not page.get("名称") or page.get("处理错误") or page.get("身份字段已修订")
            or not re.fullmatch(r"[0-9]{3}", page.get("编号") or "")
            or not page.get("类别") or not page.get("尺寸") or not page.get("原图摘要")):
        return None
    try:
        return _read(im, page)
    except (KeyError, OSError, ValueError, MemoryError, cv2.error):
        return None


def prefill(groups, other_names=()):
    """Run only after page joining. Never use a second reading as a join key."""
    from collections import Counter
    reserved = set(other_names)
    occupied = reserved | {r.get("名称") for r in groups}
    targets = Counter()
    eligible = []
    for row in groups:
        pages = row.get("证据页") or [row]
        readings = [p.get("字形复读") for p in pages]
        if not any(readings):
            continue
        for target in {r["读数"] for r in readings if r}:
            targets[target] += 1
        if row.get("名称") in reserved or any(p.get("首次获得文案") for p in pages):
            continue
        if any(not r or r.get("仅供对照") or r["初读"] != row.get("名称") for r in readings):
            continue
        words = {r["读数"] for r in readings}
        if len(words) != 1:
            continue
        word = words.pop()
        if any(any(t in f for t in ("冲突", "版本", "变体", "身份", "类别", "拆分"))
               for f in row.get("疑点", [])):
            continue
        if any(p.get("名称来源") != "OCR" or p.get("身份字段已修订") for p in pages):
            continue
        eligible.append((row, word))
    for row, word in eligible:
        if targets[word] == 1 and word not in occupied:
            row.update(名称=word, 名称来源=METHOD)
    _review_prefill(groups, reserved)


def _review_prefill(groups, reserved):
    """A second pass for review text only. Keep original pages, IDs and warnings.

    Grouping and capture matching are already final. Re-read text remains
    ineligible for identity matching, including after a manual correction.
    """
    from collections import defaultdict
    occupied=set(reserved)|{r.get("名称") for r in groups}
    proposed=defaultdict(list)
    by_number=defaultdict(list)
    for row in groups:
        by_number[row.get("编号")].append(row)
        for page in row.get("证据页") or [row]:
            hint=page.get("字形复读")
            if isinstance(hint,dict) and isinstance(hint.get("读数"),str):
                proposed[hint["读数"]].append(row)

    def trusted(page):
        return (page.get("版式")=="万象馆图鉴" and page.get("名称来源")=="OCR"
                and not any(page.get(key) for key in ("首次获得文案","处理错误","身份字段已修订"))
                and bool(re.fullmatch(r"[0-9a-f]{64}",page.get("原图摘要") or "")))

    def blank(hint,word):
        cells=hint.get("字位") or []
        return (len(word)==2 and len(cells)==2 and
                all(isinstance(c,dict) and c.get("char")==word[i] and c.get("position")==i+1
                    and c.get("old")=="" and c.get("votes")==3 and c.get("score",0)>=.84
                    and c.get("margin",0)>=.02 for i,c in enumerate(cells)))

    def propose(rows,target):
        head=rows[0]
        name,number=head.get("名称"),head.get("编号")
        category,size=head.get("类别"),head.get("尺寸")
        if (not name or name in reserved or target in occupied or not category or not size
                or not re.fullmatch(r"[一-鿿]{2,9}",target) or not re.fullmatch("[0-9]{3}",number or "")):
            return
        pages=[p for r in rows for p in (r.get("证据页") or [r])]
        if len(pages)>8 or len({p.get("原图摘要") for p in pages})!=len(pages):
            return
        for key,other in (("游戏","game"),("版本","version"),("变体","variant")):
            values=[(p.get(key) or "",p.get(other) or "") for p in rows+pages]
            if any(a and b and a!=b for a,b in values) or len({a or b for a,b in values})!=1:
                return
        for p in rows+pages:
            if not trusted(p) or (p.get("名称"),p.get("编号"),p.get("类别"),p.get("尺寸"))!=(name,number,category,size):
                return
        hints=[p.get("字形复读") for p in pages]
        if any(not isinstance(h,dict) or h.get("初读")!=name or h.get("读数")!=target for h in hints):
            return
        if any(p.get("标签页") not in ("基础信息","万象科普") for p in pages):
            return
        ids={id(r) for r in rows}
        others=[r for r in by_number[number] if id(r) not in ids]
        # A repeated number alone supplies no evidence. A competing row with
        # the same size or incomplete distinguishing information blocks prefill.
        if any(not x.get("尺寸") or x.get("尺寸")==size or x.get("名称")==name
               or x.get("类别")!=category for x in others):
            return
        tabs={p["标签页"] for p in pages}
        latin={p.get("学名") for p in pages if p.get("学名")}
        flags={f for r in rows+pages for f in r.get("疑点",[])}
        if name=="未命名"+number:
            if flags-{"身份待确认","仅识别到活动标签，请对照原图核实名称"} or not all(blank(h,target) for h in hints):
                return
            if len(rows)==len(pages)==1 and not others and not hints[0].get("仅供对照"):
                return "双字标题核对"
            if (len(rows)==len(pages)>=3 and len(tabs)==2 and len(latin)==1
                    and sum(bool(p.get("学名")) for p in pages)>=2):
                return "多页标题一致"
            return
        if (len(rows)==1 and len(tabs)==2 and len(latin)==1 and others
                and flags=={"同编号名称冲突"} and len(target)==len(name)+1 and target.startswith(name)
                and all(len(h.get("字位",[]))==1 and not h.get("仅供对照") and
                        h["字位"][0].get("char")==target[-1] and h["字位"][0].get("old")==""
                        and h["字位"][0].get("position")==len(target)
                        for h in hints)):
            return "基础和科普页末字一致"

    pending=[]
    for target,items in proposed.items():
        rows=list({id(row):row for row in items}.values())
        evidence=propose(rows,target)
        if evidence:
            pending.append((rows,target,evidence))
    for rows,target,evidence in pending:
        for row in rows:
            row.update(预填前名称=row["名称"],名称=target,名称来源=METHOD,名称复核依据=evidence)
