"""本地校对批次和已确认版本。"""
import threading
import json
import math
from uuid import uuid4
from flask import jsonify, request
import dataset
import proofdata
import review

from gui import change_history
LOCK = threading.RLock()


def current_rows():
    raw = dataset.load()
    for row in raw["details"]:
        if not row.get("id"):
            row["id"] = proofdata.record_id(row)
    raw = review.effective(raw, proofdata.load_corr(), proofdata.FIELDS)
    for r in raw["details"]:
        if not r.get("deleted"):
            yield r


def card_for(row, saved):
    from gui import field_api
    item = review.card(row, dataset.DATA, proofdata.flags_of(row))
    item["title_issue"] = field_api.title_issue(row)
    if row.get("收藏栏") and not row.get("证据页"):
        item["collection"] = True
    old = saved.get(item["id"])
    item["status"] = "已确认" if old == item["rev"] else "需重核" if old else "待校对"
    item["assisted"] = (row.get("cutout") or {}).get("method") == "assist_cpu"
    item["size"] = (row.get("cutout") or {}).get("size")
    item["error"] = str(row.get("处理错误") or "")
    item.update(number=row.get("编号", ""), range=row.get("尺寸", ""), latin=row.get("学名", ""),
                source_reviewed=row.get("来源已核") is True,
                body_reviewed=bool(row.get("科普复核")),
                conflicts=list(row.get("字段冲突") or {}), seams=row.get("科普接缝",[]))
    return item


def current_timing():
    """Never expose raw logs, paths, record text, unknown phases or another batch."""
    from cutout import MODES, OUTPUT_SIZES
    names={"decode_layout":"解码与版式", "ocr":"文字识别", "info_row":"定位信息行", "edu_tail":"检查科普末行", "title_reread":"标题字形复读", "cutout":"抠图", "rotate":"轮换推理",
           "retry":"补算", "write":"写图", "merge":"合并", "edu_review":"科普跨页复核", "commit":"保存清单"}

    def number(n,optional=False):
        if (optional and n is None) or (type(n) in (int,float) and 0<=n<=10**12 and math.isfinite(n)):
            return n
        raise ValueError("计时数据有误")

    try:
        with (dataset.DATA/"_timing.json").open("rb") as file:
            data=json.loads(file.read(65537))
        batch=proofdata.current_meta().get("import_id")
        if (not isinstance(batch,str) or not batch or data["batch"]!=batch
                or data["model"] not in MODES or data["size"] not in OUTPUT_SIZES
                or not isinstance(data["phases"],dict) or type(data["fallback"])!=bool):
            return None
        phases={}
        for key,label in names.items():
            if key in data["phases"]:
                phases[label]={k:number(data["phases"][key][k]) for k in ("n","sum_ms","p95_ms","span_ms")}
        result={key:number(data[key]) for key in ("wall_ms","pages","failed","prefetch","size")}
        if "cutout_threads" in data:
            limit=data["cutout_threads"]
            if type(limit) is not int or limit not in (2,4,8):
                return None
            result["cutout_threads"]=limit
        if "ocr_threads" in data:
            limit=data["ocr_threads"]
            if type(limit) is not int or not 1<=limit<=8:
                return None
            result["ocr_threads"]=limit
        if "ocr_memory" in data:
            if data["ocr_memory"] not in ("active","off","fallback"):
                return None
            result["ocr_memory"]=data["ocr_memory"]
        if "dual_ocr" in data:
            dual = data["dual_ocr"]
            if not isinstance(dual, dict):
                return None
            count, stop = number(dual["pages"]), dual["stop"]
            if (type(count) is not int or count > result["pages"]
                    or stop not in (None, "ineligible", "init", "ram", "gpu", "input", "layout", "read")
                    or (count and (stop in ("init", "ineligible") or result.get("ocr_threads") != 8
                                   or result["prefetch"] != 2 or data["model"] != "single_ben2"))
                    or (stop is None and (not count or count != result["pages"] - number(data["resumed"])))):
                return None
            result["dual_ocr"] = dict(pages=count, stop=stop)
        if "ocr_pixels" in data:
            pixels = data["ocr_pixels"]
            if (not isinstance(pixels, dict) or type(pixels["fallback"]) is not bool
                    or type(number(pixels["converted"])) is not int):
                return None
            result["ocr_pixels"] = {k:pixels[k] for k in ("converted", "fallback")}
        schedule = ("prefetched", "same_page", "overlap_ms", "min_ram_mib")
        if any(key in data for key in schedule):
            for key in schedule:
                value = number(data[key], key == "min_ram_mib")
                if value is not None and type(value) is not int:
                    return None
                result[key] = value
            if (result["prefetched"] + result["same_page"] > max(0, result["pages"] - 1)
                    or (result["prefetched"] and not result["prefetch"])
                    or result["overlap_ms"] > result["wall_ms"]):
                return None
        if "resources" in data:
            info = data["resources"]
            if not isinstance(info, dict):
                return None
            start = number(info["start_ram_mib"], True)
            skips = number(info["prefetch_ram_skips"])
            status = info["prefetch_status"]
            reason = info["ocr_fallback"]
            if (type(info["fast_ocr"]) is not bool
                    or type(info["gpu_shortfall"]) is not bool
                    or info["devices"] not in ([], ["cpu"], ["gpu"], ["cpu", "gpu"])
                    or info["gpu_stop"] not in (None, "budget", "inference")
                    or (info["gpu_shortfall"] or info["gpu_stop"] is not None) != data["fallback"]
                    or (start is not None and type(start) is not int)
                    or reason not in (None, "init", "ram", "unknown")
                    or (reason is not None) != (result["ocr_memory"] == "fallback")
                    or status not in ("ready", "disabled", "unknown", "ram", "cpu", "cores")
                    or (status == "ready") != bool(result["prefetch"])
                    or type(skips) is not int or (skips and not result["prefetch"])
                    or skips + result["prefetched"] > max(0, result["pages"] - 1)):
                return None
            result["resources"] = {k:info[k] for k in ("start_ram_mib", "fast_ocr", "ocr_fallback",
                                                       "prefetch_status", "prefetch_ram_skips",
                                                       "devices", "gpu_shortfall", "gpu_stop")}
        return dict(available=True,phases=phases,model=data["model"],fallback=data["fallback"],
                    first_ms=number(data.get("first_ms"),True),peak_mib=number(data.get("peak_mib"),True),**result)
    except (KeyError,ValueError,AttributeError,TypeError,OSError,OverflowError,RecursionError):
        return None


def register(app, send_original, invalidate):
    from gui import field_api
    field_api.register(app, invalidate)

    @app.get("/api/review/timing")
    def review_timing():
        with LOCK:
            return jsonify(current_timing() or {"available": False})

    @app.get("/api/review")
    def review_items():
        if not (dataset.DATA/"_raw.json").is_file():
            return jsonify(error="请先处理一批截图"),404
        with LOCK:
            from gui.library_api import add_bindings
            edits = proofdata.load_corr()
            cards = [card_for(row, edits.get("__review", {})) for row in current_rows()]
            add_bindings(cards, edits)
            field_api.decorate(cards, full=True)
            return jsonify(cards)

    @app.post("/api/review/item")
    def review_item():
        """Read one checked version, or update its editable fields as a unit."""
        data = request.json or {}
        rid, version, fields = data.get("id"), data.get("rev"), data.get("fields", {})
        if not isinstance(rid, str) or not rid or rid.startswith("__") or not isinstance(fields, dict):
            return jsonify(error="请检查条目"), 400
        if any(k not in proofdata.FIELDS or not isinstance(v, str) for k, v in fields.items()):
            return jsonify(error="请检查修改的字段"), 400
        if "类别" in fields and fields["类别"] not in ("", *review.ORDERS):
            return jsonify(error="请核对类别"), 400
        with LOCK:
            if "batch" in data and data["batch"] != field_api.batch():
                return jsonify(error="工作批次已变化"),409
            matches = [row for row in current_rows() if proofdata.record_id(row) == rid]
            if len(matches) != 1:
                return jsonify(error="条目已变化，请重新打开校对页"), 409
            row = matches[0]
            if (fields or version is not None) and review.revision(row, dataset.DATA) != version:
                return jsonify(error="内容已变化，请重新载入并核对"), 409
            edits = proofdata.load_corr()
            if fields:
                if "标签" in fields:
                    fields["标签"] = [t.strip() for t in fields["标签"].split("、") if t.strip()]
                edits.setdefault(rid, {}).update(fields)
                change_history.save(edits,"修改字段")
                invalidate()
                row = next(r for r in current_rows() if proofdata.record_id(r) == rid)
            from gui.library_api import add_bindings
            card = card_for(row, edits.get("__review", {}))
            add_bindings([card], edits)
            field_api.decorate([card])
            return jsonify(card)

    @app.post("/api/review/confirm")
    def review_confirm():
        data=request.json or {}
        selection = data.get("versions")
        if not isinstance(selection, dict) or not selection or not all(isinstance(k,str) and isinstance(v,str) for k,v in selection.items()):
            return jsonify(error="请先选中可交付条目"), 400
        with LOCK:
            bulk=data.get("bulk") is True
            if "batch" in data and data["batch"]!=field_api.batch():
                return jsonify(error="工作批次已变化"),409
            corr = proofdata.load_corr()
            versions = corr.setdefault("__review", {})
            if bulk:
                from gui.library_api import add_bindings
                if data.get("batch")!=field_api.batch():
                    return jsonify(error="批量确认需要当前批次标识"),409
                info=field_api.state().get("batches",{}).get(data["batch"],{})
            originals = review.original_rows(dataset.load()) if bulk or len(selection) > 1 else {}
            batch_cards=[]
            remaining = set(selection)
            for row in current_rows():
                rid = proofdata.record_id(row)
                if rid not in selection:
                    continue
                if rid not in remaining or selection[rid] != review.revision(row, dataset.DATA):
                    return jsonify(error="内容已变化，请重新核对"), 409
                if row.get("版式")=="万象馆图鉴" and row.get("类别") not in review.ORDERS:
                    return jsonify(error="请先核对类别"), 409
                if review.legacy_misreads(originals.get(rid), row):
                    return jsonify(error="旧版疑似误填，请逐条核对"), 409
                if len(selection)>1 and "标题字形复读待确认" in proofdata.flags_of(row):
                    return jsonify(error="字形复读的名称需要逐项核对"),409
                if bulk:
                    card=card_for(row,versions)
                    workspace=info.get(rid,{})
                    if workspace.get("draft") or workspace.get("held")==card["rev"]:
                        return jsonify(error="存在草稿或暂存条目，请逐项处理"),409
                    batch_cards.append(card)
                if set(proofdata.flags_of(row)) & {"无名称","无图标","图标不可读","空蒙版","抠图失败"}:
                    return jsonify(error="请暂存或修复缺少名称、成品的条目"), 409
                remaining.remove(rid)
            if remaining:
                return jsonify(error="批次已更新，请重新打开"), 409
            undo=None
            if bulk:
                add_bindings(batch_cards,corr)
                if any("身份冲突" in field_api.risk(c) or c["status"]=="已确认" for c in batch_cards):
                    return jsonify(error="存在冲突或已确认条目，请刷新后逐项处理"),409
                undo=uuid4().hex
                corr["__bulk"] = dict(token=undo,versions=selection,old={k:versions.get(k) for k in selection})
            elif set(selection).intersection(corr.get("__bulk",{}).get("versions",{})):
                corr.pop("__bulk",None)
            versions.update(selection)
            change_history.save(corr,"批量确认" if bulk else "确认条目")
            return jsonify(accepted=len(selection),**({"undo":undo} if bulk else {}))

    @app.post("/api/review/undo-bulk")
    def undo_bulk():
        with LOCK:
            data=request.json or {}
            corr=proofdata.load_corr()
            prior=corr.get("__bulk")
            if not prior or data.get("token")!=prior["token"] or data.get("batch")!=field_api.batch():
                return jsonify(error="批量确认已变化"),409
            live={proofdata.record_id(r):review.revision(r,dataset.DATA) for r in current_rows()
                  if proofdata.record_id(r) in prior["versions"]}
            versions=corr["__review"]
            if prior["versions"]!=live or any(versions.get(k)!=v for k,v in live.items()):
                return jsonify(error="部分记录已变化，未执行撤销"),409
            for k,v in prior["old"].items():
                if v is None:
                    versions.pop(k,None)
                else:
                    versions[k]=v
            corr.pop("__bulk")
            proofdata.save_corr(corr)
            return jsonify(reverted=len(live))

    @app.post("/api/review/show-image")
    @app.post("/api/review/copy-image")
    def show_image():
        """Only serve a snapshot that still matches the confirmed batch, row and icon."""
        import io
        import subprocess
        from flask import Response
        from delivery import clean_png
        data = request.get_json(silent=True) or {}
        rid, rev = data.get("id"), data.get("rev")
        if not isinstance(rid, str) or not rid or not isinstance(rev, str) or not rev:
            return jsonify(error="请选择已确认条目"), 400
        with LOCK:
            try:
                row = field_api.active(data)
                if proofdata.load_corr().get("__review", {}).get(rid) != rev:
                    return jsonify(error="确认已撤回，请重新核对"), 409
                name = proofdata.icon_name(row)
                path = dataset.DATA / name
                if (not dataset.is_icon_name(name) or not path.is_file()
                        or path.is_symlink() or path.resolve().parent != dataset.DATA.resolve()):
                    return jsonify(error="图片不可用"), 404
                raw = path.read_bytes()
                if review.revision_with_icon(row, raw) != rev:
                    return jsonify(error="成品已变化，请重新核对"), 409
                if request.path.endswith("/show-image"):
                    subprocess.Popen(["explorer.exe", "/select,", str(path)])
                    return jsonify(ok=True)
                png = clean_png(io.BytesIO(raw))
                return Response(png, mimetype="image/png", headers={"Cache-Control":"no-store"})
            except RuntimeError as exc:
                return jsonify(error=str(exc)), 409
            except (OSError, ValueError):
                return jsonify(error="请检查本地文件和 PNG 的透明背景"), 422

    @app.post("/api/review/unconfirm")
    def revoke_confirmation():
        rid = (request.json or {}).get("id")
        if not isinstance(rid,str):
            return jsonify(error="缺少条目"),400
        with LOCK:
            edits=proofdata.load_corr()
            if "batch" in request.json and request.json["batch"]!=field_api.batch():
                return jsonify(error="工作批次已变化"),409
            version = (request.json or {}).get("rev")
            if version is not None and edits.get("__review",{}).get(rid) != version:
                return jsonify(error="确认版本已变化，请重新载入"), 409
            edits.get("__review",{}).pop(rid,None)
            if rid in edits.get("__bulk",{}).get("versions",{}):
                edits.pop("__bulk")
            change_history.save(edits,"撤回确认")
            return jsonify(ok=True)

    @app.post("/api/review/split")
    def split():
        data = request.json or {}
        with LOCK:
            raw = dataset.load()
            if "batch" in data and data["batch"]!=field_api.batch():
                return jsonify(error="工作批次已变化"),409
            record = next((r for r in raw["details"] if proofdata.record_id(r)==data.get("id")),None)
            if not record or not record.get("证据页"):
                return jsonify(error="条目没有可拆分的页面"), 409
            view = next((r for r in current_rows() if proofdata.record_id(r)==data["id"]),None)
            if not view or data.get("rev")!=review.revision(view,dataset.DATA):
                return jsonify(error="请刷新后再操作"),409
            # 拆分只恢复真实原页。旧包中没有独立图标的页面只能重新处理。
            pages = record["证据页"]
            ids=[proofdata.record_id(r) for r in pages]
            if not all(isinstance(k,str) and k and not k.startswith("__") for k in ids):
                return jsonify(error="缺少有效来源标识"),409
            if len(set(ids))!=len(ids) or (set(ids)&{proofdata.record_id(r) for r in raw["details"] if r is not record}):
                return jsonify(error="来源有冲突，请先核对"),409
            for page in pages:
                page["疑点"]=["已拆分，请核对页归属"]
                if page.get("id")==record.get("id"):
                    page["图标"]=record.get("图标","")
                    page["cutout"]=record.get("cutout",{})
            idx=raw["details"].index(record)
            raw["details"][idx:idx+1]=pages
            dataset.save(raw["details"],raw["captures"],source=raw["meta"].get("source",""),
                         import_id=raw["meta"].get("import_id",""))
            invalidate()
            return jsonify(pages=len(pages))

    @app.get("/api/review/<rid>/page/<int:i>")
    def review_page(rid, i):
        import io
        from flask import send_file
        from PIL import Image
        raw = dataset.load()
        rows = raw["details"]
        legacy = request.args.get("legacy") == "1"
        if legacy and (request.args.get("batch") != field_api.batch(raw)
                       or sum(proofdata.record_id(r) == rid for r in rows) != 1):
            return "工作批次已变化", 409
        for row in rows:
            if proofdata.record_id(row)!=rid:
                continue
            pages=row.get("证据页") or [row]
            if i>=len(pages):
                break
            if legacy and (not review.legacy_page(pages[i]) or not pages[i].get("原图摘要")
                           or request.args.get("digest") != pages[i]["原图摘要"]):
                return "旧版原图不可用", 404
            try:
                blob=field_api.field_evidence.read_bytes(pages[i],rows)
                with Image.open(io.BytesIO(blob)) as im:
                    if legacy or request.args.get("collection") == "1":
                        if legacy and (list(im.size) != pages[i].get("原图尺寸") or im.width*im.height > 32*1024*1024):
                            return "旧版原图尺寸不符", 404
                        if not legacy and (not row.get("收藏栏") or row.get("证据页") or not row.get("原图摘要")):
                            return "收藏栏不可用", 404
                        band = im.crop((0, round(im.height*.68), im.width, im.height))
                        buf = io.BytesIO()
                        band.convert("RGB").save(buf, format="PNG")
                        buf.seek(0)
                        response = send_file(buf, mimetype="image/png", max_age=0)
                        response.cache_control.no_store = True
                        return response
                    if request.args.get("full")=="1" and im.format in ("JPEG","PNG","WEBP"):
                        return send_file(io.BytesIO(blob),mimetype=Image.MIME[im.format],max_age=0)
                    im.thumbnail((1400,1400),Image.Resampling.LANCZOS)
                    buf=io.BytesIO()
                    im.convert("RGB").save(buf,format="PNG")
                    buf.seek(0)
                    return send_file(buf,mimetype="image/png",max_age=0)
            except (OSError,ValueError,SyntaxError,Image.DecompressionBombError):
                break
        return "原图不可用", 404
