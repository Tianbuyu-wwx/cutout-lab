"""Revision checked mask editing. Store new PNGs first and publish the index last."""
import base64
import hashlib
import io
import json
import re
from uuid import uuid4

import numpy as np
from flask import jsonify, request
from PIL import Image

import dataset
import field_evidence
import mask_edit
import icon_repair
import proofdata
import originals
from gui import field_api, review_api


def png_data(image):
    buf=io.BytesIO()
    image.save(buf,format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def file_hash(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def subject(data):
    row=field_api.active(data)
    raw=dataset.load()
    rec=next(r for r in raw["details"] if proofdata.record_id(r)==data["id"])
    name=rec.get("图标")
    if not dataset.is_icon_name(name):
        raise ValueError("没有可编辑的成品")
    path=dataset.DATA/name
    if path.is_symlink():
        raise ValueError("请使用独立的本地图标")
    with Image.open(path) as im:
        if im.format!="PNG" or max(im.size)>2048:
            raise ValueError("仅支持最长边不超过 2048 的 PNG")
        icon=im.convert("RGBA")
    return raw,rec,icon


def aligned(raw,rec,size):
    blob=field_evidence.read_bytes(rec,raw["details"])
    with Image.open(io.BytesIO(blob)) as original:
        if original.width*original.height>32*1024*1024:
            raise ValueError("原图过大")
        return mask_edit.project(original.convert("RGB"),rec.get("cutout",{}),size)


def companion_icons(raw,rec):
    """Only verified pages already attached to this entry, with matching labels."""
    identity=tuple(rec.get(key) for key in ("名称","编号","类别"))
    if not all(isinstance(x,str) and x.strip() for x in identity) or not rec.get("原图摘要"):
        return []
    def same_scope(page):
        for key,alias in (("游戏","game"),("版本","version"),("变体","variant")):
            a,b=((r.get(key) or "",r.get(alias) or "") for r in (rec,page))
            if (any(x and y and x!=y for x,y in (a,b)) or (a[0] or a[1])!=(b[0] or b[1])):
                return False
        return True
    seen={rec["原图摘要"]}
    views=[]
    for page in (rec.get("证据页") or [])[:16]:
        if not isinstance(page,dict) or tuple(page.get(k) for k in ("名称","编号","类别"))!=identity:
            continue
        if not same_scope(page):
            continue
        digest=page.get("原图摘要")
        name=page.get("图标")
        if not isinstance(digest,str) or not digest or digest in seen or not dataset.is_icon_name(name):
            continue
        path=dataset.DATA/name
        if path.is_symlink() or path.name==rec.get("图标"):
            continue
        try:
            if hashlib.sha256(field_evidence.read_bytes(page,raw["details"])).hexdigest()!=digest:
                continue
            with Image.open(path) as image:
                if image.format!="PNG" or max(image.size)>1024:
                    continue
                views.append(image.convert("RGBA"))
                seen.add(digest)
        except (OSError,ValueError,TypeError,Image.DecompressionBombError):
            continue
        if len(views)==4:
            break
    return views


def proposal(raw,rec,icon,code):
    meta=rec.get("cutout") or {}
    if code=="multi":
        source=aligned(raw,rec,icon.size)
        outcome=icon_repair.consensus(icon,companion_icons(raw,rec),source,
                                      (meta.get("geometry") or {}).get("placed"))
        if not outcome:
            raise ValueError("可用帧不足、姿态差异过大或没有一致的局部修复证据。已保留单帧。")
        image,count,box,pixels=outcome
        return image,dict(why=f"{count+1} 帧局部对照",box=box,pixels=pixels)
    notes,choices=icon_repair.inspect(icon,meta)
    if not isinstance(code,str) or code not in choices:
        raise ValueError("当前图标没有这一项返修建议")
    return choices[code],next(row for row in notes if row.get("proposal")==code)


def previous_record(raw,rec,data):
    token=rec.get("mask_edit","")
    if not isinstance(token,str) or not re.fullmatch("[a-f0-9]{32}",token):
        raise ValueError("没有可撤销的保存")
    history=dataset.DATA/"_brush"
    path=history/(token+".json")
    if history.is_symlink() or path.is_symlink():
        raise ValueError("请使用独立的蒙版历史文件")
    old=json.loads(path.read_bytes())
    previous=old["record"]
    if (old["id"]!=data["id"] or old["batch"]!=raw["meta"].get("import_id","")
            or old["saved"]!=rec or not dataset.is_icon_name(previous.get("图标"))
            or (dataset.DATA/previous["图标"]).is_symlink()
            or file_hash(dataset.DATA/previous["图标"])!=old["sha"]
            or file_hash(dataset.DATA/rec["图标"])!=old["current_sha"]):
        raise RuntimeError("历史版本或文件已变化，无法撤销")
    return previous


def history_preview(raw,rec,icon,data):
    from gui import change_history
    scope=field_api.state().get("batches",{}).get(data["batch"],{})
    if scope.get(data["id"],{}).get("draft"):
        raise RuntimeError("有未处理的校对草稿，请先核对")
    if data.get("token")!=rec.get("mask_edit") or data.get("guard")!=change_history.mask_guard():
        raise RuntimeError("成品或校对记录已变化，请刷新后重新预览")
    previous=previous_record(raw,rec,data)
    receipt=change_history.digest([previous,file_hash(dataset.DATA/previous["图标"])])
    if data["op"]=="history-undo":
        if receipt!=data.get("receipt"):
            raise RuntimeError("预览已过期，请重新对照历史图标")
        return
    before=icon.copy()
    before.thumbnail((360,360))
    with Image.open(dataset.DATA/previous["图标"]) as image:
        if image.format!="PNG" or max(image.size)>2048:
            raise ValueError("历史图标格式或尺寸不符")
        after=image.convert("RGBA")
    after.thumbnail((360,360))
    return dict(current=png_data(before),previous=png_data(after),receipt=receipt)


def publish(raw,rec,icon,data,undo=False):
    history=dataset.DATA/"_brush"
    if undo:
        previous=previous_record(raw,rec,data)
        rec.clear()
        rec.update(previous)
    else:
        history.mkdir(exist_ok=True)
        token=uuid4().hex
        previous=dict(rec)
        target="mask-"+token+".png"
        dataset.write_icon(icon,dataset.DATA/target)
        rec.update({"图标":target,"mask_edit":token,"fixed":True})
        item=dict(id=data["id"],batch=raw["meta"].get("import_id",""),record=previous,saved=rec,
                  sha=file_hash(dataset.DATA/previous["图标"]),current_sha=file_hash(dataset.DATA/target),
                  strokes=data.get("strokes",[]))
        with dataset.atomic_path(history/(token+".json")) as tmp:
            tmp.write_text(json.dumps(item,ensure_ascii=False),encoding="utf-8")
    dataset.save(raw["details"],raw["captures"],source=raw["meta"].get("source",""),
                 import_id=raw["meta"].get("import_id",""))


def register(app,compute,tpl,exclusive,invalidate):
    # One revision-specific, optional candidate. A new request invalidates the old one.
    last={}

    @app.post("/api/mask")
    @exclusive
    def mask_action():
        data=request.get_json(silent=True)
        if not isinstance(data,dict):
            return jsonify(error="请指定有效条目"),400
        try:
            with review_api.LOCK:
                raw,rec,icon=subject(data)
                op=data.get("op")
                meta=rec.get("cutout") or {}
                if op=="open":
                    try:
                        layer=png_data(aligned(raw,rec,icon.size))
                    except (OSError,ValueError,TypeError,KeyError):
                        layer=None
                    notes,_=icon_repair.inspect(icon,meta)
                    return jsonify(icon=png_data(icon),source=layer,risks=mask_edit.risks(icon),
                                   diagnostics=notes,multi=bool(layer and max(icon.size)<=1024 and len(rec.get("证据页") or [])>=3),
                                   trace=meta.get("trace"),coverage=meta.get("contrast_coverage"),
                                   undo=bool(rec.get("mask_edit")))
                if op=="plan":
                    code=data.get("code")
                    result,info=proposal(raw,rec,icon,code)
                    field_api.active(data)
                    last.clear()
                    last.update(id=data["id"],rev=data["rev"],batch=data["batch"],token=uuid4().hex,
                                plan=result,code=code)
                    changes=np.any(np.asarray(result)!=np.asarray(icon),axis=2)
                    first=int(np.argmax(changes))
                    y,x=divmod(first,icon.width)
                    return jsonify(icon=png_data(result),info=info,token=last["token"],
                                   changed=int(changes.sum()),focus=[x,y])
                if op in ("history-preview","history-undo"):
                    preview=history_preview(raw,rec,icon,data)
                    if op=="history-preview":
                        return jsonify(**preview)
                if op in ("undo","history-undo"):
                    publish(raw,rec,None,data,True)
                    last.clear()
                    invalidate()
                    return jsonify(ok=True)
                if op in ("preview","apply"):
                    candidate=None
                    strokes=data.get("strokes",[])
                    if not isinstance(strokes,list) or not all(isinstance(s,dict) for s in strokes):
                        raise ValueError("笔迹无效")
                    base=icon
                    if any(s.get("mode")=="repair" for s in strokes):
                        if (len(strokes)>100 or strokes[0].get("mode")!="repair" or "plan" not in last or
                                (last["token"],last["id"],last["batch"],last["rev"],last["code"])!=(
                                    data.get("token"),data["id"],data["batch"],data["rev"],strokes[0].get("code"))):
                            raise RuntimeError("返修预览已失效，请重新生成")
                        base=last["plan"]
                        if op=="apply":
                            fresh,_=proposal(raw,rec,icon,last["code"])
                            if fresh.tobytes()!=base.tobytes():
                                raise RuntimeError("来源或候选已变化，请重新生成")
                        strokes=strokes[1:]
                    if any(s.get("mode")=="replace" for s in strokes):
                        if "mask" not in last or (last["token"],last["id"],last["batch"],last["rev"])!=(
                               data.get("token"),data["id"],data["batch"],data["rev"]):
                            raise RuntimeError("候选蒙版已失效，请重新获取")
                        candidate=last["mask"]
                    source=None
                    if any(s.get("mode") in ("add","replace","soften","color") for s in strokes):
                        try:
                            source=aligned(raw,rec,icon.size)
                        except (OSError,ValueError):
                            if any(s.get("mode")!="soften" for s in strokes):
                                raise ValueError("无法核验原图，不能恢复或替换蒙版")
                    result=mask_edit.render(base,strokes,source=source,candidate=candidate,
                                            footprint=meta.get("geometry",{}).get("placed"))
                    changed=int(np.count_nonzero(np.any(np.asarray(result)!=np.asarray(icon),axis=2)))
                    if op=="preview":
                        return jsonify(icon=png_data(result),changed=changed)
                    if not changed:
                        raise ValueError("没有像素变化，请调整笔迹或检查背景")
                    field_api.active(data)
                    publish(raw,rec,result,data)
                    last.clear()
                    invalidate()
                    return jsonify(changed=changed)
                if op!="candidate" or data.get("mode") not in ("single_ben2","single_lite","single_u2"):
                    raise ValueError("候选模型无效")
                source,original=originals.read(rec, rows=raw["details"])
                with Image.open(io.BytesIO(original)) as im:
                    source_size=im.size
                    if im.width*im.height>32*1024*1024:
                        raise ValueError("原图过大")
                    mask_edit.geometry(meta,source_size,icon.size)
            # Child process owns the model. Confirm both revision and original again on return.
            _,alpha,other=compute({"file":str(source),"tpl":tpl(rec),"digest":hashlib.sha256(original).hexdigest()},None,data["mode"],None,.8,512)
            with review_api.LOCK:
                field_api.active(data)
                if field_evidence.read_bytes(rec,raw["details"])!=original:
                    raise RuntimeError("推理期间原图有变动")
                l,t,r,b=mask_edit.box_of(other["crop_box"],source_size)
                if alpha.shape!=(b-t,r-l):
                    raise ValueError("候选蒙版尺寸不匹配")
                crop=meta["crop_box"]
                if l>crop[0] or t>crop[1] or r<crop[2] or b<crop[3]:
                    raise ValueError("候选裁框没有覆盖原裁框，已保留现有成品")
                plane=Image.new("L",source_size)
                plane.paste(Image.fromarray(np.rint(alpha*255).astype("uint8")),(l,t))
                projected=mask_edit.project(plane,meta,icon.size)
                last.clear()
                last.update(id=data["id"],rev=data["rev"],batch=data["batch"],token=uuid4().hex,mask=projected)
                return jsonify(mask=png_data(projected),token=last["token"],ms=other.get("total_ms"))
        except RuntimeError as exc:
            return jsonify(error=str(exc)),409
        except (ValueError,OSError,TypeError,IndexError,KeyError,Image.DecompressionBombError) as exc:
            return jsonify(error=str(exc) if isinstance(exc,ValueError) else "成品或历史版本不可用，请核对原图与备份"),400
