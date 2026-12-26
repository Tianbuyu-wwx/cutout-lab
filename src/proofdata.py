"""校对数据：把 _raw.json 整理成「一行一项」的结构，供 GUI 和独立页面共用。

每行包含：字段、标记、成品图、原图裁切、逐行原文条。
人工修改写进 corrections.json，下次生成时覆盖 OCR 结果。
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import io
import json
from pathlib import Path
from urllib.parse import quote

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "out" / "wiki_data"
SRC_ROOT = ROOT / "wiki截图"
CORR = DATA / "corrections.json"
TPL = {
    "圆形图标详情": json.loads((ROOT / "templates/ui02.json").read_text(encoding="utf-8")),
    "大图标图鉴": json.loads((ROOT / "templates/ui01.json").read_text(encoding="utf-8")),
    "万象馆图鉴": json.loads((ROOT / "templates/ui03.json").read_text(encoding="utf-8")),
}
LOW_CONF = 0.64
TARGET_FONT = 15      # 原图条高度与识别文字共用的基准字号
FIELDS = ("名称", "编号", "尺寸", "副标题", "描述", "标签", "效果", "获得途径", "首次获得文案",
          "类别", "颜色", "万象馆分区", "科普", "简介", "学名", "地区", "出没地", "活跃季节", "出没时间", "活跃天气")


def _b64(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _fit_square(im: Image.Image, size=150, bg=(255, 255, 255)) -> Image.Image:
    """等比缩放进正方形画布，不拉伸。"""
    im = im.convert("RGB")
    im.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("RGB", (size, size), bg)
    canvas.paste(im, ((size - im.width) // 2, (size - im.height) // 2))
    return canvas


def _icon_thumbnail(path: Path, size=150) -> str:
    with Image.open(path) as source:
        im = source.convert("RGBA")
    im.thumbnail((size, size), Image.LANCZOS)
    return _b64(im)


def correction_path():
    try:
        meta = json.loads((DATA / "_raw.json").read_text(encoding="utf-8")).get("meta", {})
        token = meta.get("import_id","")
        if isinstance(token,str) and len(token)==32 and token.isalnum():
            return DATA / ("corrections-"+token+".json")
    except (OSError, ValueError):
        pass
    return CORR


def load_corr() -> dict:
    path = correction_path()
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_corr(d: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    from dataset import atomic_path
    with atomic_path(correction_path()) as tmp:
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def src_index() -> dict:
    idx = {}
    if SRC_ROOT.exists():
        for p in SRC_ROOT.rglob("*"):
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                idx[p.name] = p

    # 记录里存的绝对路径优先（朋友的截图放在桌面，不在程序目录下）
    try:
        raw = json.loads((DATA / "_raw.json").read_text(encoding="utf-8"))
        for r in raw.get("details", []):
            hp = r.get("源文件路径")
            if hp:
                pp = Path(hp)
                if pp.is_file():
                    idx[pp.name] = pp
    except Exception:
        pass

    # 上次选过的文件夹也纳入
    try:
        cfg = json.loads((ROOT / "out" / "gui_config.json").read_text(encoding="utf-8"))
        folder = cfg.get("last_folder")
        if folder and Path(folder).is_dir():
            for p in Path(folder).rglob("*"):
                if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    idx.setdefault(p.name, p)
    except Exception:
        pass
    return idx


_SRC_CACHE = {"t": 0.0, "idx": {}}


def src_index_cached() -> dict:
    """按 _raw.json 修改时间 + 当前文件夹缓存，避免每行都扫目录。"""
    try:
        t = (DATA / "_raw.json").stat().st_mtime
    except OSError:
        t = 0.0
    try:
        cfg = json.loads((ROOT / "out" / "gui_config.json").read_text(encoding="utf-8"))
        folder = cfg.get("last_folder") or ""
    except Exception:
        folder = ""
    key = (t, folder)
    if _SRC_CACHE.get("key") != key:
        _SRC_CACHE["idx"] = src_index()
        _SRC_CACHE["key"] = key
    return _SRC_CACHE["idx"]


def resolve_src(name: str, hinted: str | None = None):
    """按文件名找源图：先看记录里的绝对路径，再查索引。"""
    if hinted:
        p = Path(hinted)
        if p.is_file():
            return p
    if not name:
        return None
    return src_index_cached().get(Path(name).name)


def _score(r):
    return (bool(r.get("描述")), len(r.get("获得途径") or []),
            r.get("版式") != "大图标图鉴", bool(r.get("首次获得文案")))


def record_id(record):
    return str(record.get("id") or record.get("名称") or record.get("源文件路径") or record.get("源文件") or "")


def capture_source_id(capture):
    source = capture.get("_path") or capture.get("_file") or ""
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:24]


def icon_name(record):
    name = record.get("图标") or ""
    return name if name and Path(name).name == name else ""


def flags_of(r) -> list:
    f = list(r.get("疑点") or [])
    if str(r.get("名称") or "").startswith("未命名"):
        f.append("名称待补")
    if r.get("版式") == "万象馆图鉴":
        if not r.get("类别"):
            f.append("类别待核")
        if any(page.get("标题估计字数")==len(r.get("名称") or "")+1
               for page in r.get("证据页") or [r]):
            f.append("名称疑似漏字，待确认")
        if not r.get("编号"):
            f.append("编号待核")
        if (r.get("学名") and " " not in r["学名"] and not any("\u4e00" <= ch <= "\u9fff" for ch in r["学名"])):
            f.append("学名分词待核")

    if r.get("名称来源") == "OCR 字形复读" or any(p.get("字形复读") for p in r.get("证据页") or [r]):
        f.append("标题字形复读待确认")
    elif r.get("名称来源","OCR") not in ("OCR", "人工修订", "文件名"):
        f.append("标题经过补字")
    if not r.get("名称"):
        f.append("无名称")
    if not r.get("描述") and r.get("版式") == "圆形图标详情":
        f.append("无描述")
    name = icon_name(r)
    if not name or not (DATA / name).is_file():
        f.append("无图标")
    if r.get("版式") != "独立素材" and float(r.get("cls_conf") or 0) < 0.25:
        f.append("分类把握低")
    if float(r.get("name_ratio") or 1) > 1.72:
        f.append("标题疑漏字")
    if r.get("处理错误"):
        f.append("抠图失败")
    if (r.get("cutout") or {}).get("retry_from"):
        f.append("已换模型补救，请核边")
    if (r.get("cutout") or {}).get("method") in ("assist_cpu","single_u2") and (
            r.get("cutout",{}).get("contrast_coverage") is None or
            r.get("cutout",{}).get("contrast_coverage",1)<.98):
        f.append("检查细肢和细长尾部")
    if (r.get("cutout") or {}).get("contrast_coverage",1)<.85:
        f.append("疑似漏抠，建议对照原图或换模型重跑")
    if r.get("学名") and ("sp." in r["学名"].lower() or "sp " in r["学名"].lower()):
        f.append("亚种与标点待核")
    if any(n >= 3 for n in (r.get("cutout") or {}).get("edge_hits", ())):
        f.append("前景触及裁框")
    if name and (DATA / name).is_file():
        try:
            with Image.open(DATA / name) as icon:
                from review import edge_flags
                f.extend(edge_flags(icon))
                if icon.convert("RGBA").getchannel("A").getextrema()[1] == 0:
                    f.append("空蒙版")
        except OSError:
            f.append("图标不可读")
    return f


def line_strips(r, src) -> list:
    out = []
    if not src or not r.get("desc_box") or not r.get("_raw"):
        return out
    try:
        im = Image.open(src).convert("RGB")
    except Exception:
        return out
    bx, by = r["desc_box"][0], r["desc_box"][1]
    for ln in r["_raw"][:14]:
        left = bx + int(ln.get("left", 0)) - 3
        right = bx + int(ln.get("right", 0)) + 3
        top = by + int(ln.get("top", 0)) - 3
        bot = by + int(ln.get("top", 0)) + int(ln.get("h", 10)) + 3
        box = (max(0, left), max(0, top), min(im.width, right), min(im.height, bot))
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        strip = im.crop(box)
        # 保持原始像素大小，前端按「行高 = 字号」等比显示，做到图文 1:1
        out.append({
            "img": _b64(strip),
            "text": ln.get("text", ""),
            "rh": strip.height,
            "low": float(ln.get("score", 1.0)) < LOW_CONF,
        })
    return out


def crop_of(r, idx) -> str:
    src = resolve_src(r.get("源文件", ""), r.get("源文件路径"))
    tpl = TPL.get(r.get("版式"))
    if not src:
        return ""
    try:
        im = Image.open(src).convert("RGB")
        saved_box = (r.get("cutout") or {}).get("crop_box")
        if saved_box or not tpl:
            return _b64(_fit_square(im.crop(saved_box) if saved_box else im, 150))
        b = tpl["icon_box"]
        sx, sy = im.size[0] / tpl["ref_size"][0], im.size[1] / tpl["ref_size"][1]
        pad = tpl.get("pad", 0.05)
        box = (int(b[0] * sx), int(b[1] * sy), int(b[2] * sx), int(b[3] * sy))
        w, h = box[2] - box[0], box[3] - box[1]
        cb = (max(0, box[0] - int(w * pad)), max(0, box[1] - int(h * pad)),
              min(im.size[0], box[2] + int(w * pad)), min(im.size[1], box[3] + int(h * pad)))
        return _b64(_fit_square(im.crop(cb), 150))
    except Exception:
        return ""


def _ts(s):
    from datetime import datetime
    try:
        return datetime.fromisoformat(s) if s else None
    except Exception:
        return None


def group_by_time(captures, max_gap=180):
    """时间紧邻的弹窗归为同一组：同一次获得会连拍好几张，其中一张撞到名字即可带出全组。"""
    caps = [c for c in captures if c.get("_ts")]
    caps.sort(key=lambda c: c["_ts"])
    groups, cur = [], []
    for c in caps:
        if not cur:
            cur = [c]
            continue
        a, b = _ts(cur[-1]["_ts"]), _ts(c["_ts"])
        if a and b and (b - a).total_seconds() <= max_gap:
            cur.append(c)
        else:
            groups.append(cur)
            cur = [c]
    if cur:
        groups.append(cur)

    fixed = 0
    for g in groups:
        known = next((x["match"] for x in g if x.get("match")), "")
        if not known:
            continue
        for x in g:
            if not x.get("match"):
                x["match"] = known
                x["match_by"] = "时间分组"
                fixed += 1
    return fixed


def strip_from(img: Image.Image, origin, ln):
    bx, by = origin
    left = bx + int(ln.get("left", 0)) - 3
    right = bx + int(ln.get("right", 0)) + 3
    top = by + int(ln.get("top", 0)) - 3
    bot = by + int(ln.get("top", 0)) + int(ln.get("h", 10)) + 3
    box = (max(0, left), max(0, top), min(img.width, right), min(img.height, bot))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    return img.crop(box)


def capture_blocks(caps, idx):
    """把弹窗整理成「原图条 + OCR 文字」的块，供前端做图文对照。"""
    out = []
    for cap in caps:
        src = resolve_src(cap.get("_file", ""), cap.get("_path"))
        if not src:
            continue
        try:
            im = Image.open(src).convert("RGB")
        except Exception:
            continue
        origin = (cap.get("crop_box") or [0, 0])[:2]
        lines = []
        for ln in cap.get("lines", [])[:6]:
            s = strip_from(im, origin, ln)
            if s is None:
                continue
            lines.append({"img": _b64(s), "text": ln.get("text", ""),
                          "rh": s.height,
                          "low": float(ln.get("score", 1)) < LOW_CONF})
        out.append({"file": cap.get("_file", ""), "by": cap.get("match_by", ""),
                    "src_url": f"/api/proof/capture/{capture_source_id(cap)}", "lines": lines})
    return out


def current_meta() -> dict:
    try:
        import dataset
        return dataset.load().get("meta", {})
    except Exception:
        return {}


def build_rows(fuzzy: bool = True) -> list:
    raw = json.loads((DATA / "_raw.json").read_text(encoding="utf-8"))
    details = [r for r in raw["details"] if not r.get("deleted")]
    captures = raw["captures"]
    corr = load_corr()

    if fuzzy:
        # 标题可疑（疑似漏字）的先不参与撞名：否则「青」会把所有「青XX」的弹窗都抢走
        names = [r["名称"] for r in details
                 if r.get("名称") and not r.get("name_suspect")]
        for cap in captures:
            if cap.get("match") or not cap.get("caption"):
                continue
            text, best, bs = cap["caption"], "", 0.0
            for n in names:
                L = len(n)
                if L < 2 or L > len(text):
                    continue
                for i in range(len(text) - L + 1):
                    s = difflib.SequenceMatcher(None, n, text[i:i + L]).ratio()
                    if s > bs:
                        bs, best = s, n
            if bs >= 0.75:
                cap["match"], cap["match_by"] = best, f"模糊{bs:.2f}"

    group_by_time(captures)

    buckets = {}
    for cap in captures:
        if cap.get("match") and cap.get("caption"):
            buckets.setdefault(cap["match"], []).append(cap["caption"])

    best = {}
    for r in details:
        n = (r.get("名称") or "").strip()
        r["名称"] = n
        rid = record_id(r)
        if rid not in best or _score(r) > _score(best[rid]):
            best[rid] = r

    idx = src_index()
    rows = []
    for rid, r in best.items():
        n = r["名称"]
        caps = [c for c in dict.fromkeys(buckets.get(n, []))]
        if caps:
            r["首次获得文案"] = "\n".join(caps)
        cap_items = [c for c in captures if c.get("match") == n]
        c = corr.get(rid, {} if raw.get("meta", {}).get("import_id") else corr.get(n, {}))
        for f, v in c.items():
            if f in FIELDS:
                r[f] = v
        line_edits = c.get("__lines", {})
        filename = icon_name(r)
        icon_path = DATA / filename if filename else None
        src = resolve_src(r.get("源文件", ""), r.get("源文件路径"))
        lines = line_strips(r, src)
        flags = flags_of(r)
        for i, s in enumerate(lines):
            if str(i) in line_edits:
                s["text"] = line_edits[str(i)]
        rows.append({
            "id": rid,
            "名称": r.get("名称", ""),
            "副标题": r.get("副标题", ""),
            "描述": r.get("描述", ""),
            "效果": r.get("效果", ""),
            "获得途径": r.get("获得途径") or [],
            "圆盘色": r.get("圆盘色", ""),
            "首次获得文案": r.get("首次获得文案", ""),
            "版式": r.get("版式", ""),
            "源文件": r.get("源文件", ""),
            "flags": flags,
            "pending":r.get("疑点",[]),
            "大类": r.get("大类", ""),
            "小类": r.get("小类", ""),
            "持有": r.get("持有", ""),
            "标签前缀": r.get("标签前缀", ""),
            "标签": r.get("标签", []),
            "馆": {k: r.get(k, "") for k in (
                "类别", "颜色", "万象馆分区", "编号", "尺寸", "积分", "日期", "标签页", "地区", "出没地",
                "活跃季节", "出没时间", "活跃天气", "简介", "学名", "科普")},
            "max_done": bool(r.get("max_done")),
            "cutout_size": (r.get("cutout") or {}).get("size"),
            "cutout_mode": (r.get("cutout") or {}).get("method"),
            "fixed": bool(r.get("fixed")),
            "refused_at": float(r.get("refused_at") or 0),
            "edited": sorted(c.keys()),
            "icon": _icon_thumbnail(icon_path) if icon_path and icon_path.is_file() and "图标不可读" not in flags else "",
            "crop": crop_of(r, idx),
            "lines": lines,
            "caps": capture_blocks(cap_items, idx) if cap_items else [],
            "src_url": f"/api/proof/source/{quote(rid, safe='')}" if src else "",
        })
    # 最近重跑过的排最前，方便立刻看结果
    rows.sort(key=lambda x: (-x.get("refused_at", 0),
                             x["版式"] == "大图标图鉴", x["id"]))
    return rows


if __name__ == "__main__":
    rs = build_rows()
    print(f"{len(rs)} 项，带图标 {sum(1 for r in rs if r['icon'])}，"
          f"原文条 {sum(len(r['lines']) for r in rs)}")
