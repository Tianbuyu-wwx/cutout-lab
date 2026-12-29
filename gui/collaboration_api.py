"""Local, opt-in collaboration on two copies of a saved work bundle."""
import hashlib
import json
from uuid import uuid4

from flask import request, jsonify

import collaboration as co
import game_spaces
import dataset
import proofdata
import review
from gui import field_api, review_api


def identity_scope(row, meta):
    # Imported work bundles may carry either spelling. Do not collapse distinct
    # games, editions or forms, even with identical row IDs, names and pictures.
    keys = ("游戏", "game", "版本", "version", "变体", "variant", "版式", "layout", "标签页")
    signature = [{key: item.get(key, "") for key in keys} for item in (row, meta)]
    if game_spaces.TAG:
        signature.append({"space": game_spaces.TAG})
    return co.digest(signature)


def workspace(batch):
    raw = dataset.load()
    if (not raw["details"] or not isinstance(batch, str) or len(batch) != 32
            or not batch.isalnum() or not raw["meta"].get("import_id")):
        raise RuntimeError("请先在双方导入同一份新版工作包，再建立基线。")
    if not batch or batch != field_api.batch():
        raise RuntimeError("批次已切换，请重新打开校对页")
    path = proofdata.correction_path()
    edits = json.loads(path.read_text("utf8")) if path.exists() else {}
    if not isinstance(edits, dict) or (co.KEY in edits and not edits[co.KEY]):
        raise ValueError
    state = edits.get(co.KEY, {})
    private = field_api.state().get("batches", {}).get(batch, {})
    ids, current, protected = {}, {}, {}
    for row in review.effective(raw, edits, proofdata.FIELDS)["details"]:
        rid = row.get("id")
        if not isinstance(rid, str) or not rid.strip() or rid.startswith("__") or row.get("deleted"):
            raise RuntimeError("条目不完整，请从共同工作包开始")
        key = co.digest(rid)
        if key in ids:
            raise RuntimeError("条目标识重复，无法关联变更")
        ids[key] = rid
        info = private.get(rid, {})
        icon = row.get("图标")
        data = b""
        if dataset.is_icon_name(icon) and (dataset.DATA/icon).is_file():
            data = (dataset.DATA/icon).read_bytes()
        if not data:
            protected[key] = "图标缺失"
        elif info.get("draft") or info.get("held") == review.revision_with_icon(row, data):
            protected[key] = "有草稿或暂存，先在本机处理"
        values = {f: row.get(f, "") for f in (*co.FIELDS, "类别", "描述", "标签", "获得途径")}
        values["scope"] = identity_scope(row, raw["meta"])
        values[co.ICON] = hashlib.sha256(data).hexdigest()
        current[key] = values
    if state:
        base = state["snapshot"]
        if state["batch"] != batch or set(base) != set(ids) or co.digest(base) != state["base"]:
            raise RuntimeError("条目集合或基线已变化，请从原工作包重新核对")
        for key in ids:
            if any(current[key][field] != base[key][field] for field in ("类别", "scope")):
                protected[key] = "类别、版式或版本标识已变"
    return edits, ids, current, protected


def describe(rows, current, state, matched=True):
    result = []
    for i, row in enumerate(rows):
        key, field = row["key"], row["field"]
        old = state["snapshot"][key] if matched else {}
        local = current[key] if matched else {}
        result.append(dict(index=i, label=local.get("名称") or "未关联", ref=key[:8], field=field,
                           original=old.get(field), local=local.get(field), value=row["value"],
                           kind=row.get("kind", "locked" if row["status"] else "export"),
                           status=row["status"]))
    return result


def execute(body, invalidate):
    op, batch = body["op"], body["batch"]
    edits, ids, current, protected = workspace(batch)
    state = edits.get(co.KEY, {})
    token = co.digest([batch, current, edits, protected])
    if op == "overview":
        events = []
        for e in reversed(state.get("history", [])):
            undo = sum(co.reversible(c, edits, current, protected) for c in e["fields"])
            events.append(dict(id=e["id"], code=e["code"], source=e["source"][:8], count=len(e["fields"]),
                               reversible=undo, withdrawn=e.get("withdrawn", False),
                               blocked=any(c["key"] in protected for c in e["fields"])))
        return dict(token=token, base=state.get("base", "")[:12], count=len(current), history=events,
                    source=state.get("source", "")[:8], protected=len(protected))
    if op == "preview":
        packet = co.parse(body["text"])
        matched, rows = co.compare(state, current, protected, packet)
        return dict(token=co.digest([token, packet]), matched=matched, source=packet["source"][:8],
                    base=packet["base"][:12], rows=describe(rows, current, state, matched))
    if op == "receive":
        packet = co.parse(body["text"])
        matched, rows = co.compare(state, current, protected, packet)
        if not matched or body["token"] != co.digest([token, packet]):
            raise RuntimeError("基线或本机记录已变化，请重新预览")
        if body.get("code") != co.digest(packet)[:10]:
            raise RuntimeError("核对码不符，未写入。请向提供文件的人单独核对。")
        count = co.receive(edits, ids, rows, body["indices"], body["conflicts"], packet)
    elif body["token"] != token:
        raise RuntimeError("记录已变化，请重新打开离线协作")
    elif op == "start" and not state:
        if protected:
            raise RuntimeError("请先处理草稿、暂存和缺失图标，再建立共同基线")
        edits[co.KEY] = dict(batch=batch, base=co.digest(current), source=co.digest(uuid4().hex),
                             snapshot=current, history=[])
        count = len(current)
    elif op == "withdraw" and state:
        count = co.withdraw(edits, current, protected, body["id"])
    elif op in ("outgoing", "export") and state:
        rows = co.outbound(state["snapshot"], current, protected)
        if op == "outgoing":
            return dict(token=token, rows=describe(rows, current, state))
        text = co.make_packet(state, rows, body["indices"])
        code = hashlib.sha256(text.encode("utf8")).hexdigest()[:10]
        target = dataset.DATA.parent / ("校对变更-" + uuid4().hex[:12] + ".json")
        with dataset.atomic_path(target) as temp:
            temp.write_bytes(text.encode("utf8"))
        return dict(path=str(target), code=code, count=len(body["indices"]))
    else:
        raise ValueError
    proofdata.save_corr(edits)
    invalidate()
    return dict(count=count)


def register(app, exclusive, invalidate):
    @app.post("/api/review/collaboration")
    @exclusive
    def collaboration():
        if not request.content_length or request.content_length > 4 * co.MAX_BYTES:
            return jsonify(error="文件超过限制，请分次交换"), 413
        try:
            with review_api.LOCK:
                result = execute(request.get_json(), invalidate)
            response = jsonify(result)
            response.cache_control.no_store = True
            return response
        except RuntimeError as error:
            return jsonify(error=str(error)), 409
        except OSError:
            return jsonify(error="本地读写失败，请检查磁盘空间及工作区权限。"), 400
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
            return jsonify(error="文件、字段选择或本地数据无效。请检查格式及大小，重新预览。"), 400
