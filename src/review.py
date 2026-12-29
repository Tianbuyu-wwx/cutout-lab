"""本地校对与复制面板共享的只读视图。"""
import hashlib
import json
import re
from pathlib import Path
from PIL import Image

BASIC = ("地区", "出没地", "活跃季节", "出没时间", "活跃天气")
# 未核实的表单始终显示提示，类别可由玩家覆盖。
ORDERS = {
    "鱼": ("名称","图片","颜色","学名",*BASIC,"万象馆分区","科普","简介"),
    "昆虫": ("名称","图片","颜色","学名","地区","出没地","活跃季节","活跃天气","出没时间","万象馆分区","科普","简介"),
    "海岸生物": ("名称","图片","颜色","地区","出没地","学名","活跃季节","出没时间","活跃天气","万象馆分区","科普","简介"),
}
OTHER = ("名称","图片","副标题","描述","效果","获得途径","首次获得文案")
PICKS = {"颜色","万象馆分区",*BASIC}


def effective(raw, corrections, fields):
    for row in raw["details"]:
        rid = row.get("id") or row.get("名称") or row.get("源文件路径") or row.get("源文件")
        legacy = {} if raw.get("meta", {}).get("import_id") else corrections.get(row.get("名称"), {})
        edit = corrections.get(rid, legacy)
        if not isinstance(edit,dict):
            continue
        for field in fields:
            if field in edit:
                row[field] = edit[field]
        for i, line in enumerate(row.get("_raw") or []):
            if str(i) in edit.get("__lines", {}):
                line["text"] = edit["__lines"][str(i)]
        if row.get("科普") or row.get("简介"):
            if "描述" not in edit:
                row["描述"] = row.get("科普") or row["简介"]
    return raw


def revision(row, data):
    from dataset import is_icon_name
    icon = row.get("图标")
    content = (data / icon).read_bytes() if is_icon_name(icon) and (data / icon).is_file() else b""
    return revision_with_icon(row, content)


def revision_with_icon(row, content):
    """Use the exact bytes selected for delivery, including any changes to the icon."""
    digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode())
    digest.update(content)
    return digest.hexdigest()


def original_rows(raw):
    """Look up source evidence before applying field and OCR line edits."""
    from proofdata import record_id
    return {record_id(r): r for r in raw["details"]}


def legacy_page(page):
    """Recognize the table layout misread by old museum parsers, never free text."""
    if (not isinstance(page, dict) or page.get("版式") != "万象馆图鉴"
            or page.get("标签页") != "基础信息" or page.get("收藏栏")):
        return ""
    size, lines = page.get("原图尺寸"), page.get("_raw")
    if not (isinstance(size, list) and len(size) == 2
            and all(type(n) is int and 0 < n <= 65536 for n in size)
            and isinstance(lines, list) and len(lines) <= 128):
        return ""
    width, height = size
    headers, notice = {}, []
    for line in lines:
        if not isinstance(line, dict):
            continue
        text, x, y = line.get("text"), line.get("left"), line.get("top")
        if not (isinstance(text, str) and len(text) <= 64
                and type(x) in (int, float) and 0 <= x < width
                and type(y) in (int, float) and 0 <= y < height):
            continue
        x, y = x / width, y / height
        text = "".join(text.split())
        if .755 <= y <= .81:
            for i, (label, anchor) in enumerate((("首次捕获", .075), ("累[积计]捕获", .295),
                                                 ("最佳捕获(?:[纪记]录)?", .515), ("最佳[纪记]录时间", .735))):
                if abs(x - anchor) < .075 and re.fullmatch(label, text):
                    headers[i] = y
        if .81 <= y <= .88 and .33 <= x <= .67 and text:
            notice.append((x, y, text))
    if len(headers) >= 2 and max(headers.values()) - min(headers.values()) < .016:
        return "收藏纪录"
    if 1 <= len(notice) <= 3 and max(v[1] for v in notice) - min(v[1] for v in notice) < .016:
        text = "".join(v[2] for v in sorted(notice))
        if re.fullmatch(r"(?:完成)?万象馆捐赠手续后将解锁更(?:多)?内容[。！!]?", text):
            return "未解锁"
    return ""


def legacy_misreads(source, current):
    """Only quarantine values still matching the wrong OCR page, including in merged entries."""
    if not source or source.get("版式") != "万象馆图鉴":
        return None
    pages = source.get("证据页") or [source]
    if not isinstance(pages, list):
        return None
    hits, affected = [], set()
    for i, page in enumerate(pages):
        kind = legacy_page(page)
        if not kind:
            continue
        # A re-exported work bundle may already contain manually corrected values.
        # Compare the actual OCR transcript, never the page's edited display text.
        evidence = page.get("字段来源")
        if not isinstance(evidence, dict):
            continue
        keys = []
        for key in BASIC:
            value, lines = current.get(key), evidence.get(key)
            if not (isinstance(value, str) and value.strip() and isinstance(lines, list)):
                continue
            if any(isinstance(line, dict) and isinstance(line.get("raw"), str)
                   and line["raw"].strip() == value.strip() for line in lines):
                keys.append(key)
        if keys:
            digest = page.get("原图摘要")
            hits.append(dict(page=i, kind=kind, digest=digest if isinstance(digest, str)
                             and re.fullmatch("[a-f0-9]{64}", digest) else ""))
            affected.update(keys)
    if hits:
        return dict(pages=hits, fields=[k for k in BASIC if k in affected])
    return None


def row_warning(page, field):
    fields = page.get("字段来源")
    lines = fields.get(field) if isinstance(fields, dict) else None
    return isinstance(lines, list) and any(isinstance(s, dict) and s.get("row_warning") is True for s in lines)


def card(row, data, flags):
    rid = row.get("id") or row.get("名称") or row.get("源文件路径") or row.get("源文件")
    kind = row.get("类别","")
    museum = row.get("版式") == "万象馆图鉴"
    fields = ORDERS.get(kind, ORDERS["鱼"]) if museum else OTHER
    if not museum and (row.get("标签") or "标签" in (row.get("字段来源") or {})):
        fields = OTHER[:3]+("标签",)+OTHER[3:]
    reasons = list(flags)
    row_warnings = []
    if museum:
        articles = [p for p in row.get("证据页") or [row] if p.get("标签页") == "万象科普"]
        if articles and all(p.get("科普末行") in ("未读","截断") for p in articles):
            row_warnings.append("科普")
            if any(p["科普末行"] == "未读" for p in articles):
                reasons.append("科普末行可能漏读，请对照原图")
            else:
                reasons.append("科普末行疑似截断，请向下滚动后补页")
        for field in BASIC:
            if any(row_warning(page, field) for page in row.get("证据页") or [row]):
                row_warnings.append(field)
                reasons.append(field+"可能漏字，请核对整行")
    if museum and row.get("学名"):
        from field_evidence import latin_warnings
        reasons.extend(latin_warnings(row["学名"]))
    if museum and kind not in ORDERS:
        reasons.append("请核实类别")
    if museum and not row.get("科普") and "科普" in row.get("标签页",""):
        reasons.append("科普缺失")
    values = []
    for key in fields:
        v = row.get("图标" if key=="图片" else key) or ""
        if isinstance(v,list):
            v = "、".join(map(str,v))
        values.append([key, str(v), "上传" if key=="图片" else "手选" if key in PICKS else "复制"])
    if museum and not row.get("学名") and row.get("科普"):
        reasons.append("学名待补")
    if museum and row.get("学名") and any(c in row["学名"] for c in ['"', '“','”', '.']):
        reasons.append("学名标点与品系待核")
    gaps = []
    if museum and not (row.get("地区") or row.get("简介")):
        gaps.append("未见基础页")
    if museum and not row.get("科普"):
        gaps.append("检查是否有科普入口")
    return {"missing":gaps,"id":str(rid),"kind":kind,"museum":museum,"fields":values,"flags":list(dict.fromkeys(reasons)),
            "row_warnings":row_warnings,
            "rev":revision(row,data),"pages":[r.get("源文件","") for r in row.get("证据页") or [row]]}


def edge_flags(image):
    """仅提示可疑边缘。细长结构只标记，保留原蒙版。"""
    import numpy as np
    import cv2
    alpha = np.asarray(image.convert("RGBA").getchannel("A"))
    mask = (alpha > 127).astype("uint8")
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    flags = []
    if count > 2 and sorted(stats[1:,4])[-2] > max(10, mask.sum()*.008):
        flags.append("多块前景待核")
    if mask.any() and (mask[[0,-1]].any() or mask[:,[0,-1]].any()):
        flags.append("成品触边")
    return flags
