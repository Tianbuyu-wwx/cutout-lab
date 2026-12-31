"""Local, bounded undo for the active review. History never travels in a bundle."""
import hashlib
import json
from time import time
from uuid import uuid4

from flask import jsonify, request

import dataset
import proofdata


def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def location():
    return dataset.DATA / "_local-actions.json"


def revision():
    return hashlib.sha256((dataset.DATA/"_raw.json").read_bytes()).hexdigest()


def load():
    if not location().exists():
        return []
    data = json.loads(location().read_bytes())
    if not isinstance(data,list):
        raise ValueError("操作历史损坏")
    return data


def store(items):
    while items:
        encoded=json.dumps(items,ensure_ascii=False).encode()
        if len(encoded)<=2_000_000:
            break
        items.pop(0)
    with dataset.atomic_path(location()) as temp:
        temp.write_bytes(encoded if items else b"[]")


def changed(old,new):
    return sorted(k for k in set(old)|set(new) if old.get(k)!=new.get(k) or (k in old)!=(k in new))


def save(data,label):
    """Commit the ordinary correction first. A failed journal cannot replay stale edits."""
    prior=proofdata.load_corr()
    proofdata.save_corr(data)
    try:
        after=proofdata.load_corr()
        keys=changed(prior,after)
        if not keys:
            return
        touched=set(k for k in keys if not k.startswith("__"))
        touched.update(changed(prior.get("__review",{}),after.get("__review",{})))
        if not touched or any(k.startswith("__") and k not in ("__review","__bulk") for k in keys):
            return
        edits=set()
        for key in touched:
            edits.update(changed(prior.get(key,{}),after.get(key,{})))
        history=load()[-29:]
        event=dict(token=uuid4().hex,at=int(time()),label=label,raw=revision(),content=batch_content(),
                   keys=keys,prior={k:prior[k] for k in keys if k in prior},after=digest(after),
                   touched=sorted(touched),fields=sorted(edits))
        history.append(event)
        store(history)
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        # Committed corrections remain durable. History is optional, and always
        # checks the live record before accepting an undo.
        return


def allowed(entry, edits):
    from gui import field_api
    raw=revision()
    if not same_batch(entry,raw,batch_content() if raw!=entry["raw"] else None) or digest(edits)!=entry["after"]:
        return False
    scope=field_api.state().get("batches",{}).get(field_api.batch(),{})
    return not any(scope.get(k,{}).get("draft") for k in entry["touched"])


def revert(entry,items):
    edits=proofdata.load_corr()
    if not allowed(entry,edits):
        raise ValueError("有未处理草稿或内容已变化，请重新核对")
    for k in entry["keys"]:
        if k in entry["prior"]:
            edits[k]=entry["prior"][k]
        else:
            edits.pop(k,None)
    if "__review" in entry["keys"]:
        # A revoked confirmation can only be restored for the same live icon
        # and the same text. Never silently confirm another revision.
        import review
        from gui.review_api import current_rows
        prior=edits.get("__review",{})
        live={proofdata.record_id(r):review.revision(r,dataset.DATA)
              for r in current_rows() if proofdata.record_id(r) in entry["touched"]}
        if any(k in prior and prior[k]!=live.get(k) and entry["label"]=="撤回确认" for k in entry["touched"]):
            raise ValueError("图标或内容已变化，请重新核对")
    proofdata.save_corr(edits)
    store(items[:-1])


def batch_content():
    """Only a named batch with equivalent index data can unlock edits after a mask undo.

    The restored index has a new write time and backup name. Both are bookkeeping
    fields. Keep import ID, space, all sources, all saved edits and icon names.
    """
    raw=dataset.load()
    meta=dict(raw.get("meta") or {})
    if not meta.get("import_id"):
        return None
    for key in ("built_at","backup_of_previous"):
        meta.pop(key,None)
    return digest({**raw,"meta":meta})


def same_batch(entry,raw,content):
    return entry["raw"]==raw or bool(content and entry.get("content")==content)


def mask_guard():
    return digest([revision(),proofdata.load_corr()])


def sources(root):
    """Describe the latest native rollback points without copying any undo data."""
    import re
    import sqlite3
    from datetime import datetime
    from pathlib import Path
    import local_preferences
    import project_store
    import review
    import studio
    from gui import field_api, project_api, review_api

    rows=[]
    missing=[]
    errors=(OSError,RuntimeError,ValueError,KeyError,TypeError,AttributeError,OverflowError,sqlite3.Error)

    def collect(label,provider):
        try:
            rows.extend(provider())
        except errors:
            missing.append(label)

    def masks():
        if not (dataset.DATA/"_raw.json").is_file():
            return
        guard=mask_guard()
        batch=field_api.batch()
        scope=field_api.state().get("batches",{}).get(batch,{})
        for row in review_api.current_rows():
            token=row.get("mask_edit")
            if not isinstance(token,str) or not re.fullmatch("[a-f0-9]{32}",token):
                continue
            rid=proofdata.record_id(row)
            file=dataset.DATA/"_brush"/(token+".json")
            name=row.get("图标")
            if (not dataset.is_icon_name(name) or (dataset.DATA/name).is_symlink()
                    or not file.is_file() or file.is_symlink() or file.parent.is_symlink()):
                missing.append("蒙版")
                continue
            yield dict(kind="mask",at=file.stat().st_mtime,label=str(row.get("名称") or "未命名图标")[:80],
                       id=rid,batch=batch,rev=review.revision(row,dataset.DATA),guard=guard,token=token,
                       draft=bool(scope.get(rid,{}).get("draft")))

    def projects():
        for pid,item in project_api.store().heads(timeout=.2):
            if item is None:
                missing.append("项目")
            elif project_store.can_undo(item):
                yield dict(kind="project",at=datetime.fromisoformat(item["at"]).timestamp(),
                           project=pid,rev=item["rev"],label=item["body"]["name"],action=item["action"])

    def profiles():
        data=studio.profiles(root,{"op":"history"})
        if data["changes"]:
            yield dict(kind="workflow",label="常用工作流",at=(Path(root)/"out/studio.json").stat().st_mtime,
                       revision=data["revision"],changes=data["changes"])

    def defaults(scope,label):
        data=local_preferences.preferences(root,scope)
        if len(data["history"])>=2:
            at=(Path(root)/"out/_preferences"/(scope+".json")).stat().st_mtime
            yield dict(kind="preference",at=at,scope=scope,label=label,revision=data["revision"],
                       current=data["history"][-1],previous=data["history"][-2],enabled=data["enabled"])

    collect("蒙版",masks)
    collect("项目",projects)
    collect("工作流",profiles)
    for scope,label in (("batch","批量处理"),("mask","蒙版笔"),("export","图标导出")):
        collect(label+"偏好",lambda:defaults(scope,label))
    return dict(items=rows,unavailable=sorted(set(missing)))


def register(app,lock,invalidate,root=None):
    @app.get("/api/history/tools")
    def history_sources():
        with lock:
            return jsonify(sources(root() if root else dataset.DATA.parent.parent))

    @app.route("/api/history",methods=["GET","POST"])
    def history_api():
        try:
            with lock:
                items=load()
                if request.method=="POST":
                    d=request.get_json(silent=True)
                    if not isinstance(d,dict) or not items or d.get("token")!=items[-1]["token"]:
                        raise ValueError("历史已更新，请刷新")
                    if d.get("op")=="clear":
                        store([])
                    elif d.get("op")=="undo":
                        revert(items[-1],items)
                        invalidate()
                    else:
                        raise ValueError("操作不可用")
                    return jsonify(ok=True)
                raw=revision() if (dataset.DATA/"_raw.json").exists() else ""
                content=batch_content() if raw and any(e.get("content") and e["raw"]!=raw for e in items) else None
                rows=[]
                for i,entry in enumerate(reversed(items)):
                    current=same_batch(entry,raw,content)
                    rows.append(dict(at=entry["at"],label=entry["label"],count=len(entry["touched"]),
                                     fields=entry["fields"],token=entry["token"],current=current,
                                     undo=i==0 and current and allowed(entry,proofdata.load_corr())))
                return jsonify(items=rows)
        except (ValueError,KeyError,OSError,TypeError,AttributeError) as exc:
            return jsonify(error=str(exc) if type(exc) is ValueError else "操作未完成，请检查磁盘并重新载入"),409
