"""Review overlapping museum pages after grouping. Never change source pages or identity."""
from difflib import SequenceMatcher
from io import BytesIO
from itertools import combinations
import re

import cv2
import numpy as np
from PIL import Image

import field_evidence
import ocr_desc
import title_evidence
import title_reread


def _panel(im, page):
    """Locate actual strokes below the Latin heading, including rows missed by OCR.

    Coordinates below are in the 2560 x 1440 museum layout. Resize only the
    bottom strip. No model, item dictionary or other page supplies missing text.
    """
    w, h = im.size
    if not (1280 <= w <= 4096 and abs(w * 9 - h * 16) <= 16):
        return None
    lines = field_evidence.fragments(page, "科普", im.size)
    header = field_evidence.fragments(page, "学名", im.size)
    if not 1 <= len(lines) <= 3 or len(header) != 1:
        return None
    scale = w / 2560
    first = round(lines[0]["box"][1] / scale)
    heading = round(header[0]["box"][1] / scale)
    if not (1210 <= first <= 1275 and 35 <= first-heading <= 65):
        return None
    area = tuple(round(t * scale) for t in (150, 1200, 2390, 1385))
    strip = im.crop(area).convert("RGB").resize((2240, 185), Image.Resampling.BILINEAR)
    pixels = np.asarray(strip)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    # Estimate the local blue background rather than thresholding its gradient.
    ink = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, np.ones((17,17), np.uint8))
    ink[pixels[:,:,0].astype(int) - pixels[:,:,2] > 45] = 0
    ink[:first-1200-7] = 0
    active = np.flatnonzero((ink > 36).sum(axis=1) >= 6)
    runs = np.split(active, np.flatnonzero(np.diff(active) > 6)+1)
    bands = [(int(r[0]), int(r[-1])+1) for r in runs if len(r) >= 4]
    if not len(lines) <= len(bands) <= 3 or len(bands) > len(lines)+1:
        return None
    if any(not 40 <= c-a <= 60 for (a,b),(c,d) in zip(bands,bands[1:])):
        return None
    for (a,b), line in zip(bands, lines):
        _, top, _, bottom = line["box"]
        if abs(top/scale-1200-a)>9 or bottom/scale < 1200+b-8:
            return None
    a,b = bands[-1]
    # The tops of a few strokes can be all that survives the fade. Look for
    # many separated marks at the expected next baseline, not a single cursor.
    if (len(bands)==len(lines)==2 and 110<=a<=121 and b<=156
            and np.percentile(ink[157:164],99)<10):
        marks = ink[165:177] > 10
        if marks.sum() >= 120 and ((marks.any(0).reshape(28,80).sum(1)>4).sum()>=5):
            bands.append((165,177))
            a,b = bands[-1]
    clipped = a >= 141 and b >= 163 and b-a < 32
    missing = len(lines) < len(bands)
    return strip, ink, bands, clipped, missing


def record_tail(im, page):
    """Attach a review hint only. Never change identity evidence or OCR values."""
    panel = _panel(im, page)
    if panel and (panel[3] or panel[4]):
        page["科普末行"] = "截断" if panel[3] else "未读"


def _strip_preview(panel, index):
    a,b = panel[2][index]
    cols = np.flatnonzero((panel[1][a:b] > 10).any(axis=0))
    end = int(cols[-1])+40
    return field_evidence.encode(panel[0].crop((0, a-5, min(2240,end), min(185,b+6))))


def tail_image(page, pages):
    with Image.open(BytesIO(field_evidence.read_bytes(page,pages))) as im:
        panel = _panel(im, page)
        if panel:
            return _strip_preview(panel,-1)


def _same_ink(panel, target, i):
    """Compare an entire visible row, with a local veto for changed glyphs."""
    a,b = panel[2][i]
    c,d = target[2][i]
    partial = panel[3] and i == len(panel[2])-1
    if partial:
        b -= 3  # text fades out at the edge of the scrolling area
    elif abs((b-a)-(d-c)) > 5:
        return False
    if b-a < 9 or b-a > d-c+5:
        return False
    src = panel[1][a:b]
    if np.count_nonzero(src>36) < 90:
        return False
    search = target[1][c-4:c+(b-a)+4]
    scores = cv2.matchTemplate(search, src, cv2.TM_CCORR_NORMED)
    _, peak, _, (_,dy) = cv2.minMaxLoc(scores)
    if peak < .91:
        return False
    other = search[dy:dy+len(src)]
    # Inspect short runs in both directions. A high whole-line score alone
    # can hide a dropped character in a long paragraph.
    for left, right in ((src,other),(other,src)):
        loss = (left>45) & (cv2.dilate(right, np.ones((3,3),np.uint8))<30)
        sums = np.pad(loss.sum(axis=0).cumsum(), (1,0))
        if (sums[36:]-sums[:-36]).max() > 24:
            return False
    return True


def _inserted_marks(initial, proposed):
    edits = SequenceMatcher(None, initial, proposed, autojunk=False).get_opcodes()
    return proposed!=initial and all(
        op=="equal" or op=="insert" and re.fullmatch("[，。！？、；：“”]+",proposed[k:l])
        for op,_,_,k,l in edits)


def compare_scroll(pages, *, punctuation=False):
    """Read-only comparison of two or more positions of one short article.

    The caller checks the current record and source identities. Only compare
    pages with the same first two visible lines and an uncut third line on at
    least one page. A page with a cropped last line is never a text donor for it.
    """
    sources = [(i,p) for i,p in enumerate(pages) if p.get("科普")]
    if not 2 <= len(sources) <= 5:
        return None
    hashes = {p.get("原图摘要") for _,p in sources}
    if not all(hashes) or len(hashes)!=len(sources):
        return None
    views = []
    for i,p in sources:
        if p.get("标签页")!="万象科普" or not p.get("学名"):
            return None
        with Image.open(BytesIO(field_evidence.read_bytes(p,pages))) as im:
            if getattr(im, "is_animated", False):
                return None
            panel = _panel(im,p)
            if not panel or len(panel[2])<2:
                return None
            lines = ["".join(line["raw"].split())
                     for line in field_evidence.fragments(p, "科普", im.size)]
        if (not 2 <= len(lines) <= 3 or any(not 1<=len(s)<=96 for s in lines)
                or "".join(lines)!=p["科普"] or lines[0]==lines[1]
                or len(lines[0]+lines[1]) < 32):
            return None
        views.append((i, panel, lines))
    complete = [v for v in views if len(v[2])==3 and not v[1][3]]
    if not complete:
        return None
    index, target, text = min(complete, key=lambda v:v[1][2][-1][0])
    if (len(set(text)) != 3 or target[2][-1][0]>138
            or max(v[1][2][0][0] for v in views)-target[2][0][0] < 6):
        return None
    rows = []
    for i,(a,b) in enumerate(target[2]):
        variants = {}
        partial = []
        for j,panel,lines in views:
            if i<len(panel[2]) and j!=index:
                shift = panel[2][i][0]-a
                if (abs(shift-(panel[2][0][0]-target[2][0][0]))>5
                        or not _same_ink(panel,target,i)):
                    return None
            if i>=len(lines) or (panel[3] and i==len(panel[2])-1):
                if i!=2:
                    return None
                partial.append(j)
                continue
            if SequenceMatcher(None,text[i],lines[i],autojunk=False).ratio() < .78:
                return None
            variants.setdefault(lines[i],[]).append(j)
        rows.append(dict(image=_strip_preview(target,i), partial=partial,
                         variants=[dict(text=t,pages=ids) for t,ids in variants.items()]))
    if punctuation:
        try:
            reread = _read_page(pages[index], pages, check_gaps=False)
        except (OSError,ValueError):
            raise  # never treat source loss as a missing optional model
        except Exception:
            reread = None
        for line, first, (other,_,_) in zip(rows,text,reread or []):
            variants = line["variants"]
            if _inserted_marks(first,other) and all(v["text"]!=other for v in variants):
                variants.append(dict(text=other, pages=[index], punctuation=True))
    return dict(page=index, rows=rows)


def _ink(rgb):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lo, hi = np.percentile(gray, [5, 90])
    if hi-lo < 35:
        return None
    return np.clip((hi-gray)/(hi-lo), 0, 1).astype(np.float32)


def _gaps(text, ink, width):
    """Fit up to two missing full-width characters. Only internal gaps may be filled."""
    if not re.fullmatch(r"[\u4e00-\u9fff，。、！？“”0-9]{12,72}", text):
        return []
    # Museum body type has a fixed advance at a given canvas width. Reject
    # ambiguous widths, partial edges and rows that do not fit this layout.
    step = width * .01359
    if not 15 <= step <= 44:
        return []
    cols = np.flatnonzero(ink.max(0) > .44)
    if not len(cols):
        return []
    tail = .46 if text.endswith("。") else 0
    extra = (cols[-1]-cols[0]+1)/step + tail - len(text) + .35*sum(c.isdigit() for c in text)
    missing = round(extra)
    if missing not in (1, 2) or abs(extra-missing) > .23:
        return []
    offsets = np.arange(len(text)) - .35*np.cumsum([False]+[c.isdigit() for c in text[:-1]])
    def patch(i, skip):
        left = cols[0]-.48 + step*(offsets[i]+skip)
        return ink[:, max(0, round(left)):round(left+step)]
    # Score known glyphs first. Never use the reference library or item name.
    scores = np.zeros((missing+1, len(text)), dtype=np.float32)
    chars = [i for i,c in enumerate(text) if '\u4e00' <= c <= '\u9fff']
    for i in chars:
        ref = title_reread._primary(text[i])
        for skip in range(missing+1):
            scores[skip, i] = title_evidence._vector(patch(i, skip)) @ ref
    # Punctuation fills far less of a cell. Without this check a gap on
    # either side of a comma scores exactly the same.
    for i,c in enumerate(text):
        if c in "，。、“”":
            for skip in range(missing+1):
                sample = patch(i, skip)
                density = sample.mean() if sample.size else 0
                scores[skip,i] = .5 if .01<density<.19 else 0
    totals = np.pad(scores.cumsum(1), ((0,0),(1,0)))
    def fit(gaps):
        edges = (0, *gaps, len(text))
        return sum(float(totals[k,b]-totals[k,a]) for k,(a,b) in enumerate(zip(edges, edges[1:])))
    fits = sorted(((fit(g),g) for g in combinations(range(2,len(text)-1),missing)), reverse=True)
    if len(fits)<2 or fits[0][0]-fits[1][0] < .10:
        return []
    gaps = fits[0][1]
    aligned = [scores[sum(j<=i for j in gaps),i] for i in chars]
    if len(aligned)<8 or np.median(aligned)<.77 or sum(s<.5 for s in aligned)>2:
        return []
    alphabet = title_evidence._alphabet()
    if alphabet is None:
        return []
    proposed = []
    for skip, pos in enumerate(gaps):
        crop = patch(pos, skip)
        result = title_reread._rank(crop, title_evidence._vector(crop) @ alphabet.T)
        if result["score"] < .69 or result["margin"] < .015:
            return []
        strong = result["votes"]>=2 and result["score"]>=.80 and result["margin"]>=.035
        proposed.append((pos, result["char"], strong))
    return proposed


def _line_read(first, pair, other_lines=()):
    """Accept only the same edit at the same offset in both renderings."""
    (a, ca), (b, cb) = pair
    a, b = "".join(a.split()), "".join(b.split())
    if not (.90 <= ca <= 1 and .90 <= cb <= 1 and a and b) or first in (a,b):
        return first
    def edits(value):
        delta = SequenceMatcher(None, first, value, autojunk=False)
        changes = {(i,j,value[k:l]) for op,i,j,k,l in delta.get_opcodes() if op!="equal"}
        if delta.ratio()<.90 or sum(max(j-i,len(s)) for i,j,s in changes)>3:
            return set()
        return changes
    value=first
    for i,j,s in sorted(edits(a) & edits(b),reverse=True):
        if re.search(r"[0-9A-Za-z]",first[i:j]+s):
            return first
        removed = re.findall(r"[一-鿿]", first[i:j])
        added = re.findall(r"[一-鿿]", s)
        # Never cut a meaningful phrase. A recognizer sometimes doubles
        # the stroke of an adjacent quotation mark as a phantom character.
        if len(removed) != len(added):
            if (len(removed) != 1 or added
                    or not any(q in first[max(i-1,0):j+1] for q in "“”")):
                return first
        elif len(removed)>1:
            return first
        elif removed and first[:i]+s+first[j:] not in other_lines:
            # Two renderings of one image can make the same substitution.
            # Require that exact line in a different page's first pass.
            return first
        value=value[:i]+s+value[j:]
    return value if value.count("“")==value.count("”") else first


def _read_page(page, pages, *, check_gaps=True):
    with Image.open(BytesIO(field_evidence.read_bytes(page, pages))) as im:
        if im.width*im.height>32*1024*1024 or getattr(im,"is_animated",False):
            return None
        lines = field_evidence.fragments(page,"科普",im.size)
        if not 2<=len(lines)<=10:
            return None
        first = ["".join(b["raw"].split()) for b in lines]
        if "".join(first)!=page["科普"]:
            return None
        crops, masks, layout = [], [], []
        last = None
        for line, text in zip(lines, first):
            x,y,r,b = line["box"]
            h = b-y
            if (not 10<=h<=80 or r-x>3600 or not .04 < x/im.width < .09
                    or y<.55*im.height or not text or len(text)>96
                    or last is not None and y<last-.2*h):
                return None
            # A dangling opening quote can leave a closing quote and full stop
            # outside the text detector's box. Keep the original box unchanged.
            pad = 1.65 if text.count("“")>text.count("”") else .9
            rgb = np.asarray(im.crop((x-4,y-2,min(im.width,r+int(h*pad)),b+2)).convert("RGB"))
            ink = _ink(rgb)
            if ink is None:
                return None
            masks.append(ink)
            layout.append(((r-x)/im.width, y/im.width))
            crops.extend((rgb,cv2.cvtColor(((1-ink)*255).astype(np.uint8),cv2.COLOR_GRAY2RGB)))
            last = b
        reader = getattr(ocr_desc.get_ocr(), "text_recognizer", None)
        if not reader:
            return None
        readings,_ = reader(crops)
        if len(readings)!=len(crops):
            return None
        result = []
        for k,initial in enumerate(first):
            others = {"".join(lines[k]["raw"].split()) for other in pages
                      if other is not page and other.get("科普")
                      and len(lines := other.get("字段来源",{}).get("科普",[])) > k}
            text = _line_read(initial,readings[2*k:2*k+2],others)
            result.append((text,_gaps(text,masks[k],im.width) if check_gaps else [],layout[k]))
        return result


def _consensus(readings):
    """Require an unambiguous, line-for-line covering page, in either scroll order."""
    if not 2<=len(readings)<=5 or not all(readings):
        return None
    longest = max(readings,key=len)
    if len(longest)<2:
        return None
    supported = set()
    confirmed = set()
    for i,line in enumerate(longest):
        peers = [p[i] for p in readings if len(p)>i]
        if len(peers)<2:
            continue
        text,gaps,_ = line
        for pos,word,strong in gaps:
            if all(t==text and any((a,b)==(pos,word) for a,b,_ in g) for t,g,_ in peers):
                if any(ok for _,g,_ in peers for a,b,ok in g if (a,b)==(pos,word)):
                    supported.add(word)
                    confirmed.add((i,pos,word))
    def render(i, line):
        text,gaps,_ = line
        for pos,word,strong in reversed(gaps):
            if (i,pos,word) not in confirmed and not (strong and word in supported):
                continue
            text=text[:pos]+word+text[pos:]
        return text
    output = [render(i,line) for i,line in enumerate(longest)]
    for page in readings:
        n = len(page)
        part = [render(i,line) for i,line in enumerate(page)]
        if n<2 or sum(map(len,part))<32 or part!=output[:n] or len(set(part))<2:
            return None
        if any(output[j:j+n]==part for j in range(1,len(output)-n+1)):
            return None
        for k,(_,_,(width,y)) in enumerate(page):
            w0,y0 = longest[k][2]
            if abs(width-w0)>.018 or abs((y-page[0][2][1])-(y0-longest[0][2][1]))>.008:
                return None
    return output


def missing_character(first, pair):
    """A single, unambiguous insertion. A proposal is not a correction."""
    if len(pair) != 2 or not 8 <= len(first) <= 96:
        return None
    (a, ca), (b, cb) = pair
    a, b = "".join(a.split()), "".join(b.split())
    if a != b or not (.90 <= ca <= 1 and .90 <= cb <= 1) or len(a) != len(first)+1:
        return None
    matches = [i for i, char in enumerate(a) if "一" <= char <= "鿿" and a[:i]+a[i+1:] == first]
    if len(matches) == 1 and 0 < matches[0] < len(first):
        return matches[0], a[matches[0]]


def extra_reading(image, reading):
    """Look for a dropped character on a temporary page. Never edit OCR or the batch."""
    lines = [line for line in reading.get("_lines", []) if isinstance(line, dict) and line.get("field") == "科普"]
    if not 1 <= len(lines) <= 10:
        return None
    initial = ["".join(line["text"].split()) for line in lines]
    if "".join(initial) != reading["科普"]:
        return None
    crops = []
    for line, text in zip(lines, initial):
        x, y, r, h = [round(line[k]) for k in ("left", "top", "right", "h")]
        if not (0 <= x < r <= image.width and r-x <= 4000 and 10 <= h <= 96
                and .55*image.height <= y <= image.height-h and 0 < len(text) <= 96):
            return None
        # Vary height as well as width. The third crop can veto the other two.
        for horizontal, vertical in ((1/3, .10), (.45, .20), (.50, .10)):
            dx, dy = round(horizontal*h), round(vertical*h)
            box = (max(0,x-dx), max(0,y-dy), min(image.width,r+dx), min(image.height,y+h+dy))
            crops.append(np.asarray(image.crop(box))[:,:,::-1].copy())
    results, _ = ocr_desc.get_ocr().text_recognizer(crops)
    if len(results) != len(crops):
        return None
    additions, offset = [], 0
    for i, text in enumerate(initial):
        votes = results[3*i:3*i+3]
        if len({t for t, _ in votes}) != 1 or not all(.85 <= c <= 1 for _, c in votes):
            offset += len(text)
            continue
        addition = missing_character(text, sorted(votes, key=lambda r: r[1], reverse=True)[:2])
        if addition:
            at, char = addition
            additions.append(dict(at=offset+at, char=char))
        offset += len(text)
    if len(additions) == 1:
        return additions[0]


def inspect(row):
    """All reads must come from current, digest-verified originals. Preserve all vetoes."""
    seams = row.get("科普接缝")
    if (not seams or row.get("科普复核") or row.get("处理错误")
            or any(s["状态"] not in ("重复页","未连接") for s in seams)):
        return None
    pages = row.get("证据页") or []
    indices = [i for i,p in enumerate(pages) if p.get("科普")]
    if not 2<=len(indices)<=5 or len(seams)!=len(indices)-1:
        return None
    sources = [pages[i] for i in indices]
    identity = ("类别","编号","名称","尺寸","游戏","game","版本","version","变体","variant")
    if (not all(sources[0].get(k) for k in ("类别","编号","名称"))
            or any(p.get(k)!=sources[0].get(k) for p in sources for k in identity)
            or len({"".join(p["学名"].split()) for p in sources if p.get("学名")})>1):
        return None
    if (any(p.get("标签页")!="万象科普" or not p.get("原图摘要") or p.get("处理错误")
            or p.get("身份字段已修订") for p in sources)
            or len({p["原图摘要"] for p in sources})!=len(indices)):
        return None
    try:
        readings = [_read_page(p,pages) for p in sources]
        result = _consensus(readings)
    except Exception:
        # Optional OCR or font backends may be unavailable. Keep both raw
        # segments and the existing manual review prompt on any failure.
        return None
    if not result:
        return None
    text = "".join(result)
    if text==row.get("科普"):
        return None
    return {"初读":row["科普"],"读数":text,"来源":[{"页":i,"行数":len(lines)}
            for i,lines in zip(indices,readings)],"行":result}


def prefill(groups):
    for row in groups:
        reading = inspect(row)
        if reading:
            row.update(科普复核=reading,科普=reading["读数"],描述=reading["读数"])
