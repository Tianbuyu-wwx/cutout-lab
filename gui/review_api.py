"""本地校对批次和已确认版本。"""
import threading
from flask import jsonify, request
import dataset
import proofdata
import review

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
    item = review.card(row, dataset.DATA, proofdata.flags_of(row))
    old = saved.get(item["id"])
    item["status"] = "已确认" if old == item["rev"] else "需重核" if old else "待校对"
    item["assisted"] = (row.get("cutout") or {}).get("method") == "assist_cpu"
    item["size"] = (row.get("cutout") or {}).get("size")
    item["error"] = str(row.get("处理错误") or "")
    item.update(number=row.get("编号", ""), range=row.get("尺寸", ""), latin=row.get("学名", ""),
                source_reviewed=row.get("来源已核") is True)
    return item


def register(app, send_original, invalidate):
    @app.get("/api/review")
    def review_items():
        if not (dataset.DATA/"_raw.json").is_file():
            return jsonify(error="请先处理一批截图"),404
        with LOCK:
            from gui.library_api import add_bindings
            edits = proofdata.load_corr()
            cards = [card_for(row, edits.get("__review", {})) for row in current_rows()]
            add_bindings(cards, edits)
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
            matches = [row for row in current_rows() if proofdata.record_id(row) == rid]
            if len(matches) != 1:
                return jsonify(error="条目已变化，请重新打开校对页"), 409
            row = matches[0]
            if (fields or version is not None) and review.revision(row, dataset.DATA) != version:
                return jsonify(error="内容已变化，请重新载入并核对"), 409
            edits = proofdata.load_corr()
            if fields:
                edits.setdefault(rid, {}).update(fields)
                proofdata.save_corr(edits)
                invalidate()
                row = next(r for r in current_rows() if proofdata.record_id(r) == rid)
            from gui.library_api import add_bindings
            card = card_for(row, edits.get("__review", {}))
            add_bindings([card], edits)
            return jsonify(card)

    @app.post("/api/review/confirm")
    def review_confirm():
        selection = (request.json or {}).get("versions")
        if not isinstance(selection, dict) or not selection or not all(isinstance(k,str) and isinstance(v,str) for k,v in selection.items()):
            return jsonify(error="请先选中可交付条目"), 400
        with LOCK:
            remaining = set(selection)
            for row in current_rows():
                rid = proofdata.record_id(row)
                if rid not in selection:
                    continue
                if rid not in remaining or selection[rid] != review.revision(row, dataset.DATA):
                    return jsonify(error="内容已变化，请重新核对"), 409
                if row.get("版式")=="万象馆图鉴" and row.get("类别") not in review.ORDERS:
                    return jsonify(error="请先核对类别"), 409
                if set(proofdata.flags_of(row)) & {"无名称","无图标","图标不可读","空蒙版","抠图失败"}:
                    return jsonify(error="请暂存或修复缺少名称、成品的条目"), 409
                remaining.remove(rid)
            if remaining:
                return jsonify(error="批次已更新，请重新打开"), 409
            corr = proofdata.load_corr()
            corr.setdefault("__review", {}).update(selection)
            proofdata.save_corr(corr)
            return jsonify(accepted=len(selection))

    @app.post("/api/review/show-image")
    def show_image():
        import subprocess
        data=request.json or {}
        for row in current_rows():
            if proofdata.record_id(row)==data.get("id"):
                icon=proofdata.icon_name(row)
                if not icon or not (dataset.DATA/icon).is_file():
                    return jsonify(error="图片不可用"),404
                if review.revision(row,dataset.DATA)!=data.get("rev"):
                    return jsonify(error="成品已变化，请重新核对"),409
                subprocess.Popen(["explorer.exe","/select,",str(dataset.DATA/icon)])
                return jsonify(ok=True)
        return jsonify(error="当前批次找不到此条目"),404

    @app.post("/api/review/unconfirm")
    def revoke_confirmation():
        rid = (request.json or {}).get("id")
        if not isinstance(rid,str):
            return jsonify(error="缺少条目"),400
        with LOCK:
            edits=proofdata.load_corr()
            version = (request.json or {}).get("rev")
            if version is not None and edits.get("__review",{}).get(rid) != version:
                return jsonify(error="确认版本已变化，请重新载入"), 409
            edits.get("__review",{}).pop(rid,None)
            proofdata.save_corr(edits)
            return jsonify(ok=True)

    @app.post("/api/review/split")
    def split():
        data = request.json or {}
        with LOCK:
            raw = dataset.load()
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
        for row in current_rows():
            if proofdata.record_id(row) == rid:
                pages = row.get("证据页") or [row]
                if i < len(pages):
                    page = pages[i]
                    return send_original(proofdata.resolve_src(page.get("源文件",""), page.get("源文件路径")))
        return "原图不可用", 404
