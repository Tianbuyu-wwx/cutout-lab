"""Manual asset organization and local Wiki handoff receipts. No network writes."""
from datetime import datetime
import base64
import json
from uuid import uuid4

from flask import jsonify,request

import asset_tools as at
import dataset
import delivery
import library
import proofdata
import review
from gui import review_api, field_api, library_api

TEMPLATE = "local-1"
TEMPLATES = {k:dict(version=TEMPLATE,verified=False,checked=None,order=list(v),
                    picks=[x for x in v if x in review.PICKS])
             for k,v in {**review.ORDERS,"其他":review.OTHER}.items()}


def state():
    batch=field_api.batch()
    target=dataset.DATA/("_assets-"+at.digest(batch)[:24]+".json")
    return target,json.loads(target.read_text("utf8")) if target.exists() else {}


def persist(path,body):
    body["token"]=uuid4().hex
    with dataset.atomic_path(path) as tmp:
        tmp.write_text(json.dumps(body,ensure_ascii=False),"utf8")
    return body["token"]


def status(data,rid,rev,confirmed):
    events=data.get("events",{}).get(rid,[])
    if not events:
        return "待录入"
    last=events[-1]
    if last["status"]=="待录入":
        return "待录入"
    if not confirmed or rev!=last["rev"] or last["template"]!=TEMPLATE:
        return "待返工"
    return last["status"]


def event(data,rid,rev,label,**extra):
    data.setdefault("events",{}).setdefault(rid,[]).append(dict(status=label,rev=rev,template=TEMPLATE,
        at=datetime.now().isoformat(timespec="seconds"),**extra))


def no_edu(data,rid,rev):
    return data.get("no_edu",{}).get(rid)==rev


def preview_delivery(rows,spec,kind,naming,private):
    refs=[dict(id=k["id"],rev=k["rev"]) for k in spec]
    source=delivery.source_index(kind)
    if kind=="wiki":
        edits=proofdata.load_corr()
        library_api.add_bindings(refs,edits)
    results=[]
    for row,card in zip(rows,refs,strict=True):
        rid,rev=card["id"],card["rev"]
        skip=no_edu(private,rid,rev)
        try:
            if card.get("binding",{}).get("stale"):
                raise ValueError("请核对失效关联")
            if kind=="wiki" and row.get("字段冲突"):
                corr=edits.get(rid,{})
                unresolved=[k for k in row["字段冲突"] if not str(corr.get(k,"")).strip()]
                if unresolved:
                    raise ValueError("多页冲突待核 "+"、".join(unresolved))
            paths,_=delivery.prepare([row],kind,naming,source=source,exemptions={rid} if skip else set())
            delivery.clean_png(paths[0])
            note="可交付"
            if kind=="wiki" and row.get("版式")=="万象馆图鉴":
                note+=" · 手选项请在网页核对"
                if skip:
                    note+=" · 科普不适用"
            results.append(dict(id=rid,ready=True,note=note))
        except (ValueError,OSError,SyntaxError) as exc:
            results.append(dict(id=rid,ready=False,note=str(exc) if isinstance(exc,ValueError) else "图片缺失或损坏"))
    return results


def dispatch_delivery(data,rows,dest):
    location,private=state()
    kind,naming=data.get("kind"),data.get("naming","name")
    spec=data["rows"]
    report=preview_delivery(rows,spec,kind,naming,private)
    if data.get("preview") is True:
        return dict(items=report,template=TEMPLATE,verified=False,token=private.get("token",""))
    if "token" in data and data["token"]!=private.get("token",""):
        raise library.StaleRevision("录入设置有变化，请重新核对")
    for r in report:
        if not r["ready"]:
            raise ValueError(r["note"])
    exemptions={r["id"] for r in spec if no_edu(private,r["id"],r["rev"])}
    path=delivery.create(rows,kind,naming,dest,exemptions=exemptions)
    warning=""
    try:
        import hashlib
        with path.open("rb") as stream:
            checksum=hashlib.file_digest(stream,"sha256").hexdigest()
        private.setdefault("deliveries",[]).append(dict(kind=kind,sha256=checksum,items=spec,
            at=datetime.now().isoformat(timespec="seconds"),template=TEMPLATE))
        if kind=="wiki":
            for entry in spec:
                if status(private,entry["id"],entry["rev"],True)!="已录入":
                    event(private,entry["id"],entry["rev"],"已准备",sha256=checksum)
        persist(location,private)
    except OSError:
        warning="交付包已保存，本地回执写入失败"
    return dict(path=str(path),count=len(rows),warning=warning)


def handle(data,invalidate):
    action=data["action"]
    batch=field_api.batch()
    if data.get("batch")!=batch:
        raise library.StaleRevision("请返回当前工作批次")
    path,local=state()
    token=local.get("token","")
    if action in ("mark","no_edu","receipt"):
        rid,rev=data["id"],data["rev"]
        r=library_api.selected([data],confirmed=action!="receipt")[0]
        confirmed=proofdata.load_corr().get("__review",{}).get(rid)==rev
        if action!="receipt" and "event_token" in data and token!=data["event_token"]:
            raise library.StaleRevision("其他窗口已更新录入记录，请重新打开")
        if action=="mark":
            label=data["status"]
            if label not in ("已录入","待录入","待返工"):
                raise ValueError("录入状态无效")
            event(local,rid,rev,label,manual=True)
            token=persist(path,local)
        elif action=="no_edu":
            if r.get("版式")!="万象馆图鉴" or r.get("科普") or r.get("学名"):
                raise ValueError("当前记录不是缺科普的万象馆条目")
            old=local.setdefault("no_edu",{})
            if data.get("value") is True:
                old[rid]=rev
            else:
                old.pop(rid,None)
            if status(local,rid,rev,confirmed) in ("已准备","已录入"):
                event(local,rid,rev,"待返工",manual=True)
            token=persist(path,local)
        return dict(status=status(local,rid,rev,confirmed),template=TEMPLATE,token=token,
                    events=local.get("events",{}).get(rid,[])[-20:],no_edu=no_edu(local,rid,rev))
    selected=data["rows"]
    items=library_api.selected(selected,confirmed=action in ("preview_export","export"))
    rows={proofdata.record_id(r):r for r in items}
    ids=set(rows)
    corr=proofdata.load_corr()
    if action=="open":
        receipts={r["id"]:status(local,r["id"],r["rev"],corr.get("__review",{}).get(r["id"])==r["rev"])
                  for r in selected}
        return dict(token=token,draft=local.get("draft",{}),groups=local.get("groups"),
                    undo=bool(corr.get("__asset_undo")),receipts=receipts,templates=TEMPLATES,
                    deliveries=local.get("deliveries",[])[-10:])
    if data.get("token","")!=token:
        raise library.StaleRevision("整理记录有变化，请重新打开")
    if action=="inspect_groups":
        return at.groups(rows)
    if action=="groups":
        local["groups"]=at.group_edits(data["groups"],ids) if data.get("groups") is not None else None
        return dict(token=persist(path,local))
    if action in ("draft","plan","rename"):
        if len(rows)!=sum(1 for _ in review_api.current_rows()):
            raise ValueError("请在完整批次中配对")
        plan=at.pairing(data["lines"],data["pairs"],ids)
        if action=="draft":
            local["draft"]=plan
            return dict(token=persist(path,local))
        changes=at.plan_names(rows,plan)
        if action=="plan":
            return dict(changes=changes,fingerprint=at.digest(changes))
        if not changes or any(c["error"] for c in changes) or data["fingerprint"]!=at.digest(changes):
            raise ValueError("配对有冲突或已变化，请重新预览")
        undo={}
        stable={r.get("id") for r in dataset.load()["details"]}
        for change in changes:
            rid=change["id"]
            if rid not in stable:
                raise ValueError("旧记录没有稳定标识，请先重新处理")
            if change["name"]==change["before"]:
                continue
            edit=corr.setdefault(rid,{})
            undo[rid]=dict(before=edit.get("名称"),after=change["name"],line=change["line"])
            edit["名称"]=change["name"]
            corr.get("__review",{}).pop(rid,None)
        if not undo:
            raise ValueError("没有变更")
        for row in review.effective(dataset.load(),corr,proofdata.FIELDS)["details"]:
            k=proofdata.record_id(row)
            if k in undo:
                undo[k]["rev"]=review.revision(row,dataset.DATA)
        corr["__asset_undo"]=dict(batch=batch,changes=undo)
        proofdata.save_corr(corr)
        invalidate()
        return dict(count=len(undo))
    if action=="undo":
        record=corr.get("__asset_undo",{})
        if record.get("batch")!=batch or not record.get("changes"):
            raise ValueError("没有可撤销的改名")
        for k,change in record["changes"].items():
            if (k not in rows or review.revision(rows[k],dataset.DATA)!=change["rev"]
                    or corr.get(k,{}).get("名称")!=change["after"]):
                raise library.StaleRevision("改名后又有修订，请逐条核实")
            if change["before"] is None:
                corr[k].pop("名称",None)
            else:
                corr[k]["名称"]=change["before"]
            corr.get("__review",{}).pop(k,None)
        corr.pop("__asset_undo")
        proofdata.save_corr(corr)
        invalidate()
        return dict(count=len(record["changes"]))
    if action in ("preview_export","export"):
        opts=data["options"]
        fingerprint=at.digest([selected,opts,batch])
        if action=="preview_export":
            manifest=[]
            for raw,info in at.render_plan(items,opts,batch):
                if len(manifest)<6:
                    from PIL import Image
                    import io
                    im=Image.open(io.BytesIO(raw))
                    im.thumbnail((128,128))
                    buf=io.BytesIO()
                    im.save(buf,format="PNG")
                    info["thumb"]=base64.b64encode(buf.getvalue()).decode()
                manifest.append(info)
            return dict(files=manifest,fingerprint=fingerprint)
        if data.get("fingerprint")!=fingerprint:
            raise ValueError("导出选项已变化，请重新预览")
        saved,manifest=at.export(items,opts,batch,library_api.downloads())
        return dict(path=str(saved),count=len(manifest))
    raise ValueError("未知操作")


def register(app,exclusive,invalidate):
    @app.post("/api/assets")
    @exclusive
    @library_api.guarded
    def organize():
        with review_api.LOCK:
            return jsonify(handle(library_api.request_body(),invalidate))
