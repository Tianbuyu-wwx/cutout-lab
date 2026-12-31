"""Read-only open-set retrieval. A candidate is never a binding or a write request."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import unicodedata

import numpy as np

from image_features import extract, unpack


RULE_VERSION = 2
MAX_DISTANCE = .15
MAX_RATIO = .50
MAX_POSES = 5
MIN_SHAPE = .65
MAX_TEXTURE = .14


def _text(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _names(row):
    aliases = row.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    return {_text(n) for n in (row["name"], *aliases) if _text(n)}


def _compare(a, b):
    """Soft IoU and mean local colour error on common foreground. No background votes."""
    overlap = np.minimum(a[:, :, 3], b[:, :, 3])
    union = np.maximum(a[:, :, 3], b[:, :, 3]).sum()
    weight = float(overlap.sum())
    if not weight:
        return 0., 1.
    error = np.abs(a[:, :, :3] - b[:, :, :3]).mean(axis=2)
    return float(weight / union), float((overlap * error).sum() / weight)


@dataclass
class _Index:
    rows: list
    hist: np.ndarray
    patches: list
    digest_owners: dict
    name_owners: dict


def prepare_references(references):
    """Precompute one immutable-in-use index for a batch. Input rows are already scoped to a game."""
    if isinstance(references, _Index):
        return references
    poses = defaultdict(dict)
    owners = defaultdict(set)
    names = defaultdict(set)
    for row in references:
        if not row.get("active", True) or not row.get("trusted", True):
            continue
        item_id = row["item_id"]
        feature = row["feature"]
        if feature["empty"] or feature["opaque"]:
            continue
        owners[feature["digest"]].add(item_id)
        for name in _names(row):
            names[name].add(item_id)
        poses[item_id].setdefault(feature["digest"], row)

    rows, hists, patches = [], [], []
    for variants in poses.values():
        # A burst of almost-identical frames must not dominate a different item.
        ordered = sorted(variants.values(), key=lambda row: (
            bool(row["feature"]["issues"]), str(row.get("sample_id", ""))))
        for row in ordered[:MAX_POSES]:
            hist, patch = unpack(row["feature"])
            rows.append(row)
            hists.append(hist)
            patches.append(patch)
    return _Index(rows, np.asarray(hists), patches, dict(owners), dict(names))


def inspect_references(references):
    """Explain what the normal index uses. Diversity suggestions never change its ranking."""
    index = prepare_references(references)
    selected = {r["sample_id"] for r in index.rows}
    groups = defaultdict(list)
    result = {}
    for r in references:
        sid, ft = r["sample_id"], r["feature"]
        issues = list(ft["issues"])
        if len(index.digest_owners.get(ft["digest"], ())) > 1:
            issues.append("多个物品共图")
        if any(len(index.name_owners.get(n, ())) > 1 for n in _names(r)):
            issues.append("名称或别名冲突")
        result[sid] = dict(selected=sid in selected, issues=issues, representative=False)
        if not issues and not ft["empty"] and not ft["opaque"]:
            groups[r["item_id"]].append((sid, unpack(ft)[1]))

    for poses in groups.values():
        # Farthest-first from the first approved clean pose. Compare each remaining
        # image against all retained poses, never promote a chain of near copies.
        nearest = {sid: float("inf") for sid, _ in poses}
        for _ in range(MAX_POSES):
            if not nearest:
                break
            chosen = max(nearest, key=nearest.get)
            result[chosen]["representative"] = True
            nearest.pop(chosen)
            patch = next(p for sid, p in poses if sid == chosen)
            for sid, other in poses:
                if sid not in nearest:
                    continue
                shape, texture = _compare(patch, other)
                if shape >= .97 and texture <= .015:
                    result[sid]["similar_to"] = chosen
                    nearest.pop(sid)
                else:
                    nearest[sid] = min(nearest[sid], 1-shape+2*texture)
    return result


def _conflicts(evidence, row):
    problems = []
    for key, label in (("category", "类别"), ("number", "编号"), ("size", "尺寸"),
                       ("latin", "学名"), ("version", "version")):
        original, reference = _text(evidence.get(label)), _text(row.get(key))
        if key == "latin" and reference and evidence.get("学名初读"):
            if _text(evidence["学名初读"]) != reference:
                problems.append("学名初读不一致")
                continue
        if not original or not reference:
            continue
        if key == "number" and original.isdecimal() and reference.isdecimal():
            original, reference = original.lstrip("0"), reference.lstrip("0")
        if original != reference:
            problems.append(("游戏版本" if key == "version" else label) + "不一致")
    return problems


def has_collection(row):
    return any(p.get("收藏栏") or p.get("标签页") == "收藏纪录"
               for p in (row, *(row.get("证据页") or [])) if isinstance(p, dict))


def has_reread(row):
    return bool(row.get("字形复读") or row.get("名称来源") == "OCR 字形复读"
                or any(p.get("字形复读") for p in row.get("证据页") or []))


def _title(evidence):
    if (evidence.get("名称来源") != "OCR" or has_reread(evidence)
            or evidence.get("版式") not in ("万象馆图鉴", "圆形图标详情", "大图标图鉴")
            or evidence.get("name_suspect") or evidence.get("处理错误")):
        return ""
    title = _text(evidence.get("名称"))
    return "" if title.startswith(("未命名", "屏幕截图")) else title


def match(query, references, evidence=None, *, verified_title=""):
    """Rank up to three distinct items. Even exact pixels require separate identity evidence."""
    feature = query if isinstance(query, dict) else extract(query)
    hist, patch = unpack(feature)
    evidence = evidence or {}
    candidates = []
    ratio = None

    def result(status, reason, issues=()):
        return {"status": status, "reason": reason, "issues": list(issues),
                "candidates": candidates, "ratio": ratio}

    if has_collection(evidence):
        return result("insufficient", "个人纪录不参与推荐，请改用基础信息或万象科普页")
    if feature["issues"]:
        return result("poor", "请先检查图片：" + "、".join(feature["issues"]), feature["issues"])
    index = prepare_references(references)
    if not index.rows:
        return result("empty", "当前范围还没有已核准的参考图")
    # Rank using colour only. Shape, local pattern and the original title can veto a
    # result but cannot promote a weak runner-up after the first one failed.
    distances = np.square(index.hist - hist).sum(axis=1)
    seen = set()
    winner = None
    for i in np.argsort(distances, kind="stable"):
        row = index.rows[i]
        if row["item_id"] in seen:
            continue
        seen.add(row["item_id"])
        if winner is None:
            winner = row
        shape, texture = _compare(patch, index.patches[i])
        candidates.append({"item_id": row["item_id"], "sample_id": row.get("sample_id"),
                           "name": row["name"], "distance": float(distances[i]),
                           "shape": shape, "texture": texture})
        if len(candidates) == 3:
            break
    first = candidates[0]
    if len(candidates) > 1 and candidates[1]["distance"] > 0:
        ratio = first["distance"] / candidates[1]["distance"]
    if first["distance"] > MAX_DISTANCE:
        return result("unknown", "没有足够相似的参考图，可新建物品或暂存")
    if (len(index.digest_owners.get(feature["digest"], ())) > 1
            or len(index.digest_owners[winner["feature"]["digest"]]) > 1):
        return result("ambiguous", "多个物品共用图标，需核对标题和版本")
    if len(candidates) < 2:
        return result("insufficient", "只有一个参考物品，无法比较相对差异")
    if ratio is None or ratio >= MAX_RATIO:
        return result("ambiguous", "多个物品外观相似，第一名优势不足")
    if winner["feature"]["issues"]:
        return result("insufficient", "参考图本身存在疑点，请人工对照", winner["feature"]["issues"])
    problems = _conflicts(evidence, winner)
    if first["shape"] < MIN_SHAPE:
        problems.append("轮廓不符")
    if first["texture"] > MAX_TEXTURE:
        problems.append("局部花纹或配色不符")
    if evidence.get("名称来源") == "模板裁图":
        return result("insufficient", "模板选区与手填文字不能证明身份，请手动核实")
    if evidence.get("名称来源") == "格图位置":
        return result("insufficient", "格子位置不能证明身份，请查看原图并手动核对")
    if has_reread(evidence):
        return result("insufficient", "字形复读仅供校对，请按原图确认身份")
    title = _title(evidence) or _text(verified_title)
    if title and title not in _names(winner):
        problems.append("原始标题不符")
    if problems:
        return result("conflict", "请核对：" + "、".join(problems), problems)
    if not title:
        return result("insufficient", "仅有外观相似，缺少独立原始标题核对")
    if len(index.name_owners.get(title, ())) != 1:
        return result("ambiguous", "名称或别名对应多个物品，需人工选择")
    if bool(_text(winner.get("version"))) != bool(_text(evidence.get("version"))):
        return result("insufficient", "无法核对游戏版本")
    if evidence.get("疑点"):
        return result("insufficient", "来源记录仍有疑点，请先核查")
    return result("candidate", "原始标题、颜色、轮廓和局部外观一致，需手动核对")


def group_queries(queries):
    """Conservative side-by-side review only. No transitive A~B~C auto-merging."""
    buckets = []
    used = set()
    for item in queries:
        rid = item["id"]
        feature = item["feature"]
        if rid in used or feature["issues"]:
            continue
        used.add(rid)
        hist, patch = unpack(feature)
        for group in buckets:
            for _, old_hist, old_patch in group:
                if np.square(hist - old_hist).sum() > .075:
                    break
                shape, texture = _compare(patch, old_patch)
                if shape < .80 or texture > .085:
                    break
            else:
                group.append((rid, hist, patch))
                break
        else:
            buckets.append([(rid, hist, patch)])
    return [[rid for rid, _, _ in group] for group in buckets if len(group) > 1]
