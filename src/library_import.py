"""Read-only library intake. Nothing in a file, including a backup, authorizes a sample."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath

from PIL import Image

import game_spaces
import image_features
import library_match
import title_evidence
from dataset import is_icon_name


FORMAT = "cutout-lab.library/1"
MAX_IMAGES = 4096
MAX_PNG = 16 * 1024**2
MAX_META = 16 * 1024**2
MAX_BYTES = 512 * 1024**2
FIELDS = {"名称": "name", "类别": "category", "编号": "number", "尺寸": "size",
          "学名": "latin", "版本": "version"}


def inspect_png(blob):
    """Validate actual file content before handing any bytes to the UI or matcher."""
    if not isinstance(blob, bytes) or not 0 < len(blob) <= MAX_PNG:
        raise ValueError("图片为空或超过 16 MiB")
    try:
        with Image.open(io.BytesIO(blob), formats=["PNG"]) as im:
            if max(im.size) > 4096 or im.n_frames != 1:
                raise ValueError("只接受不超过 4096 像素的单帧 PNG")
            im.verify()
        with Image.open(io.BytesIO(blob), formats=["PNG"]) as im:
            rgba = im.convert("RGBA")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("PNG 无法解码") from exc
    mask = rgba.getchannel("A")
    lo, hi = mask.getextrema()
    if hi == 0:
        raise ValueError("空蒙版")
    if lo == 255:
        raise ValueError("图片没有透明背景，请先完成抠图")
    issues = []
    if min(rgba.size) < 64:
        issues.append("分辨率偏低")
    x, y, right, bottom = mask.getbbox()
    if not x or not y or right == rgba.width or bottom == rgba.height:
        issues.append("前景触边，请核对裁框")
    if hi < 128 or (right-x)*(bottom-y) < rgba.width*rgba.height*.01:
        issues.append("主体过小或透明度异常")
    digest = hashlib.sha256(rgba.width.to_bytes(4, "big") + rgba.height.to_bytes(4, "big")
                            + rgba.tobytes()).hexdigest()
    return digest, issues


def _columns(row):
    return {key: str(row.get(title, row.get(key)) or "").strip()[:256]
            for title, key in FIELDS.items()}


def _entry(filename, blob, source, fields):
    row = _columns(fields)
    row["name"] = row["name"] or Path(filename).stem
    row.update(png=blob, source=source, invalid=False)
    try:
        row["digest"], row["issues"] = inspect_png(blob)
    except ValueError as exc:
        row.update(png=b"", issues=[str(exc)], invalid=True)
        return row
    if re.search(r"^(未命名|导入-|屏幕截图|screenshot|img[_ -]?\d|\d{8,}|[a-f0-9]{20,})|[_-]\d+$",
                 row["name"], re.I):
        row["issues"].append("文件名疑似临时名称或带序号，请核对")
    return row


def flag_conflicts(entries, items):
    """Annotate potential collisions within this intake and with already trusted items."""
    by_name, by_image, by_number = defaultdict(set), defaultdict(set), defaultdict(set)
    existing = set()

    def index(row, digests):
        key = row["name"].casefold()
        if row.get("number"):
            by_number[(row.get("category", ""), row["number"])].add(key)
        for digest in digests:
            by_name[key].add(digest)
            by_image[digest].add(key)

    for item in items:
        existing.add(item["name"].casefold())
        index(item, [s["digest"] for s in item["samples"]])
    seen = set()
    for row in entries:
        if not row.get("invalid"):
            index(row, [row["digest"]])
    for row in entries:
        if row.get("invalid"):
            continue
        name, digest = row["name"].casefold(), row["digest"]
        issues = row["issues"]
        if name in existing:
            issues.append("库内已有同名物品")
        if len(by_name[name]) > 1:
            issues.append("同名异图")
        if len(by_image[digest]) > 1:
            issues.append("同图异名")
        if row.get("number") and len(by_number[(row.get("category", ""), row["number"])]) > 1:
            issues.append("同类别编号冲突")
        if (name, digest) in seen:
            issues.append("同批重复图")
        seen.add((name, digest))
        row["issues"] = list(dict.fromkeys(issues))
    return entries


def focus_key(header):
    """Exact catalogue fields are a folder filter, never proof of identity."""
    key = tuple(header.get(k) for k in ("category", "number", "size"))
    if (all(isinstance(v, str) and v.strip() for v in key)
            and re.fullmatch(r"[0-9]{3}", key[1])
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?-[0-9]+(?:\.[0-9]+)?", key[2])):
        return key
    return None


def focus_rows(entries, items, keys, sources, titles, prints):
    """Only narrow an intake preview. Keep lookup evidence and gallery ownership separate."""
    kept = []
    if titles:
        excluded = sources | {i["title_sample"]["sha"] for i in items if i.get("title_sample")}
        for row in entries:
            h = row.get("title_sample") or row.get("reading")
            if not h or row.get("invalid") or not h.get("sha") or h["sha"] in excluded:
                continue
            words = keys.get(focus_key(h))
            # Different objects may have the same catalogue fields. A clear
            # conflicting title vetoes a direct pairing, even in a preview.
            if not words or len(words) != 1 or (not row.get("manual") and "" not in words and row["name"] not in words):
                continue
            if title_evidence.same_print(prints.get(focus_key(h)), h.get("glyph") or h):
                kept.append(row)
        return kept

    # A filename is a search term only. Require a previously approved title
    # from a different source. No near-name search or user correction.
    owners = Counter()
    by_name = {}
    digests = set()
    occupied = Counter()
    for item in items:
        owners.update(set(library_match._names(item)))
        by_name[item["name"]] = item
        digests.update(s["digest"] for s in item["samples"])
        if item.get("title_sample"):
            occupied[focus_key(item["title_sample"])] += 1
    counts = Counter(row.get("digest") for row in entries)
    for row in entries:
        if row.get("invalid") or row.get("source", {}).get("kind") != "png":
            continue
        item = by_name.get(row["name"])
        if not item or not item.get("title_sample") or item.get("version") or row.get("version"):
            continue
        template = item["title_sample"]
        key = focus_key(template)
        if (not key or occupied[key] != 1 or keys.get(key) != {item["name"]}
                or template["sha"] in sources or Path(row["source"]["file"]).stem != item["name"]
                or any(owners[n] != 1 for n in library_match._names(item))):
            continue
        if not title_evidence.same_print(prints.get(key), template):
            continue
        active = [s for s in item["samples"] if s["active"]]
        if (not 0 < len(active) < library_match.MAX_POSES or any(s["shared"] for s in active)
                or row["digest"] in digests or counts[row["digest"]] != 1
                or set(row["issues"]) - {"库内已有同名物品", "同名异图"}
                or any(row.get(k) and row[k] != template[k] for k in ("category", "number", "size"))
                or row.get("latin") and row["latin"] != item.get("latin")):
            continue
        kept.append(dict(row, focus_target=item["id"], manual=True, file=row["source"]["file"]))
    return kept


def pose_comparisons(entries, items, references, extract):
    """Only pair a named PNG with an unambiguous existing sample for visual review."""
    owners = defaultdict(set)
    existing = set()
    by_name = {}
    for item in items:
        by_name[item["name"]] = item
        for name in library_match._names(item):
            owners[name].add(item["id"])
        existing.update(s["digest"] for s in item["samples"])
    counts = Counter(row.get("digest") for row in entries)
    # Even a sixth pose outside the normal retrieval shortlist can veto
    # an import. The caller supplies only active local gallery samples.
    patches = [(r, image_features.unpack(r["feature"])[1]) for r in references
               if r.get("active", True) and r.get("trusted", True)]

    def compare(row):
        if row.get("invalid") or row.get("source", {}).get("kind") != "png":
            return "请按普通导入核对来源"
        item = by_name.get(row["name"])
        if not item:
            return "没有完全相同的标准名"
        if any(len(owners[n]) != 1 for n in library_match._names(item)):
            return "名称或别名冲突"
        if (row.get("version", "") != item.get("version", "") or any(
                row.get(k) and item.get(k) and row[k] != item[k]
                for k in ("category", "number", "size", "latin"))):
            return "版本或物品资料不一致"
        if counts[row["digest"]] != 1 or row["digest"] in existing:
            return "已有相同图片或同批重复"
        active = [s for s in item["samples"] if s["active"]]
        if not active or any(s["shared"] for s in active):
            return "缺少独立有效样图或存在共图"
        slots = library_match.MAX_POSES - len(active)
        if slots <= 0:
            return "有效样图已达到检索上限"
        if set(row["issues"]) - {"库内已有同名物品", "同名异图"}:
            return "有其他导入提示"
        ft = extract(row["png"])
        if ft["issues"] or ft["digest"] != row["digest"]:
            return "新图片质量待核"
        # Use the same spatial cost as representative-pose selection. The
        # whole library participates, including items not in the import.
        _, patch = image_features.unpack(ft)
        best, competitor = None, float("inf")
        for ref, other in patches:
            shape, texture = library_match._compare(patch, other)
            cost = 1 - shape + 2*texture
            if ref["item_id"] != item["id"]:
                competitor = min(competitor, cost)
            elif best is None or cost < best[0]:
                best = cost, shape, texture, ref
        if not best or best[0] >= min(.30, competitor * .5):
            return "外观有分歧或难以区分"
        _, shape, texture, ref = best
        if (shape < library_match.MIN_SHAPE or texture > library_match.MAX_TEXTURE
                or ref["feature"]["issues"]):
            return "外观有分歧或难以区分"
        if shape >= .97 and texture <= .015:
            return "与已有样图姿态相近"
        return dict(item_id=item["id"], sample_id=ref["sample_id"], slots=slots)

    rows, skipped = [], Counter()
    for i, row in enumerate(entries):
        pair = compare(row)
        if isinstance(pair, str):
            skipped[pair] += 1
        else:
            rows.append(dict(index=i, **pair))
    return dict(rows=rows, skipped=dict(skipped))


def _folder(path):
    mapping = {}
    if path.is_dir():
        # Optional, unambiguous name mapping for a flat or nested folder.
        table = path / "names.csv"
        if table.is_file() and not table.is_symlink():
            if table.stat().st_size > MAX_META:
                raise ValueError("名称表过大")
            with table.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    key = (row.get("文件名") or row.get("图标") or "").replace("\\", "/").casefold()
                    if not key or key in mapping:
                        raise ValueError("names.csv 需有唯一的文件名列，子目录请用相对路径")
                    mapping[key] = row
        files = []
        for p in path.rglob("*"):
            if p.suffix.lower() == ".png" and p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(path):
                files.append(p)
                if len(files) > MAX_IMAGES:
                    raise ValueError("请分批导入，每批最多 4096 张")
        files.sort(key=lambda p: str(p).casefold())
    else:
        files = [path]
    total = 0
    for p in files:
        size = p.stat().st_size
        total += size
        if total > MAX_BYTES:
            raise ValueError("本批文件超过 512 MiB，请分批导入")
        rel = p.relative_to(path).as_posix() if path.is_dir() else p.name
        blob = p.read_bytes() if size <= MAX_PNG else b""
        yield _entry(p.name, blob, {"kind": "png", "file": rel}, mapping.get(rel.casefold(), {}))


def _archive_index(z):
    entries = {}
    total = 0
    for part in z.infolist():
        p = PureWindowsPath(part.filename)
        total += part.file_size
        if total > MAX_BYTES or len(entries) >= MAX_IMAGES + 16:
            raise ValueError("压缩包过大，请分批导入")
        key = part.filename.casefold()
        if (key in entries or ".." in p.parts or p.anchor or "\\" in part.filename
                or ":" in part.filename or part.flag_bits & 1
                or part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise ValueError("压缩包含有重复、加密或不支持的条目")
        entries[key] = part
    return entries


def _metadata(z, info):
    if info.file_size > MAX_META:
        raise ValueError("索引过大")
    try:
        data = json.loads(z.read(info).decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法读取索引") from exc
    if not isinstance(data, dict):
        raise ValueError("索引格式错误")
    return data


def _objects(rows):
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("素材记录格式错误")
    return rows


def read_backup(z):
    """Read a data-only interchange ZIP. Authentication is required separately to restore."""
    entries = _archive_index(z)
    if "library.json" not in entries:
        raise ValueError("未找到素材库索引")
    index = entries["library.json"]
    data = _metadata(z, index)
    if data.get("format") != FORMAT:
        raise ValueError("不支持该素材库版本")
    images = {}
    total = 0
    for item in _objects(data.get("items")):
        for s in _objects(item.get("samples")):
            key = s.get("digest")
            if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
                raise ValueError("样图摘要格式错误")
            info = entries.get(f"icons/{key}.png")
            if not info or info.file_size > MAX_PNG:
                raise ValueError("样图丢失或过大")
            total += info.file_size
            if total > MAX_BYTES:
                raise ValueError("展开的样图超过 512 MiB")
            if key not in images:
                images[key] = z.read(info)
            if hashlib.sha256(images[key]).hexdigest() != s.get("sha256"):
                raise ValueError("样图校验失败")
    return data, images


def _archive(path):
    with zipfile.ZipFile(path) as z:
        entries = _archive_index(z)
        if "library.json" in entries:
            data, images = read_backup(z)
            game_spaces.check(data, allow_unmarked=True)
            for item in data["items"]:
                for sample in item["samples"]:
                    if sample.get("active") is True:
                        yield _entry(sample["digest"]+".png", images[sample["digest"]],
                                     {"kind": "library", "file": path.name}, item)
            return
        if "_raw.json" not in entries:
            raise ValueError("请选择带 _raw.json 的工作包或素材库备份")
        raw = _metadata(z, entries["_raw.json"])
        game_spaces.check(raw.get("meta", {}), allow_unmarked=True)
        total = 0
        for row in _objects(raw.get("details")):
            filename = row.get("图标")
            if row.get("deleted") or not filename:
                continue
            if not is_icon_name(filename):
                raise ValueError("工作包中的图标名称无效")
            info = entries.get("icons/"+filename.casefold()) or entries.get(filename.casefold())
            if not info:
                raise ValueError("工作包缺少图标 "+filename)
            total += info.file_size
            if total > MAX_BYTES:
                raise ValueError("展开的样图超过 512 MiB")
            blob = z.read(info) if info.file_size <= MAX_PNG else b""
            yield _entry(filename, blob, {"kind": "bundle", "file": filename,
                                          "record": str(row.get("id") or "")[:128]}, row)


def preview(path: Path):
    path = Path(path).resolve()
    if not game_spaces.allowed(path, tree=path.is_dir()):
        raise ValueError("请只选择当前空间的素材")
    if path.is_dir() or path.suffix.lower() == ".png":
        iterator = _folder(path)
    elif path.suffix.lower() == ".zip":
        iterator = _archive(path)
    else:
        raise ValueError("请选择透明 PNG、文件夹、工作包或素材库 ZIP")
    entries = []
    try:
        for row in iterator:
            if len(entries) >= MAX_IMAGES:
                raise ValueError("请分批导入，每批最多 4096 张")
            entries.append(row)
    except (zipfile.BadZipFile, csv.Error) as exc:
        raise ValueError("无法读取素材包或名称表") from exc
    if not entries:
        raise ValueError("没有可预览的 PNG")
    return flag_conflicts(entries, [])
