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
        event=dict(token=uuid4().hex,at=int(time()),label=label,raw=revision(),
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
    if entry["raw"]!=revision() or digest(edits)!=entry["after"]:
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


def register(app,lock,invalidate):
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
                rows=[]
                for i,entry in enumerate(reversed(items)):
                    current=entry["raw"]==raw
                    rows.append(dict(at=entry["at"],label=entry["label"],count=len(entry["touched"]),
                                     fields=entry["fields"],token=entry["token"],current=current,
                                     undo=i==0 and current and allowed(entry,proofdata.load_corr())))
                return jsonify(items=rows)
        except (ValueError,KeyError,OSError,TypeError,AttributeError) as exc:
            return jsonify(error=str(exc) if type(exc) is ValueError else "操作未完成，请检查磁盘并重新载入"),409
