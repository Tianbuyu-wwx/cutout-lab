"""Field inspection and review-only state. No draft participates in delivery or recognition."""
import base64
from collections import defaultdict
from copy import deepcopy
from functools import wraps
import hashlib
from io import BytesIO
import json
import math
import threading
from uuid import uuid4

from flask import request, jsonify
from PIL import Image
import dataset
import field_evidence
import proofdata
import review
from gui.review_api import LOCK, current_rows

OCR_LOCK = threading.Lock()
MAX_PAGE_BYTES = 12 * 1024 * 1024
GUIDE_GROUPS = frozenset(("priority", "draft", "legacy", "identity", "article", "tail", "photo",
                          "missing", "evidence", "fields", "sample", "held", "remaining"))


def assembly_context(row, pages):
    """Only compare original pages. An edit or dictionary hint never supplies identity."""
    def deny(reason):
        return dict(allowed=False, reason=reason)

    if not 1 <= len(pages) <= 24 or row.get("版式") != "万象馆图鉴":
        return deny("仅支持同一条目内的万象馆页面，最多 24 页。")
    group = [row, *pages]
    for page in group:
        name = page.get("名称")
        if any(not isinstance(page.get(k, ""), str) for k in
               ("类别", "学名", "尺寸", "游戏", "game", "版本", "version", "变体", "variant", "科普")):
            return deny("来源记录格式不完整，请逐页检查。")
        if (page.get("处理错误") or page.get("身份字段已修订")
                or not isinstance(name, str) or not name.strip() or name.startswith("未命名")
                or page.get("类别") not in review.ORDERS
                or not isinstance(page.get("编号"), str) or not page["编号"].isdigit()
                or len(page["编号"]) != 3 or page.get("名称来源", "OCR") != "OCR"
                or page.get("原始标题", name) != name):
            return deny("原始名称、类别或编号待核实，请逐页查看。")
    for key, alt in (("名称", ""), ("编号", ""), ("类别", ""), ("游戏", "game"),
                     ("版本", "version"), ("变体", "variant")):
        if (len({p.get(key) or (alt and p.get(alt)) or "" for p in group}) > 1
                or alt and any(p.get(key) and p.get(alt) and p[key] != p[alt] for p in group)):
            return deny("各页的" + key + "不一致，请先检查归属。")
    for key in ("学名", "尺寸"):
        if len({"".join(p[key].split()) for p in group if p.get(key)}) > 1:
            return deny("各页的" + key + "有冲突，请逐页核对。")
    if any(p.get("科普") and p.get("标签页") != "万象科普" for p in pages):
        return deny("存在未核实的科普页签，请逐页查看。")
    if any(len(p.get("科普","")) > 12000 for p in pages):
        return deny("单页文字过长，请逐页查看。")
    names = [row[k] for k in ("类别", "编号", "名称")]
    names.extend(row.get(k) or row.get(alt) for k,alt in (("游戏","game"), ("版本","version"), ("变体","variant")))
    return dict(allowed=True, title=" · ".join(n for n in names if n), remaining=24-len(pages))


def read_extra_page(encoded, row, pages):
    """Decode a user-selected screenshot in memory, never as a local path or a new source."""
    import ocr_museum

    if not isinstance(encoded, str) or not 0 < len(encoded) <= MAX_PAGE_BYTES * 4 // 3:
        raise ValueError("请选取不超过 12 MiB 的完整截图")
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError("无法解码补页图片") from None
    digest = hashlib.sha256(blob).hexdigest()
    if any(p.get("原图摘要") == digest for p in pages):
        raise ValueError("这张截图已在本条来源页中")
    try:
        with Image.open(BytesIO(blob), formats=("PNG", "JPEG", "WEBP")) as im:
            if im.width * im.height > 16777216 or im.width < 640 or im.height < 360 or getattr(im, "is_animated", False):
                raise ValueError
            picture = im.convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, AttributeError):
        raise ValueError("请选取 640×360 以上、最多 1677 万像素的单张 PNG、JPEG 或 WebP 截图") from None
    try:
        reading = ocr_museum.parse(picture)
    except Exception:
        raise ValueError("补页识别失败，请检查截图或使用原文对照") from None
    text = reading.get("科普")
    if (reading.get("标签页") != "万象科普" or not isinstance(text, str)
            or not text.strip() or len(text) > 12000):
        raise ValueError("未识别到万象科普正文，请选择清晰完整的科普页")
    # OCR cannot read the game version. The user verifies that context explicitly
    # before choosing a file. Never fill a conflicting value, even in the preview.
    for key, alt in (("游戏", "game"), ("版本", "version"), ("变体", "variant")):
        if not (reading.get(key) or reading.get(alt)):
            reading[key] = row.get(key) or row.get(alt, "")
    match = assembly_context(row, [*pages, reading])
    if not match["allowed"]:
        raise ValueError("补页未加入。" + match["reason"])
    result = dict(text=text.strip(), digest=digest)
    try:
        import edu_review
        candidate = edu_review.extra_reading(picture, reading)
    except Exception:
        # Optional recognizer support must never discard the visible first reading.
        candidate = None
    if candidate:
        result["addition"] = candidate
    return result


def batch(raw=None):
    key = (raw if raw is not None else dataset.load()).get("meta",{}).get("import_id")
    return key or hashlib.sha256((dataset.DATA/"_raw.json").read_bytes()).hexdigest()


def state():
    path = dataset.DATA/"_review-private.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def store(data):
    with dataset.atomic_path(dataset.DATA/"_review-private.json") as tmp:
        tmp.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")


def active(data):
    if data.get("batch") != batch():
        raise RuntimeError("已切换批次，请重新载入")
    rows = [r for r in current_rows() if proofdata.record_id(r)==data.get("id")]
    if len(rows)!=1 or review.revision(rows[0],dataset.DATA)!=data.get("rev"):
        raise RuntimeError("条目已变更，请先对照现值")
    return rows[0]


def source_value(page,field):
    if field=="学名" and page.get("学名初读"):
        return as_text(page["学名初读"])
    return as_text(page.get("原始标题") if field=="名称" else page.get(field))


def risk(card):
    flags = card["flags"]
    groups = []
    if card.get("binding",{}).get("stale") or card.get("conflicts") or any(
            any(t in f for t in ("冲突","版本","待确认","类别","拆分","错配","未核实")) for f in flags):
        groups.append("身份冲突")
    if card["missing"] or any(any(t in f for t in ("接缝","缺失","缺页","未核实","科普末行疑似截断")) for f in flags):
        groups.append("待补拍")
    if any(any(t in f for t in ("抠","图标","蒙版","前景","触须","边缘","细肢","模型","透明","裁框")) for f in flags):
        groups.append("待精修")
    if flags or card["status"]=="需重核":
        groups.append("待补资料")
    return groups or ["待确认"]


def title_issue(row):
    """Only route unresolved names. Already prefilled names keep their normal review flags."""
    if (row.get("版式") != "万象馆图鉴" or row.get("身份字段已修订")
            or row.get("处理错误") or row.get("名称来源", "OCR") != "OCR"):
        return ""
    pages = row.get("证据页") or [row]
    if len(pages) > 8 or any(not p.get("原图摘要") or p.get("身份字段已修订")
                             or p.get("名称来源", "OCR") != "OCR" for p in pages):
        return ""
    name = row.get("名称") or ""
    if not name or name.startswith("未命名"):
        return "未读出名称"
    if any(p.get("标题估计字数") == len(name)+1 for p in pages):
        return "可能漏字"
    if any(isinstance(p.get("字形复读"), dict) and p["字形复读"].get("读数") not in (None, "", name)
           for p in pages):
        return "字形复读不同"
    return ""


def protected_title(rid, edits, info):
    return (rid in edits.get("__review", {}) or rid in edits.get("__links", {})
            or any(k in edits.get(rid, {}) for k in ("名称", "类别", "编号", "尺寸", "学名"))
            or bool(info.get("draft") or info.get("held")))


def name_edits(meta=None):
    # A broken correction file must not look like an empty set of manual edits.
    path = proofdata.correction_path(meta)
    try:
        edits = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        raise ValueError("无法读取已有更正，请先检查本地记录") from None
    if not isinstance(edits, dict) or any(not isinstance(edits.get(key, {}), dict)
                                          for key in ("__links", "__review")):
        raise ValueError("更正记录格式无效")
    return edits


def name_stamp():
    path = proofdata.correction_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return path, stat.st_ino, stat.st_mtime_ns, stat.st_size


def checked_title(data):
    # One snapshot per lock acquisition. Only the selected row needs its
    # effective revision. Keep the originals unmodified for page verification.
    raw = dataset.load()
    if data.get("batch") != batch(raw):
        raise RuntimeError("已切换批次，请重新载入")
    rid = data["id"]
    rows = raw["details"]
    matches = [r for r in rows if proofdata.record_id(r) == rid]
    if len(matches) != 1 or matches[0].get("deleted"):
        raise RuntimeError("条目已变化，请重新载入")
    source = matches[0]
    meta = raw.get("meta", {})
    edits = name_edits(meta)
    if not isinstance(edits.get(rid, {}), dict):
        raise ValueError("该条更正记录格式无效")
    info = state().get("batches", {}).get(data["batch"], {}).get(rid, {})
    if (protected_title(rid, edits, info) or legacy_name_edit(raw, source, rid, edits)):
        raise RuntimeError("该条已有核对记录、修改或草稿，请回到校对页查看")
    row = deepcopy(source)
    if not row.get("id"):
        row["id"] = rid
    review.effective({"meta":meta, "details":[row]}, edits, proofdata.FIELDS)
    if not title_issue(row) or review.revision(row, dataset.DATA) != data.get("rev"):
        raise RuntimeError("条目已变更，请先对照现值")
    return row, edits, rows, source.get("证据页") or [source]


def legacy_name_edit(raw, source, rid, edits):
    if raw.get("meta", {}).get("import_id") or rid in edits:
        return False
    # Adding an ID entry would shadow every old correction keyed by the OCR name.
    return bool(source and edits.get(source.get("名称")))


def decorate(cards, full=False):
    raw = dataset.load()
    b = batch(raw)
    originals = review.original_rows(raw)
    data = state()
    bucket = data.get("batches",{}).get(b,{})
    edits = proofdata.load_corr()
    strata = defaultdict(list)
    for card in cards:
        rid = card["id"]
        info = bucket.get(rid,{})
        source = originals.get(rid)
        if card.get("museum") and source:
            current = {k: v for k, v, _ in card["fields"]}
            warning = review.legacy_misreads(source, current)
            if warning:
                # Even a saved edit identical to the OCR value requires manual review.
                old = {} if raw.get("meta", {}).get("import_id") else edits.get(source.get("名称"), {})
                saved = edits.get(rid, old)
                warning["clearable"] = [k for k in warning["fields"] if k not in saved]
                card["legacy"] = warning
                card["flags"].insert(0, "旧版疑似误填 · " + "、".join(warning["fields"]))
        if card.get("title_issue") and (protected_title(rid, edits, info) or legacy_name_edit(raw, source, rid, edits)):
            card["title_issue"] = ""
        card.update(batch=b, risks=risk(card), has_draft=bool(info.get("draft")),
                    sampled=info.get("sampled")==card["rev"], held=info.get("held")==card["rev"])
        if card["risks"] == ["待确认"]:
            strata[card["kind"]].append(card)
    if full:
        # Only navigation state. Never expose this as a correction or an approval.
        cursor = data.get("guide")
        if (isinstance(cursor, dict) and cursor.get("batch") == b
                and isinstance(cursor.get("group"), str) and cursor["group"] in GUIDE_GROUPS):
            for card in cards:
                if (card["id"], card["rev"]) == (cursor.get("id"), cursor.get("rev")):
                    card["guide_group"] = cursor["group"]
                    break
        for group in strata.values():
            group.sort(key=lambda c:hashlib.sha256((b+c["id"]).encode()).digest())
            for card in group[:math.ceil(len(group)/10)]:
                card["audit_selected"]=True


def pages_for(rid):
    rows=dataset.load()["details"]
    row=next(r for r in rows if proofdata.record_id(r)==rid)
    return rows,row.get("证据页") or [row]


def as_text(value):
    if isinstance(value,list):
        return "、".join(map(str,value))
    return str(value or "")


def scope(row,field):
    return [row.get("游戏") or row.get("game",""),row.get("类别") or row.get("版式",""),
            row.get("版本") or row.get("version",""),row.get("变体") or row.get("variant",""),
            row.get("编号",""),field]


def register(app, invalidate):
    def route(path):
        def decorate_route(fn):
            @app.post("/api/review/"+path)
            @wraps(fn)
            def api():
                try:
                    data=request.get_json(silent=True)
                    if not isinstance(data,dict):
                        raise ValueError("无效请求")
                    return jsonify(fn(data))
                except RuntimeError as exc:
                    return jsonify(error=str(exc)),409
                except (TypeError, KeyError, IndexError, ValueError, OSError, SyntaxError) as exc:
                    return jsonify(error=str(exc) if isinstance(exc,ValueError) else "无法读取本地记录或原图"),400
            return api
        return decorate_route

    # Only the latest name saved by this process can be undone. The client
    # receives a one-use handle, never authority to supply a previous value.
    last_name = None

    def title_card(row, edits):
        from gui.review_api import card_for
        card = card_for(row, edits.get("__review", {}))
        decorate([card])
        return card

    def undo_name(data):
        nonlocal last_name
        rid = data["id"]
        with LOCK:
            if (not last_name or data.get("token") != last_name["token"]
                    or rid != last_name["id"] or data.get("batch") != last_name["batch"]
                    or data.get("rev") != last_name["rev"]
                    or not last_name["stamp"] or name_stamp() != last_name["stamp"]):
                raise RuntimeError("撤销已失效，请重新查看当前记录")
            row = active(data)
            edits = name_edits()
            entry = edits.get(rid, {})
            if entry.get("名称") != last_name["value"]:
                raise RuntimeError("名称已更新，请重新查看当前记录")
            del entry["名称"]
            if last_name["created"] and not entry:
                del edits[rid]
            info = state().get("batches", {}).get(data["batch"], {}).get(rid, {})
            if protected_title(rid, edits, info):
                raise RuntimeError("已有其他核对或草稿，无法撤销")
            original = dict(row, 名称=last_name["before"])
            if review.revision(original, dataset.DATA) != last_name["previous_rev"]:
                raise RuntimeError("原记录已变化，请重新载入")
            proofdata.save_corr(edits)
            last_name = None
            invalidate()
            return title_card(original, edits)

    @route("name-check")
    def review_name_check(data):
        nonlocal last_name
        op = data.get("op")
        if op not in ("preview", "save", "undo") or not isinstance(data.get("id"), str) or data["id"].startswith("__"):
            raise ValueError("请逐条核对名称")
        if op == "undo":
            return undo_name(data)
        with LOCK:
            row, _, rows, pages = checked_title(data)
        # Read outside the editor lock. Recheck every page on save, including
        # non-primary screenshots, and never use browser-supplied paths.
        if op == "preview":
            previews = [field_evidence.title_preview(p, rows) for p in pages]
            for p, preview in zip(pages, previews):
                if not preview["reading"] and p.get("标题估计字数") and p.get("名称") == row.get("名称"):
                    with OCR_LOCK:
                        preview["gap"] = field_evidence.spelling(p, rows)
        else:
            value = data.get("value")
            if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 64 or not value.isprintable()
                    or value.strip().startswith("未命名") or value.strip() == row.get("名称")):
                raise ValueError("请核对后填写新名称，保留当前值可跳过")
            for page in pages:
                field_evidence.title_preview(page, rows)
        with LOCK:
            row, edits, _, _ = checked_title(data)
            if op == "preview":
                return dict(pages=previews)
            rid = data["id"]
            created = rid not in edits
            edits.setdefault(rid, {})["名称"] = value.strip()
            from gui import change_history
            change_history.save(edits,"快速核名")
            last_name = None
            invalidate()
            updated = title_card(dict(row, 名称=value.strip()), edits)
            last_name = dict(token=uuid4().hex, id=rid, batch=data["batch"], rev=updated["rev"],
                             stamp=name_stamp(), created=created, previous_rev=data["rev"],
                             before=row.get("名称", ""), value=value.strip())
            updated["undo_name"] = last_name["token"]
            return updated

    @route("workspace")
    def review_workspace(data):
        with LOCK:
            row=active(data)
            saved=state()
            if data.get("op") == "guide":
                group = data.get("group")
                if not isinstance(group, str) or group not in GUIDE_GROUPS:
                    raise ValueError("未知审核组")
                saved["guide"] = dict(batch=data["batch"], id=data["id"], rev=data["rev"], group=group)
                store(saved)
                return dict(ok=True)
            info=saved.setdefault("batches",{}).setdefault(data["batch"],{}).setdefault(data["id"],{})
            op=data.get("op")
            if op=="read":
                return dict(draft=info.get("draft"))
            if op=="draft":
                fields=data.get("fields")
                if not isinstance(fields,dict) or any(k not in proofdata.FIELDS or not isinstance(v,str)
                                                     or len(v)>100000 for k,v in fields.items()):
                    raise ValueError("草稿字段无效")
                old=info.get("draft")
                if old and old["token"]!=data.get("take") and (
                        old["rev"]!=data["rev"] or old.get("owner")!=data.get("owner")):
                    raise RuntimeError("另有已保存的草稿，请先查看并处理")
                if fields:
                    info["draft"]=dict(rev=data["rev"],fields=fields,owner=data.get("owner"),
                                       original={k:as_text(row.get(k)) for k in fields},token=uuid4().hex)
                else:
                    info.pop("draft",None)
            elif op=="discard":
                if info.get("draft",{}).get("token")!=data.get("token"):
                    raise RuntimeError("草稿已变化，请重新读取")
                info.pop("draft",None)
            elif op in ("sampled","held") and type(data.get("enabled")) is bool:
                info[op]=data["rev"] if data["enabled"] else ""
            else:
                raise ValueError("未知操作")
            store(saved)
            return dict(ok=True, token=info.get("draft",{}).get("token"))

    @route("edu-page")
    def extra_page(data):
        with LOCK:
            row = active(data)
            _, pages = pages_for(data["id"])
            context = assembly_context(row, pages)
            if not context["allowed"]:
                raise ValueError(context["reason"])
            if not context["remaining"]:
                raise ValueError("同一条目最多 24 页")
            if data.get("sameEdition") is not True:
                raise ValueError("请先核对补页的游戏版本和变体")
        with OCR_LOCK:
            result = read_extra_page(data.get("image"), row, pages)
        with LOCK:
            active(data)
        return result

    @route("edu-compare")
    def compare_pages(data):
        import edu_review
        with LOCK:
            row = active(data)
            _, pages = pages_for(data["id"])
            context = assembly_context(row, pages)
            if not context["allowed"]:
                raise ValueError(context["reason"])
        # Page indices always address the original evidence. Never accept
        # browser-supplied paths, page assignments or OCR values here.
        with OCR_LOCK:
            comparison = edu_review.compare_scroll(pages, punctuation=True)
        with LOCK:
            active(data)
        return dict(comparison=comparison)

    @route("field")
    def review_field(data):
        with LOCK:
            row=active(data)
            field=data.get("field")
            if field not in proofdata.FIELDS:
                raise ValueError("字段无效")
            rows,pages=pages_for(data["id"])
            # Never use corrections as the original transcript.
            matches=[i for i,p in enumerate(pages) if p.get("字段来源",{}).get(field) or p.get(field)]
            warnings=[i for i in matches if field in review.BASIC and review.row_warning(pages[i],field)]
            tails = [i for i in matches if field=="科普" and pages[i].get("科普末行") in ("未读","截断")]
            index=data.get("page",(warnings or [i for i in tails if pages[i]["科普末行"]=="未读"] or matches or [0])[0])
            if type(index) is not int or not 0<=index<len(pages):
                raise ValueError("来源页无效")
            page=pages[index]
            options=[dict(index=i,name=p.get("标签页",""),value=as_text(p.get(field)),row_warning=i in warnings,
                          has_box=bool(p.get("字段来源",{}).get(field) or
                                       (field=="名称" and p.get("字形复读")))) for i,p in enumerate(pages)]
            source=source_value(page,field)
            key=scope(row,field)
            terms=[t for t in state().get("terms",[]) if t["scope"]==key and t["from"]==source]
            result=dict(page=index, options=options, source=source, terms=terms,
                        title_method=page.get("名称来源","") if field=="名称" else "",scope=key)
            if (field=="名称" and row.get("名称来源")=="OCR 字形复读"
                    and row.get("名称复核依据") in ("双字标题核对","多页标题一致","基础和科普页末字一致")):
                result["review_basis"]=row["名称复核依据"]
            if field=="科普":
                result["assembly"]=assembly_context(row,pages)
                for i in tails:
                    options[i]["tail"] = pages[i]["科普末行"]
            if field=="科普" and isinstance(row.get("科普复核"),dict):
                reading=row["科普复核"]
                raw,checked=reading.get("初读"),reading.get("读数")
                if all(isinstance(t,str) and 0<len(t)<=12000 for t in (raw,checked)):
                    result["overlap"]=dict(original=raw,checked=checked,
                                           pages=[o["index"] for o in options if o["value"]])
        # Never hold the editor's lock while the OCR worker runs.
        if data.get("spelling") is True:
            if field!="名称" or row.get("版式")!="万象馆图鉴" or page.get("名称")!=row.get("名称"):
                raise ValueError("当前名称与来源不同，请先看原图")
            with OCR_LOCK:
                result["suggestion"]=field_evidence.spelling(page,rows)
        elif data.get("read") is True:
            with OCR_LOCK:
                result.update(field_evidence.excerpt(page,rows,field,True))
        else:
            try:
                result.update(field_evidence.excerpt(page,rows,field))
                if index in tails:
                    import edu_review
                    result["tail_image"]=edu_review.tail_image(page,rows)
                if field=="名称" and result.get("boxes") and isinstance(page.get("字形复读"),dict):
                    result["second"]=page["字形复读"]
                if field=="学名" and result.get("boxes") and page.get("学名间距复核"):
                    result["spaced"]=as_text(page["学名间距复核"])
                if field=="学名" and result.get("boxes") and row.get("学名跨页复核"):
                    result["spacing_agrees"]=True
                if field=="科普" and result.get("boxes") and page.get("科普页签"):
                    result["navigation"]=as_text(page["科普页签"])
            except (OSError,ValueError,SyntaxError) as exc:
                result["notice"]=str(exc) if isinstance(exc,ValueError) else "无法读取原图"
        with LOCK:
            active(data)
        return result

    @route("terms")
    def review_terms(data):
        with LOCK:
            row=active(data)
            saved=state()
            terms=saved.setdefault("terms",[])
            op=data.get("op")
            if op=="add":
                field=data.get("field")
                index=data.get("page")
                if field not in proofdata.FIELDS:
                    raise ValueError("字段无效")
                _,pages=pages_for(data["id"])
                if type(index) is not int or not 0<=index<len(pages):
                    raise ValueError("来源页无效")
                page=pages[index]
                source=source_value(page,field)
                value=data.get("value")
                key=scope(row,field)
                if not source or not isinstance(value,str) or not value.strip() or len(value)>4096 or value==source:
                    raise ValueError("请先核对并修改原读数")
                if any(t["scope"]==key and t["from"]==source and t["value"]==value for t in terms):
                    raise ValueError("词条已存在")
                terms.append(dict(id=uuid4().hex,scope=key,value=value,enabled=True,
                                  record=data["id"],batch=data["batch"],page=index,**{"from":source}))
            elif op=="clear":
                if data.get("count")!=len(terms):
                    raise RuntimeError("词典已变化，请重新核对")
                terms.clear()
            elif op in ("toggle","remove"):
                term=next((t for t in terms if t["id"]==data.get("term")),None)
                if not term:
                    raise ValueError("词条已不存在")
                if op=="remove":
                    terms.remove(term)
                else:
                    term["enabled"]=not term["enabled"]
            elif op=="list":
                return dict(terms=terms)
            else:
                raise ValueError("未知词典操作")
            store(saved)
            return dict(ok=True)
