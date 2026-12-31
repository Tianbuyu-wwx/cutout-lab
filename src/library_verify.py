"""Recheck museum evidence without admitting any match to the data or the library."""
from __future__ import annotations

from collections import defaultdict
import cv2

import numpy as np

import image_features
import library_match as lm
import title_evidence
import library_recheck

NUMBER_FLAG = "同编号名称冲突"
TEXT_FLAG = "科普接缝待核"
MUSEUM = "万象馆图鉴"
IDENTITY = ("名称", "编号", "尺寸", "类别", "学名", "版式", "version")


def _block(result, reason, status="insufficient"):
    return {**result, "status":status, "reason":reason}


def _same_range(a,b):
    try:
        return bool(a and b) and list(map(float,a.split("-"))) == list(map(float,b.split("-")))
    except (AttributeError,ValueError):
        return False


def _disagreement(row, header):
    return bool((header["number"] and row.get("编号") and header["number"] != row["编号"])
                or (header["category"] and row.get("类别") and header["category"] != row["类别"])
                or (header["size"] and row.get("尺寸") and not _same_range(header["size"],row["尺寸"])))


def _complete(row, header):
    return all(row.get(k) for k in ("编号","类别","尺寸")) and all(
        header.get(k) for k in ("category","size","number")) and not _disagreement(row,header)


def _edit_neighbour(a,b):
    """Including insertions/deletions: a missing final rare character is a common failure."""
    if not a or not b or a==b or abs(len(a)-len(b))>1:
        return False
    if len(a)==len(b):
        return sum(x!=y for x,y in zip(a,b)) == 1
    a,b=sorted((a,b),key=len)
    return any(b[:k]+b[k+1:]==a for k in range(len(b)))


def _strong_shape(feature,index,item_id,margin=.55):
    """Spatial comparison must independently put the colour winner far ahead."""
    _,patch=image_features.unpack(feature)
    distances={}
    for row,ref in zip(index.rows,index.patches):
        shape,texture=lm._compare(patch,ref)
        d=1-shape+2*texture
        key=row["item_id"]
        distances[key]=min(d,distances.get(key,3.))
    other=min((d for k,d in distances.items() if k!=item_id), default=0.)
    return distances.get(item_id,3.) < margin*other


def _pose(feature, target):
    """Small rotations and one-cell shifts, keeping at least 97% of the subject."""
    rgba = image_features.unpack(feature)[1].copy()
    rgba[:,:,:3] *= rgba[:,:,3:]
    area = rgba[:,:,3].sum()
    best = (3.,0.,1.)
    for angle in (-30,-20,-10,0,10,20,30):
        matrix = cv2.getRotationMatrix2D((7.5,7.5),angle,1.)
        for dx in (-1,0,1):
            for dy in (-1,0,1):
                transform = matrix.copy()
                transform[:,2] += [dx,dy]
                move = cv2.warpAffine(rgba,transform,(16,16))
                if move[:,:,3].sum()<.97*area:
                    continue
                move[:,:,:3] /= np.maximum(move[:,:,3:],1.e-6)
                shape,texture = lm._compare(move,target)
                best = min(best,(1-shape+2*texture,shape,texture))
    return best


class Verifier:
    def __init__(self, records, index, icon, extract=None):
        self.index=index
        self.icon=icon
        self.extract=extract or image_features.extract
        self.originals=title_evidence.Originals(records)
        self.titles=title_evidence.Titles(index)
        self.by_item={r["item_id"]:r for r in index.rows}
        self.number_groups=defaultdict(list)
        for r in records:
            if r.get("版式")==MUSEUM:
                self.number_groups[(r.get("类别"),r.get("编号"))].append(r)

    def _different_ranges(self, row):
        others=[r for r in self.number_groups[(row.get("类别"),row.get("编号"))]
                if r.get("名称")!=row.get("名称")]
        return bool(others) and all(p.get("尺寸") and not _same_range(p["尺寸"],row.get("尺寸"))
                                    for other in others for p in other.get("证据页") or [other])

    def _shared(self, feature, result):
        if len(self.index.digest_owners.get(feature["digest"],()))>1:
            return True
        if not result["candidates"]:
            return False
        best=result["candidates"][0]
        sample=next(r for r in self.index.rows if r.get("sample_id")==best["sample_id"])
        if len(self.index.digest_owners[sample["feature"]["digest"]])>1:
            return True
        return len(result["candidates"])>1 and result["candidates"][1]["distance"]<=1e-8

    def _geometry(self, row, ft, result, key, corroborated):
        """Alternative to hard colour bins only for verified, strongly separated spatial twins."""
        if len(result["candidates"])<2 or result["ratio"] is None or self._shared(ft,result):
            return False
        top=result["candidates"][0]
        if top["item_id"]!=key or not (top["distance"]<=.4 and result["ratio"]<.7):
            return False
        best=next(r for r in self.index.rows if r["sample_id"]==top["sample_id"])
        if best["feature"]["issues"] or lm._conflicts(row,best) or best.get("version") or row.get("version"):
            return False
        if top["shape"]>=.88 and top["texture"]<=.065 and _strong_shape(ft,self.index,key):
            return "空间轮廓与配色"
        if (top["shape"]>=.74 and top["texture"]<=.06 and top["distance"]<=.16
                and result["ratio"]<.60 and _strong_shape(ft,self.index,key,.65)):
            return "空间纹理与轮廓"
        if (corroborated and top["shape"]>=.90 and top["texture"]<=.05
                and top["distance"]<=.25 and result["ratio"]<.65 and _strong_shape(ft,self.index,key,.80)):
            return "字形与空间配色"
        if (top["distance"]<=.09 and result["ratio"]<.30 and top["shape"]<lm.MIN_SHAPE):
            cost,shape,texture = _pose(ft,image_features.unpack(best["feature"])[1])
            if shape>=.65 and texture<=.065 and cost<=.43 and (
                    corroborated or _strong_shape(ft,self.index,key,.85)):
                return "小角度姿态复核"
        return False

    def _support(self, row, ft, key, glyph, completed):
        # Use all of the ordinary vetoes independently on each page. A template may
        # substitute for a missing title only after separate checks on the raw screenshot.
        evidence={**row, "疑点":[]}
        if completed and not glyph:
            return None
        result=lm.match(ft,self.index,evidence,verified_title=self.by_item[key]["name"] if completed else "")
        if not result["candidates"] or result["candidates"][0]["item_id"]!=key:
            return None
        if result["status"]=="candidate":
            return result,"图标"
        kind=self._geometry(row,ft,result,key,glyph)
        if kind:
            return result,kind
        return None

    def _primary_only(self, row, ft, result, key):
        """A secondary size disagreement is never a supporting vote."""
        pages=row.get("证据页")
        if (not isinstance(pages,list) or len(pages)!=2 or not all(isinstance(p,dict) for p in pages)
                or row.get("名称来源")!="OCR" or result.get("status")!="insufficient"
                or not result.get("candidates") or result["candidates"][0]["item_id"]!=key):
            return result
        primary=[p for p in pages if p.get("id")==row.get("id")]
        if len(primary)!=1 or not row.get("id") or any(
                primary[0].get(k)!=row.get(k) for k in ("尺寸","原图摘要","源文件","图标","原始标题")):
            return result
        if {p.get("标签页") for p in pages}!={"基础信息","万象科普"}:
            return result
        sizes=[p.get("尺寸") for p in pages]
        if not all(isinstance(v,str) and v for v in sizes) or _same_range(*sizes):
            return result
        if row.get("字段冲突")!={"尺寸":[{"值":v,"页":[i]} for i,v in enumerate(sizes)]}:
            return result
        seen=set()
        title=lm._text(row["名称"])
        for p in pages:
            if (not p.get("id") or p.get("疑点") or p.get("处理错误") or p.get("身份字段已修订")
                    or p.get("name_suspect") or lm._text(p.get("原始标题"))!=title
                    or any(p.get(k)!=row.get(k) for k in ("名称","编号","类别","版式","名称来源","version","版本","变体","游戏"))):
                return result
            h=self.originals.inspect(p)
            if (not h or not _complete(p,h) or not h.get("sha") or h["sha"]!=p.get("原图摘要")
                    or h["sha"] in seen or lm._text(h["title"])!=title or
                    (h["glyph"] and not title_evidence.usable(h["glyph"],title))):
                return result
            if self.titles.conflicting_source(h, key):
                return _block(result, "标题样本归属有冲突，请另查原图", "ambiguous")
            seen.add(h["sha"])
            glyph=self.titles.identify(h)
            if (glyph and glyph!=key) or (not glyph and title_evidence.contradicts(h,title)):
                return result
        # Require the ordinary direct match first. No voting, fallback or runner-up promotion.
        single={**row,"疑点":[],"字段冲突":{},"证据页":[]}
        direct=lm.match(ft,self.index,single)
        if direct["status"]!="candidate" or direct["candidates"][0]["item_id"]!=key:
            return result
        checked=self.verify(single,ft,direct)
        if checked["status"]=="candidate":
            return {**checked,"issues":["主副页尺寸不同，仅按主图推荐，请核对版本"],
                    "reason":"主图独立复核通过，尺寸冲突待人工核对","primary_only":True}
        return checked

    def verify(self, row, ft, original_result, edited=False):
        if lm.has_collection(row):
            return (_block(original_result, "个人纪录不参与推荐")
                    if original_result["status"] == "candidate" else original_result)
        if lm.has_reread(row):
            if original_result["status"] == "candidate":
                return _block(original_result, "字形复读仅供校对，请按原图确认身份")
            checked = original_result
        else:
            checked = self._standard(row, ft, original_result, edited)
        if (checked["status"] not in ("unknown", "insufficient")
                or original_result["status"] not in ("unknown", "insufficient", "candidate")
                or row.get("版式") != MUSEUM or edited
                or row.get("名称来源") not in ("OCR", "OCR 字形复读", "OCR 字库补全")
                or row.get("身份字段已修订") or row.get("处理错误") or row.get("name_suspect")
                or row.get("字段冲突") or row.get("version") or row.get("版本") or row.get("变体")
                or not row.get("原图摘要") or ft["issues"] or len(checked["candidates"]) < 2):
            return checked
        return self._recheck(row, ft, checked) or checked

    def _recheck(self, row, ft, result):
        # Ambiguous, conflicting or poor images never enter this path. A weak
        # histogram may only be replaced by a separate full-index spatial ranking.
        flags = set(row.get("疑点") or [])
        # For a two-character heading the generic detector can discard the
        # single remaining glyph. Both a raw and a packed read must now agree.
        short = (flags == {"身份待确认"} and row.get("名称来源") == "OCR 字形复读"
                 and not row.get("原始标题") and row.get("标签页") == "基础信息"
                 and not row.get("证据页") and row.get("名称复核依据") == "双字标题核对"
                 and row.get("预填前名称") == "未命名" + str(row.get("编号", "")))
        if not short and flags - {NUMBER_FLAG, TEXT_FLAG, "科普重复页待核"}:
            return None
        name = row.get("名称")
        owners = self.index.name_owners.get(lm._text(name), set())
        if len(owners) != 1:
            return None
        key = next(iter(owners))
        item = self.by_item[key]
        if (item["name"] != name or item.get("version") or lm._conflicts(row, item)
                or not all(row.get(k) for k in ("编号", "尺寸", "类别"))):
            return None
        alternate = result["status"] == "unknown"
        top = result["candidates"][0]
        if not alternate and (top["item_id"] != key or result["ratio"] is None
                              or result["ratio"] >= lm.MAX_RATIO or top["distance"] > lm.MAX_DISTANCE):
            return None
        if (alternate and self.index.digest_owners.get(ft["digest"])) or self._shared(ft, result):
            return None
        full = (row["编号"] == item.get("number") and row["类别"] == item.get("category")
                and _same_range(row["尺寸"], item.get("size")))
        if short and (not full or len(name) != 2 or alternate or not _strong_shape(ft, self.index, key)
                      or len(self.number_groups[(row["类别"], row["编号"])]) != 1):
            return None
        if not full and (not alternate or row["名称来源"] != "OCR" or lm.has_reread(row)):
            return None
        spatial = library_recheck.spatial(ft, self.index, alternate=alternate)
        if not spatial or spatial[0]["item_id"] != key:
            return None
        _, candidates, ratio = spatial
        # Different species sometimes share both the number and the size.
        same_fields = any(
            other["item_id"] != key and other.get("number") == row["编号"]
            and other.get("category") == row["类别"] and _same_range(other.get("size"), row["尺寸"])
            for other in self.index.rows)
        require_latin = same_fields or (NUMBER_FLAG in flags and not self._different_ranges(row))
        if require_latin:
            latin = item.get("latin")
            if (not full or not latin or latin != row.get("学名") or row.get("学名初读")
                    or {r["item_id"] for r in self.index.rows if lm._text(r.get("latin")) == lm._text(latin)} != {key}):
                return None
        pages = row.get("证据页") or [row]
        if not isinstance(pages, list) or any(not isinstance(p, dict) for p in pages):
            return None
        main = [p for p in pages if p.get("id") == row.get("id")]
        if len(main) != 1 or any(row.get(k) != main[0].get(k) for k in (
                "源文件", "图标", "原图摘要", "原始标题", "源文件路径")):
            return None
        seen = set()
        readings = set()
        latin_ok = False
        for page in pages:
            if (page.get("身份字段已修订") or page.get("处理错误") or page.get("name_suspect")
                    or page.get("字段冲突") or page.get("首次获得文案")
                    or (page is not row and page.get("疑点"))
                    or page.get("标签页") not in ("基础信息", "万象科普")
                    or page.get("名称来源") not in ("OCR", "OCR 字形复读", "OCR 字库补全")
                    or any(page.get(k) != row.get(k) for k in ("版式", "编号", "类别", "尺寸", "游戏",
                                                               "version", "版本", "变体"))):
                return None
            h = self.originals.inspect(page)
            if (not h or not _complete(page, h) or h.get("sha") in seen
                    or not h.get("sha") or h["sha"] != page.get("原图摘要")
                    or self.titles.conflicting_source(h, key) or self.titles.identify(h) not in (None, key)
                    or (page.get("学名") and item.get("latin") and lm._conflicts(page, item))
                    or not title_evidence.usable(h["glyph"], name) or title_evidence.contradicts(h, name)):
                return None
            template = item.get("title_sample")
            if template and (template["sha"] == h["sha"] or not title_evidence.same_print(h["glyph"], template)):
                return None
            seen.add(h["sha"])
            read_latin = require_latin and page["标签页"] == "万象科普"
            text = library_recheck.original(self.originals, page, h, read_latin)
            if not text or text.name != name:
                return None
            if short and (len(text.visible) != 1 or title_evidence.read_characters(h) != name):
                return None
            if read_latin:
                if text.latin != latin or page.get("学名") != latin:
                    return None
                latin_ok = True
            if (h["title"] != page.get("原始标题") or (h["title"] and h["title"] != text.visible)
                    or page.get("名称") not in (name, text.visible)
                    or (text.visible != name and lm._text(text.visible) in self.index.name_owners)):
                return None
            if text.visible != name and not full:
                return None
            readings.add(text.visible)
        if len(readings) != 1 or (require_latin and not latin_ok):
            return None
        visible = readings.pop()
        proof = ["原图逐字核对为「" + name + "」", "按轮廓和局部纹理排序"]
        if full:
            proof.append("编号、类别和尺寸")
        if latin_ok:
            proof.append("科普页学名")
        if visible != name:
            proof.append("OCR 字表缺一字，常规识别只读到「" + visible + "」")
        if flags:
            proof.append("仍有疑点")
        return dict(status="candidate", reason="、".join(proof) + "。请核对原图后再决定",
                    issues=sorted(flags), proof=" / ".join(proof), reread=name,
                    candidates=candidates, ratio=ratio, spatial_check=True)

    def _standard(self, row, ft, original_result, edited=False):
        if row.get("版式")!=MUSEUM or not self.index.rows:
            return original_result
        result=original_result
        if edited or row.get("身份字段已修订") or row.get("处理错误") or row.get("name_suspect"):
            return _block(result,"身份字段已修订或存在疑点，请核实") if result["status"]=="candidate" else result
        title=lm._text(row.get("名称"))
        ids=self.index.name_owners.get(title,set())
        completed=row.get("名称来源")=="OCR 字库补全"
        if len(ids)!=1 or not (lm._title(row) or completed) or ft["issues"]:
            return result
        key=next(iter(ids))
        item=self.by_item[key]
        if lm._conflicts(row,item) or (item.get("version") or "")!=(row.get("version") or ""):
            return result
        if self._shared(ft,result):
            return _block(result,"共用图标，需另查版本或变体","ambiguous")
        flags=set(row.get("疑点") or [])
        if flags=={"尺寸有冲突"}:
            return self._primary_only(row,ft,result,key)
        if flags-{NUMBER_FLAG,TEXT_FLAG} or len(result["candidates"])<2:
            return result
        h=self.originals.inspect(row)
        if not h:
            return _block(result,"缺少可核实的原图或原图已变化，请手动对照") if result["status"]=="candidate" else result
        if self.titles.conflicting_source(h, key):
            return _block(result, "标题样本归属有冲突，请另查原图", "ambiguous")
        result={**result,"reread":h["title"]}
        if _disagreement(row,h):
            return _block(result,"原图的编号、尺寸或类别与记录冲突","conflict")
        if not completed and ((h["title"] and lm._text(h["title"])!=title) or
                (row.get("原始标题") and lm._text(row["原始标题"])!=title)):
            return _block(result,"原图复读与记录名称不一致，可能有漏字或错字","conflict")
        if h["glyph"] and not title_evidence.usable(h["glyph"],title):
            return _block(result,"标题笔画不清，请手动核对原图")
        glyph=self.titles.identify(h)
        if glyph and glyph!=key:
            return _block(result,"标题字形指向另一物品","conflict")
        if not glyph and title_evidence.contradicts(h,title):
            return _block(result,"标题字数或单字形状与名称冲突，请核对漏字和近似字","conflict")
        if completed and h["title"] and lm._text(h["title"])!=title and lm._text(h["title"]) in self.index.name_owners:
            return _block(result,"原始文字与另一物品重名，请核对补字","conflict")
        needs_chars=completed or not h["title"]
        if needs_chars and result["status"]=="candidate":
            result=_block(result,"原图未能直接读全标题，需独立复核")
        if needs_chars and not _complete(row,h):
            return _block(result,"原图的身份字段不全")
        chars = title_evidence.read_characters(h) if not glyph and (needs_chars or result["status"]!="candidate") else ""
        if chars and lm._text(chars)!=title:
            chars=""
        if needs_chars and glyph!=key and lm._text(chars)!=title:
            return result
        # Check all active poses and aliases, including competitors outside the displayed top 3.
        meta_ok = (item.get("number") and item["number"]==h["number"] and
                   _same_range(item.get("size"),h["size"]) and item.get("category")==h["category"])
        if not glyph and not meta_ok:
            if not title_evidence.can_verify_characters(h):
                return _block(result,"无法核实标题字形，请核对原图或补充物品编号、类别和尺寸")
            first=result["candidates"][0]
            if key in self.index.digest_owners.get(ft["digest"],()):
                return _block(result,"图标与样图几乎相同，请另核标题样本或编号、类别和尺寸")
            if first["distance"]<.001 and first["shape"]>.995 and first["texture"]<.002:
                # Near copies need full independent character recognition in addition
                # to OCR. Exact duplicates above still need a registered second source.
                clear=all(h.get(k) for k in ("number","size","category"))
                if not clear or not first["distance"] or lm._text(h["title"])!=title:
                    return _block(result,"图标与样图极为接近，需核对完整字形和编号")
                letters = title_evidence.read_characters(h)
                # Only an abstention can use the original band. Never override a
                # conflicting read, promote a rejected match, or resolve an alias.
                if (not letters and result["status"] == "candidate" and not flags
                        and not completed and not row.get("证据页") and _complete(row,h)
                        and row.get("原始标题") == h["title"] == row.get("名称") == item["name"]):
                    letters = self.originals.native_characters(row,h)
                    if letters != item["name"]:
                        return _block(result,"原图逐字识别不确定，请手动核对名称")
                    result = {**result,"native_character_check":True}
                if lm._text(letters)!=title:
                    return _block(result,"图标与样图极为接近，需核对完整字形和编号")
                result["character_check"]=True
            hist,_=image_features.unpack(ft)
            near=np.flatnonzero(np.square(self.index.hist-hist).sum(axis=1)<=lm.MAX_DISTANCE)
            for i in near:
                other=self.index.rows[i]
                if other["item_id"]!=key and any(_edit_neighbour(title,s) for s in lm._names(other)):
                    return _block(result,"近名物品的外观也相似，请核实标题字形或编号","ambiguous")
        pages=row.get("证据页") or []
        if any(any(p.get(k)!=row.get(k) for k in ("名称","编号","类别","版式","名称来源","version")) for p in pages):
            return _block(result,"多个来源页的身份信息冲突","conflict")
        if result["status"]=="candidate" and not needs_chars:
            warnings=[]
            for p in pages:
                if p.get("id")==row.get("id") and p.get("源文件")==row.get("源文件"):
                    continue
                if p.get("尺寸") and row.get("尺寸") and not _same_range(p["尺寸"],row["尺寸"]):
                    warnings.append("主副页尺寸不同，仅按主图推荐，请核对版本")
                ph=self.originals.inspect(p)
                if self.titles.conflicting_source(ph, key):
                    return _block(result, "副页标题样本归属有冲突，请另查原图", "ambiguous")
                if ph and ph["title"] and lm._text(ph["title"])!=title:
                    return _block(result,"副页原图标题不一致","conflict")
            result["issues"]=warnings
            source="原图逐字复核" if result.get("character_check") else "原图复核"
            return {**result,"reason":source+"通过，配色、轮廓和局部外观一致","proof":source}
        if not _complete(row,h):
            return result
        votes=[]
        primary=self._support(row,ft,key,glyph==key or bool(chars),completed)
        if primary:
            votes.append((*primary,"主图"))
        different=False
        hashes={h["sha"]}
        pixels={ft["digest"]}
        for p in pages:
            if p.get("源文件")==row.get("源文件") and p.get("id")==row.get("id"):
                continue
            if p.get("疑点") or p.get("处理错误") or p.get("name_suspect") or p.get("身份字段已修订"):
                return result
            if not _same_range(p.get("尺寸"),row.get("尺寸")):
                return _block(result,"来源页尺寸不一致，请核实游戏版本","conflict")
            ph=self.originals.inspect(p)
            if not ph or not _complete(p,ph) or ph["sha"] in hashes:
                return result
            if not title_evidence.usable(ph["glyph"],title):
                return _block(result,"副页笔画不清，请核对原图")
            hashes.add(ph["sha"])
            if self.titles.conflicting_source(ph, key):
                return _block(result, "副页标题样本归属有冲突，请另查原图", "ambiguous")
            other_glyph=self.titles.identify(ph)
            if other_glyph and other_glyph!=key:
                return result
            if not other_glyph and title_evidence.contradicts(ph,title):
                return _block(result,"副页字形与名称冲突","conflict")
            if completed and not other_glyph:
                other_chars=title_evidence.read_characters(ph)
                if lm._text(other_chars)!=title:
                    return result
                other_glyph=key
            if not completed and lm._text(ph["title"])!=title:
                return _block(result,"副页原图标题不一致","conflict")
            try:
                pf=self.extract(self.icon(p))
            except (ValueError,SyntaxError,OSError):
                return result
            if pf["digest"] in pixels or self.index.digest_owners.get(pf["digest"]):
                return result
            pixels.add(pf["digest"])
            if not p.get("标签页") or p.get("标签页")==next((q.get("标签页") for q in pages if q.get("id")==row.get("id")),None):
                continue
            different=True
            vote=self._support(p,pf,key,other_glyph==key,completed)
            if vote:
                votes.append((*vote,p["标签页"]))
        if not votes:
            return result
        if needs_chars and not different and not (primary and _strong_shape(ft,self.index,key)):
            return _block(result,"单页标题需要更明确的图标证据")
        if NUMBER_FLAG in flags:
            separated=self._different_ranges(row)
            if not separated and not (glyph==key and different and len(votes)>=2):
                return result
            if not different and not glyph:
                if not primary:
                    return result
                c=primary[0]["candidates"][0]
                if c["shape"]<.85 or c["texture"]>.05 or not _strong_shape(ft,self.index,key):
                    return result
        proof=[]
        if different:
            proof.append("多页复核")
        if NUMBER_FLAG in flags:
            proof.append("同编号待核")
        if glyph:
            proof.append("标题字形")
        if chars:
            proof.append("逐字复读 "+chars)
        if completed:
            proof.append("规则补字未计作 OCR 证据")
        win,kind,page=votes[0]
        proof.append(page+" · "+kind)
        reason="、".join(proof)+"。请手动对照"
        return {**win,"status":"candidate","reason":reason,"proof":" / ".join(proof),
                "reread":h["title"],"evidence_page":page, "issues":sorted(flags)}
