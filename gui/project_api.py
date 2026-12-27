"""The project archive is opt-in. It cannot confirm or modify the working batch."""
import io
import sqlite3
import subprocess
import zipfile
from uuid import uuid4
import version_store as versions

_IMPORT = {}
from flask import jsonify,request,send_file
import dataset
import proofdata
import project_store as ps
import review
from gui import field_api, library_api, review_api


def store():
    return ps.Store(dataset.DATA.parent/"projects")


def capture():
    rows=[]
    assets={}
    edits=proofdata.load_corr()
    saved=edits.get("__review",{})
    refs=library_api.db() if edits.get("__links") else None
    snap=refs.snapshot() if refs else {}
    for row in review_api.current_rows():
        rid=proofdata.record_id(row)
        rev=review.revision(row,dataset.DATA)
        def add(blob):
            key,pixels,w,h=ps.identify(blob)
            assets[key]=blob
            return key,pixels,w,h
        name=proofdata.icon_name(row)
        icon=pixels=reference=""
        dims=[]
        if dataset.is_icon_name(name) and (dataset.DATA/name).is_file():
            icon,pixels,*dims=add((dataset.DATA/name).read_bytes())
        fields={k:field_api.as_text(row.get(k)) for k in proofdata.FIELDS if k in row or
                k in (review.ORDERS["鱼"] if row.get("版式")=="万象馆图鉴" else review.OTHER)}
        fields.pop("图片",None)
        source_pages=[dict(id=proofdata.record_id(p),digest=p.get("原图摘要",""),name=p.get("源文件",""),
                           values={k:field_api.as_text(p.get(k)) for k in fields},
                           path=p.get("源文件路径",""),tab=p.get("标签页",""),fields=p.get("字段来源",{}))
                      for p in row.get("证据页") or [row]]
        link=edits.get("__links",{}).get(rid)
        binding={}
        if link:
            item=next((i for i in snap["items"] if i["id"]==link["item_id"]),None)
            binding=dict(id=link["item_id"],name=link["name"],revision=snap["revision"],
                         stale=library_api._stale(link,rev,item))
            # Keep all originally bound samples. The selected reference PNG alone
            # cannot tell whether another bound sample would keep the link usable.
            binding["samples"]=link.get("samples",[])
            binding["identity"]=link.get("identity")
            binding["source_changed"]=link["rev"]!=rev
            if not binding["stale"]:
                sid=next(s["id"] for s in item["samples"] if s["active"] and s["id"] in link["samples"])
                reference=add(refs.png(sid))[0]
        rows.append(dict(source=rid,revision=rev,fields=fields,category=row.get("类别") or row.get("版式",""),
             museum=row.get("版式")=="万象馆图鉴",pages=source_pages,icon=icon,reference=reference,binding=binding,
             pixels=pixels,dimensions=dims,params=row.get("cutout") or {},verified=saved.get(rid)==rev,
             manual=[k for k in fields if k in edits.get(rid,{})],conflicts=list(row.get("字段冲突") or {}),
             edu="有入口" if row.get("科普") or "科普" in row.get("标签页","") else "待核"))
    return rows,assets


def register(app,exclusive):
    @app.get("/api/projects/<pid>/png/<digest>")
    def project_png(pid,digest):
        try:
            return send_file(io.BytesIO(store().png(pid,digest)),mimetype="image/png",max_age=0)
        except (ValueError,sqlite3.Error,OSError):
            return "图标不可用",404

    @app.post("/api/projects")
    @exclusive
    def projects():
        data=request.get_json(silent=True)
        if not isinstance(data,dict):
            return jsonify(error="无效的项目请求"),400
        try:
            with review_api.LOCK:
                return jsonify(handle(data))
        except RuntimeError as exc:
            return jsonify(error=str(exc)),409
        except (ValueError,sqlite3.Error,KeyError,TypeError,AttributeError,OSError,zipfile.BadZipFile,subprocess.SubprocessError,OverflowError,RecursionError) as exc:
            return jsonify(error=str(exc) if isinstance(exc,ValueError) else "项目或备份不可用，原数据已保留"),400


def handle(data):
    action=data["action"]
    s=store()
    if action=="list":
        return dict(projects=s.list())
    if action=="create":
        return dict(project=s.create(data["name"]))
    pid=data["project"]
    if action in ("freeze","switch"):
        return versions.save_version(s,pid,data["rev"],data)
    if action in ("difference","package"):
        start,end=data.get("base",""),data["target"]
        if action=="package":
            return versions.make_package(s,pid,data["rev"],start,end,library_api.downloads(),data.get("selection"))
        with s.connect(pid) as db:
            body=versions.require_current(db,data["rev"])
            old=versions.snapshot(body,start)
            new=versions.snapshot(body,end)
            return dict(changes=versions.changes(old,new))
    if action=="preview_update":
        path=library_api.picker("update")
        if not path:
            return dict(cancelled=True)
        result=versions.load_package(s,pid,data["rev"],path)
        ticket=uuid4().hex
        _IMPORT.clear()
        _IMPORT[ticket]=pid,data["rev"],path,result.pop("token")
        return dict(ticket=ticket,**result)
    if action=="apply_update":
        key,rev,path,token=_IMPORT.pop(data["ticket"],(None,)*4)
        if pid!=key or rev!=data["rev"]:
            raise RuntimeError("导入预览已失效，请重新选择")
        return versions.load_package(s,pid,rev,path,True,token)
    if action=="backups":
        return dict(backups=s.backups(pid))
    if action=="restore":
        return dict(project=s.restore(pid,data["key"]))
    if action=="view":
        return s.view(pid,data.get("history"))
    if action=="backup":
        return dict(backup=s.backup(pid))
    if action=="check":
        with s.connect(pid) as db:
            info=ps.validate(db)
            return dict(assets=db.execute("SELECT count(*) FROM assets").fetchone()[0],rev=info["rev"])
    if action in ("inspect","archive"):
        rows,assets=capture()
        if not rows:
            raise ValueError("请先处理一批图片或导入工作包")
        token=ps.digest(rows)
        if action=="inspect":
            view=s.view(pid)
            return dict(fingerprint=token,count=len(rows),verified=sum(r["verified"] for r in rows),
                        duplicates=[b["name"] for b in view["body"]["batches"].values() if b["fingerprint"]==token])
        if token!=data["fingerprint"]:
            raise RuntimeError("工作批次已变化，请重新预览")
        return dict(batch=s.archive(pid,data["rev"],data["name"],data.get("version",""),rows,assets,token,
                                    data.get("duplicate") is True))
    if action in ("compare","history"):
        with s.connect(pid) as db:
            event=ps._read(db)
        if event["rev"]!=data["rev"]:
            raise RuntimeError("项目有新修订")
        records=event["body"]["records"]
        row=records[data["record"]]
        if action=="history":
            return dict(history=row["history"])
        return ps.compare(row,records[data["other"]])
    if type(data.get("preview")) is not bool:
        raise ValueError("请指定预览或确认")
    return s.mutate(pid,data["rev"],action,data,data["preview"])
