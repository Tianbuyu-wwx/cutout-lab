"""Field inspection and review-only state. No draft participates in delivery or recognition."""
from collections import defaultdict
from functools import wraps
import hashlib
import json
import math
import threading
from uuid import uuid4

from flask import request, jsonify
import dataset
import field_evidence
import proofdata
import review
from gui.review_api import LOCK, current_rows

OCR_LOCK = threading.Lock()


def batch():
    key = dataset.load().get("meta",{}).get("import_id")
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
    if card["missing"] or any(any(t in f for t in ("接缝","缺失","缺页","未核实")) for f in flags):
        groups.append("待补拍")
    if any(any(t in f for t in ("抠","图标","蒙版","前景","触须","边缘","细肢","模型","透明","裁框")) for f in flags):
        groups.append("待精修")
    if flags or card["status"]=="需重核":
        groups.append("待补资料")
    return groups or ["待确认"]


def decorate(cards, full=False):
    b = batch()
    data = state()
    bucket = data.get("batches",{}).get(b,{})
    strata = defaultdict(list)
    for card in cards:
        rid = card["id"]
        info = bucket.get(rid,{})
        card.update(batch=b, risks=risk(card), has_draft=bool(info.get("draft")),
                    sampled=info.get("sampled")==card["rev"], held=info.get("held")==card["rev"])
        if card["risks"] == ["待确认"]:
            strata[card["kind"]].append(card)
    if full:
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


def register(app):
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

    @route("workspace")
    def review_workspace(data):
        with LOCK:
            row=active(data)
            saved=state()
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
            index=data.get("page",(warnings or matches or [0])[0])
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
