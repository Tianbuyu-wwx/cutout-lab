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
import proofdata
import title_evidence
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


def publish(raw,rec,icon,data,undo=False):
    history=dataset.DATA/"_brush"
    if undo:
        token=rec.get("mask_edit","")
        if not re.fullmatch("[a-f0-9]{32}",token):
            raise ValueError("没有可撤销的保存")
        old=json.loads((history/(token+".json")).read_text("utf-8"))
        previous=old["record"]
        if (old["id"]!=data["id"] or old["batch"]!=raw["meta"].get("import_id","")
                or old["saved"]!=rec or not dataset.is_icon_name(previous.get("图标"))
                or file_hash(dataset.DATA/previous["图标"])!=old["sha"]
                or file_hash(dataset.DATA/rec["图标"])!=old["current_sha"]):
            raise RuntimeError("历史版本或文件已变化，无法撤销")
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
                    return jsonify(icon=png_data(icon),source=layer,risks=mask_edit.risks(icon),
                                   trace=meta.get("trace"),coverage=meta.get("contrast_coverage"),
                                   undo=bool(rec.get("mask_edit")))
                if op=="undo":
                    publish(raw,rec,None,data,True)
                    last.clear()
                    invalidate()
                    return jsonify(ok=True)
                if op in ("preview","apply"):
                    candidate=None
                    strokes=data.get("strokes",[])
                    if not isinstance(strokes,list) or not all(isinstance(s,dict) for s in strokes):
                        raise ValueError("笔迹无效")
                    if any(s.get("mode")=="replace" for s in strokes):
                        if not last or (last["token"],last["id"],last["batch"],last["rev"])!=(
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
                    result=mask_edit.render(icon,strokes,source=source,candidate=candidate,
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
                source=title_evidence.Originals(raw["details"]).find(rec)
                original=field_evidence.read_bytes(rec,raw["details"])
                with Image.open(io.BytesIO(original)) as im:
                    source_size=im.size
                    if im.width*im.height>32*1024*1024:
                        raise ValueError("原图过大")
                    mask_edit.geometry(meta,source_size,icon.size)
            # Child process owns the model. Confirm both revision and original again on return.
            _,alpha,other=compute({"file":str(source),"tpl":tpl(rec)},None,data["mode"],None,.8,512)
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
                last.update(id=data["id"],rev=data["rev"],batch=data["batch"],token=uuid4().hex,mask=projected)
                return jsonify(mask=png_data(projected),token=last["token"],ms=other.get("total_ms"))
        except RuntimeError as exc:
            return jsonify(error=str(exc)),409
        except (ValueError,OSError,TypeError,IndexError,KeyError,Image.DecompressionBombError) as exc:
            return jsonify(error=str(exc) if isinstance(exc,ValueError) else "成品或历史版本不可用，请核对原图与备份"),400
