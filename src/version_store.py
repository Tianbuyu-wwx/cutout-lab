"""Immutable version views. Applying an update never rewrites live work or prior snapshots."""
import io
import json
import re
from uuid import uuid4
import zipfile

from PIL import Image
from dataset import atomic_path
from delivery import text_value
from proofdata import FIELDS
from project_store import _append, _read, digest, dump, identify, label

FORMAT = 1
MAX_FILES = 4000
MAX_BODY = 32*1024*1024
KEY = re.compile(r"[0-9a-f]{64}")


def check_id(value):
    if not isinstance(value,str) or not KEY.fullmatch(value):
        raise ValueError("版本或图标标识无效")
    return value


def put(db,blob):
    meta=identify(blob)
    db.execute("INSERT OR IGNORE INTO assets VALUES(?,?,?,?,?)",(*meta,blob))
    return meta[0]


def get(db,sha):
    row=db.execute("SELECT data FROM assets WHERE digest=?",(check_id(sha),)).fetchone()
    if not row or identify(row[0])[0]!=sha:
        raise ValueError("快照依赖的图标缺失或损坏")
    return row[0]


def canonical(db,source):
    if not source:
        return ""
    with Image.open(io.BytesIO(get(db,source))) as im:
        pixels=im.convert("RGBA")
        pixels.info.clear()
        pixels.paste((0,0,0,0),mask=pixels.getchannel("A").point(lambda v:255 if not v else 0))
        out=io.BytesIO()
        pixels.save(out,"PNG")
    return put(db,out.getvalue())


def freeze(db,body,batches,version,complete):
    version=label(version,True)
    if not isinstance(batches,list) or not batches or not set(batches)<=body["batches"].keys():
        raise ValueError("请先选择有效批次")
    if type(complete)!=bool:
        raise ValueError("请核对覆盖范围")
    rows={}
    pending=[]
    categories=set()
    for rid,r in sorted(body["records"].items(),key=lambda p:p[1]["order"]):
        if r["batch"] not in batches:
            continue
        if r["version"] and r["version"]!=version:
            raise ValueError("批次含其他已知版本，请分别归档后再选")
        categories.add(r["category"])
        source=dict(batch=r["batch"],record=rid,pages=[dict(id=digest(p["id"]),digest=p.get("digest",""),
                    tab=p["tab"],fields=sorted(set(p.get("fields") or {}) & set(FIELDS))) for p in r["pages"]])
        if not (version and r["version"] and r["entity"] and r["verified"] and not r["conflicts"]):
            pending.append(dict(name=r["fields"].get("名称",""),reason="身份、冲突或版本待核",source=source))
            continue
        key=digest([r["category"],r["entity"],r["variant"]])
        blob=canonical(db,r["official"] or r["icon"])
        item=dict(category=r["category"],entity=r["entity"],variant=r["variant"],fields=r["fields"],
                  manual=sorted(r["manual"]),icon=blob,official=bool(r["official"]),sources=[source])
        if key not in rows:
            rows[key]=item
        elif all(item[k]==rows[key][k] for k in ("fields","icon","official")):
            rows[key]["sources"].append(source)
            rows[key]["manual"]=sorted(set(rows[key]["manual"])|set(item["manual"]))
        else:
            pending.append(dict(name=item["fields"].get("名称",""),reason="同一变体有不同版本记录",source=source))
            rows[key]["conflict"]=True
    for key in list(rows):
        if rows[key].get("conflict"):
            item=rows.pop(key)
            for src in item["sources"]:
                pending.append(dict(name=item["fields"].get("名称",""),reason="同一变体有不同版本记录",source=src))
    if not rows and not pending:
        raise ValueError("所选批次无记录")
    return dict(version=version,scope=sorted(set(batches)),categories=sorted(categories),
                complete=bool(complete and not pending and version),items=rows,pending=pending)


def changes(old,new):
    before,after=old["items"],new["items"]
    result=[]
    for k in sorted(set(before)|set(after)):
        a,b=before.get(k),after.get(k)
        item=b or a
        fields=[]
        if not b:
            kinds=["疑似移除" if new["complete"] and a["category"] in new["categories"] else "无法判断"]
        elif not a:
            kinds=["新增"]
        else:
            fields=[name for name in dict.fromkeys([*a["fields"],*b["fields"]])
                    if a["fields"].get(name)!=b["fields"].get(name)]
            kinds=[]
            if fields:
                kinds.append("字段变更")
            if a["icon"]!=b["icon"]:
                kinds.append("图标变更")
            if a["official"]!=b["official"]:
                kinds.append("正式图状态变更")
            if a["manual"]!=b["manual"]:
                kinds.append("人工修订标记变更")
            if not kinds and a!=b:
                kinds.append("仅来源变化")
        if kinds:
            result.append(dict(key=k,kinds=kinds,fields=fields,name=item["fields"].get("名称",""),
                               category=item["category"],variant=item["variant"]))
    return result


def assets(snap):
    return {check_id(r["icon"]) for r in snap["items"].values() if r["icon"]}


def strings(values,allowed=None):
    return (isinstance(values,list) and all(isinstance(s,str) and (allowed is None or s in allowed)
                                            for s in values) and len(set(values))==len(values))


def opaque(value):
    return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{32}",value)


def source_ok(src,scope):
    if (not isinstance(src,dict) or set(src)!={"batch","record","pages"} or not opaque(src["record"])
            or src["batch"] not in scope or not isinstance(src["pages"],list) or not src["pages"]):
        return False
    for page in src["pages"]:
        if (not isinstance(page,dict) or set(page)!={"id","digest","tab","fields"} or
                not isinstance(page["tab"],str) or not strings(page["fields"],FIELDS)):
            return False
        check_id(page["id"])
        if page["digest"]!="":
            check_id(page["digest"])
    return True


def check_text(value):
    if isinstance(value,dict):
        for k,v in value.items():
            text_value(k)
            check_text(v)
    elif isinstance(value,list):
        for v in value:
            check_text(v)
    elif isinstance(value,str):
        text_value(value)


def validate_snapshot(key,snap,known):
    if (not isinstance(snap,dict) or set(snap)!={"version","scope","complete","categories","items","pending"}
            or digest(snap)!=key or type(snap["complete"])!=bool or not isinstance(snap["items"],dict)
            or not isinstance(snap["pending"],list) or not isinstance(snap["version"],str)
            or not all(strings(snap[k]) and snap[k] for k in ("scope","categories"))
            or not all(opaque(b) for b in snap["scope"]) or not (snap["pending"] or snap["items"])
            or snap["items"] and not snap["version"].strip()
            or snap["complete"] and (snap["pending"] or not snap["version"])):
        raise ValueError("快照校验失败")
    for p in snap["pending"]:
        if (not isinstance(p,dict) or set(p)!={"name","reason","source"}
                or not all(isinstance(p[k],str) for k in ("name","reason"))
                or not source_ok(p["source"],snap["scope"])):
            raise ValueError("待核记录来源无效")
    for k,v in snap["items"].items():
        if (not isinstance(v,dict) or set(v)!={"category","entity","variant","fields","icon","official","manual","sources"}
                or digest([v["category"],v["entity"],v["variant"]])!=k or not v["entity"]
                or not all(isinstance(v[j],str) for j in ("category","entity","variant","icon"))
                or type(v["official"])!=bool or (v["official"] and not v["icon"])
                or v["category"] not in snap["categories"] or not isinstance(v["fields"],dict)
                or not set(v["fields"])<=set(FIELDS) or not strings(v["manual"],v["fields"])
                or not all(isinstance(x,str) for x in v["fields"].values())
                or not isinstance(v["sources"],list) or not v["sources"]
                or not all(source_ok(s,snap["scope"]) for s in v["sources"])):
            raise ValueError("快照身份或来源无效")
    if not assets(snap)<=known:
        raise ValueError("缺少依赖图标")


def snapshot(body,key):
    if not key or key not in body["snapshots"]:
        raise ValueError("请选择已有版本")
    return body["snapshots"][key]


def require_current(db,rev):
    event=_read(db)
    if event["rev"]!=rev:
        raise RuntimeError("项目已变化，请重新预览")
    return event["body"]


def publish(db,body,rev,snap,kind):
    key=digest(snap)
    if key==body.get("head"):
        return dict(rev=rev,head=key,repeated=True)
    validate_snapshot(key,snap,{d for d, in db.execute("SELECT digest FROM assets")})
    body["snapshots"][key]=snap
    body["head"]=key
    return dict(rev=_append(db,body,kind,rev),head=key,repeated=False)


def save_version(store,pid,rev,data):
    with store.connect(pid,True) as db:
        body=require_current(db,rev)
        if data["action"]=="switch":
            snap=snapshot(body,data["key"])
            for sha in assets(snap):
                get(db,sha)
            return publish(db,body,rev,snap,"切换版本")
        snap=freeze(db,body,data["batches"],data["version"],data.get("complete",False))
        return publish(db,body,rev,snap,"冻结版本")


def make_package(store,pid,rev,base,target,dest,selection=None):
    with store.connect(pid) as db:
        body=require_current(db,rev)
        b=snapshot(body,target)
        a=snapshot(body,base) if base else None
        if base==target:
            raise ValueError("请选不同的起点与终点")
        items=b["items"]
        if a:
            delta={k for k,r in items.items() if r!=a["items"].get(k)}
            if selection is not None:
                if not isinstance(selection,list) or not set(selection)<=delta or not selection:
                    raise ValueError("请选择有效的新增或更新项")
                if set(selection)!=delta or set(a["items"])-set(items):
                    items={**a["items"],**{k:items[k] for k in selection}}
                    b={**b,"items":items,"complete":False,
                       "categories":sorted(set(a["categories"])|set(b["categories"])),
                       "scope":sorted(set(a["scope"])|set(b["scope"]))}
                    target=digest(b)
                delta=set(selection)
        else:
            delta=set(items)
        required=assets(b)
        existing=required & assets(a) if a else set()
        missing=required-existing
        if len(missing)>MAX_FILES:
            raise ValueError("请分批更新")
        header=dict(format=FORMAT,base=base,target=target,scope={k:v for k,v in b.items() if k!="items"},
                    entries={k:items[k] for k in sorted(delta)},members=sorted(items),
                    dependencies=sorted(existing),files=sorted(missing),
                    changes=changes(a,b) if a else [],pending=len(b["pending"]))
        import game_spaces
        game_spaces.stamp(header)
        check_text(header)
        payload=dump(header).encode()
        if len(payload)>MAX_BODY:
            raise ValueError("版本索引过大")
        path=dest/(("版本增量" if base else "版本全量")+"_"+uuid4().hex[:12]+".zip")
        with atomic_path(path) as tmp:
            with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
                z.writestr("version.json",payload)
                for sha in sorted(missing):
                    z.writestr(f"icons/{sha}.png",get(db,sha))
            with zipfile.ZipFile(tmp) as z:
                if z.testzip() or max(i.file_size for i in z.infolist())>MAX_BODY or sum(i.file_size for i in z.infolist())>1024**3:
                    raise ValueError("版本包损坏或超过 1 GB")
        return dict(path=str(path),head=target,files=len(missing),items=len(delta),dependencies=len(existing))

def load_package(store,pid,rev,path,apply=False,expected=""):
    """Parse a bounded allowlist, simulate reconstruction and validate before publishing."""
    with store.connect(pid,apply) as db,zipfile.ZipFile(path) as z:
        body=require_current(db,rev)
        info=z.infolist()
        if (len(info)>MAX_FILES+1 or sum(x.file_size for x in info)>1024**3 or
                any(x.file_size>MAX_BODY or x.flag_bits&1 for x in info) or
                len({x.filename for x in info})!=len(info) or "version.json" not in z.namelist()):
            raise ValueError("更新包结构异常")
        import game_spaces
        manifest=json.loads(z.read("version.json"))
        game_spaces.check(manifest)
        manifest.pop("space", None)
        if (not isinstance(manifest,dict) or set(manifest)!={"format","base","target","scope","entries",
                "members","dependencies","files","changes","pending"} or type(manifest["format"])!=int or
                not isinstance(manifest["base"],str) or type(manifest["pending"])!=int or
                not all(strings(manifest[k]) for k in ("members","dependencies","files")) or
                not isinstance(manifest["entries"],dict) or not isinstance(manifest["scope"],dict)
                or "items" in manifest["scope"]):
            raise ValueError("更新包清单异常")
        check_text(manifest)
        token=digest(manifest)
        if apply and (not expected or expected!=token):
            raise RuntimeError("更新包与预览不一致")
        if manifest["format"]!=FORMAT:
            raise ValueError("不支持此更新版本")
        target=check_id(manifest["target"])
        base=manifest["base"]
        current=body.get("head","")
        if base and current not in (base,target):
            raise ValueError("基线不匹配，请先打开对应全量包")
        previous=snapshot(body,base) if base else None
        dependencies=set(manifest["dependencies"])
        pending=set(manifest["files"])
        if (dependencies & pending or len(pending)!=len(manifest["files"]) or
                len(dependencies)!=len(manifest["dependencies"]) or
                set(z.namelist())!={"version.json",*(f"icons/{check_id(s)}.png" for s in pending)}):
            raise ValueError("更新包文件列表不一致")
        if dependencies and (not previous or not dependencies<=assets(previous)):
            raise ValueError("依赖不属于基线")
        for sha in dependencies:
            get(db,sha)
        chosen=set(manifest["members"])
        entries=manifest["entries"]
        old=previous["items"] if previous else {}
        if (len(chosen)!=len(manifest["members"]) or not set(entries)<=chosen or
                not chosen<=(set(old)|set(entries))):
            raise ValueError("增量成员缺失")
        items={k:entries.get(k,old.get(k)) for k in chosen}
        rebuilt={**manifest["scope"],"items":items}
        validate_snapshot(target,rebuilt,dependencies|pending)
        if assets(rebuilt)!=dependencies|pending:
            raise ValueError("依赖清单不完整")
        if (manifest["changes"]!=(changes(previous,rebuilt) if previous else [])
                or manifest["pending"]!=len(rebuilt["pending"])):
            raise ValueError("变更清单不一致")
        for sha in sorted(pending):
            data=z.read(f"icons/{sha}.png")
            if identify(data)[0]!=sha:
                raise ValueError("图标摘要不匹配")
            if apply:
                put(db,data)
        if apply:
            return publish(db,body,rev,rebuilt,"应用版本包")
        prior=snapshot(body,current)["items"] if current else {}
        return dict(token=token,version=rebuilt["version"],total=len(items),repeated=current==target,
                    added=len(chosen-set(prior)),updated=sum(v!=prior[k] for k,v in items.items() if k in prior),
                    skipped=sum(v==prior.get(k) for k,v in items.items()),absent=len(set(prior)-chosen),
                    pending=len(rebuilt["pending"]),complete=rebuilt["complete"],base=base,target=target)
