"""Opt-in project archives. Each database is independent from review work and reference matching."""
from contextlib import contextmanager, closing
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import io
import json
import re
import sqlite3
import zlib
from PIL import Image

from dataset import atomic_path

SCHEMA = 1
STORE_ID = re.compile("[a-f0-9]{32}")
DDL = """
CREATE TABLE events(seq INTEGER PRIMARY KEY, rev TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
  stamp TEXT NOT NULL, parent TEXT REFERENCES events(rev), body BLOB NOT NULL, digest TEXT NOT NULL);
CREATE TABLE assets(digest TEXT PRIMARY KEY, pixels TEXT NOT NULL, width INTEGER, height INTEGER, data BLOB NOT NULL);
CREATE TABLE roles(asset TEXT REFERENCES assets(digest), item TEXT, role TEXT, event TEXT REFERENCES events(rev),
  PRIMARY KEY(asset,item,role,event));
CREATE TABLE sources(batch TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, event TEXT REFERENCES events(rev));
CREATE TABLE links(item TEXT, source TEXT, subject TEXT, event TEXT REFERENCES events(rev), PRIMARY KEY(item,event));
PRAGMA user_version=1;
"""


def can_undo(event):
    return bool(event["previous"] and not event["action"].startswith(
        ("归档","从备份","已撤销","冻结","切换版本","应用版本包")))


def uid():
    return uuid4().hex


def dump(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))


def digest(value):
    return sha256(dump(value).encode()).hexdigest()


def label(value,optional=False):
    if not isinstance(value,str) or len(value)>128 or (not optional and not value.strip()):
        raise ValueError("请填写不超过 128 字的名称或版本")
    return value.strip()


def identify(blob):
    with Image.open(io.BytesIO(blob)) as im:
        if im.format!="PNG" or max(im.size)>4096 or getattr(im,"is_animated",False):
            raise ValueError("项目图标必须是静态 PNG")
        rgba=im.convert("RGBA")
        rgba.paste((0,0,0,0),mask=rgba.getchannel("A").point(lambda a:255 if not a else 0))
        return sha256(blob).hexdigest(),sha256(str(im.size).encode()+rgba.tobytes()).hexdigest(),*im.size


def _append(db,body,kind,parent=None):
    rev=uid()
    stamp=datetime.now().isoformat(timespec="seconds")
    serialized=dump(body).encode()
    if len(serialized)>64*1024*1024:
        raise ValueError("项目索引过大，请分项目归档")
    db.execute("INSERT INTO events(rev,kind,stamp,parent,body,digest) VALUES(?,?,?,?,?,?)",
               (rev,kind,stamp,parent,zlib.compress(serialized,1),sha256(serialized).hexdigest()))
    return rev


def _read(db,rev=None):
    sql="SELECT rev,kind,stamp,parent,body,digest FROM events "
    row=db.execute(sql+("WHERE rev=?" if rev else "ORDER BY seq DESC LIMIT 1"),(rev,) if rev else ()).fetchone()
    if not row:
        raise ValueError("没有该项目修订")
    token,kind,stamp,parent,payload,expected=row
    try:
        decoder=zlib.decompressobj()
        serialized=decoder.decompress(payload,64*1024*1024+1)
    except (zlib.error,TypeError) as exc:
        raise ValueError("项目记录损坏，请检查备份") from exc
    if not decoder.eof or decoder.unused_data or sha256(serialized).hexdigest()!=expected:
        raise ValueError("项目记录校验失败，请从已核验备份恢复")
    body=json.loads(serialized)
    return dict(rev=token,action=kind,at=stamp,previous=parent,body=body)


def validate(db):
    if db.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA:
        raise ValueError("不支持此项目版本，请保留原文件并使用对应版本打开")
    if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("项目文件损坏")
    for d,p,w,h,blob in db.execute("SELECT * FROM assets"):
        if (d,p,w,h)!=identify(blob):
            raise ValueError("资产校验失败")
    expected=None
    assets={d for d, in db.execute("SELECT digest FROM assets")}
    from version_store import validate_snapshot
    for rev, in db.execute("SELECT rev FROM events ORDER BY seq"):
        event=_read(db,rev)
        if event["previous"]!=expected:
            raise ValueError("修订链不完整")
        expected=rev
        body=event["body"]
        if body.get("head") and body["head"] not in body["snapshots"]:
            raise ValueError("缺少当前版本")
        for key,snap in body["snapshots"].items():
            validate_snapshot(key,snap,assets)
        for record in body["records"].values():
            if any(record.get(k) and record[k] not in assets for k in ("icon","reference","official")):
                raise ValueError("缺少历史图标")
    return _read(db)


def audit(db):
    return [{"rev":r,"kind":k,"time":s} for r,k,s in db.execute(
        "SELECT rev,kind,stamp FROM events ORDER BY seq DESC LIMIT 100")]


def same_identity(a,b):
    return bool(a.get("entity") and a.get("version") and
        all(a.get(k)==b.get(k) for k in ("entity","variant","version","category")))


def compare(a,b):
    if not same_identity(a,b):
        raise ValueError("只允许比较人工核准的同一物品、类别、变体与版本")
    fields=[]
    for key in sorted(set(a["fields"])|set(b["fields"])):
        here,other=a["fields"].get(key,""),b["fields"].get(key,"")
        if here==other:
            continue
        fields.append(dict(field=key,current=here,other=other,
            allowed=bool(a["verified"] and b["verified"] and other and not here and key not in a["manual"]
                         and key not in a["conflicts"] and key not in b["conflicts"]
                         and not (key=="科普" and a.get("edu")=="无入口"))))
    return dict(fields=fields,visible_change=a.get("pixels")!=b.get("pixels"),byte_change=a.get("icon")!=b.get("icon"))


def completeness(r):
    required=["名称","图片"]
    if r["museum"]:
        required.extend(["地区","出没地","活跃季节","出没时间","活跃天气"])
        if r.get("edu")=="有入口":
            required.extend(["学名","科普"])
    else:
        required.append("描述")
    missing=[k for k in required if not (r.get("official") if k=="图片" else r["fields"].get(k))]
    unknown=bool(r["museum"] and r.get("edu") not in ("有入口","无入口"))
    return dict(missing=missing,unknown=unknown,complete=bool(not unknown and not missing and
                r["verified"] and r.get("entity") and r.get("version") and not r["conflicts"]))


def supplements(records):
    """Find verified counterparts across batches, never link by time proximity."""
    def key(r):
        f = r["fields"]
        if not r["museum"] or not r["verified"] or r["conflicts"] or not r["version"]:
            return None
        identity = r["category"],r["version"],r["variant"],f.get("编号"),f.get("名称")
        return identity if all(identity[:2]+identity[3:]) else None
    groups = {}
    for rid,r in records.items():
        if r["entity"] and key(r):
            groups.setdefault(key(r),[]).append((rid,r))
    for r in records.values():
        if r["entity"] or not key(r):
            continue
        own = r["fields"]
        for rid,other in groups.get(key(r),[]):
            prior = other["fields"]
            if other["batch"] == r["batch"] or any(own.get(k) and prior.get(k) and own[k]!=prior[k]
                                                    for k in ("尺寸","学名","地区","出没地")):
                continue
            extra = [k for k in ("学名","科普","简介","地区","出没地","活跃季节","活跃天气","出没时间")
                     if own.get(k) and not prior.get(k) and k not in other["manual"]
                     and not (other["edu"]=="无入口" and k in ("科普","学名"))]
            if extra:
                r.setdefault("supplements",[]).append(dict(other=rid,fields=extra))


def incremental(records):
    """Read-only hints for cross-batch holes with one unambiguous source value."""
    groups={}
    for key,r in records.items():
        if r["verified"] and r["entity"] and r["version"]:
            groups.setdefault((r["category"],r["entity"],r["variant"],r["version"]),[]).append((key,r))
    for siblings in groups.values():
        if len(siblings)<2:
            continue
        # Each value keeps representatives from at most two different batches.
        # Either one suffices to offer a comparison with a different batch.
        values={}
        for key,r in siblings:
            for field,text in r["fields"].items():
                if field=="类别" or not text:
                    continue
                sources=values.setdefault(field,{}).setdefault(text,{})
                if not r["conflicts"] and len(sources)<2:
                    sources.setdefault(r["batch"],key)
        for _,r in siblings:
            if r["conflicts"]:
                continue
            offers={}
            for field,choices in values.items():
                if (r["fields"].get(field) or field in r["manual"]
                        or field in ("学名","科普") and r["edu"]=="无入口"):
                    continue
                if len(choices)>1:
                    r.setdefault("disputed",[]).append(field)
                    continue
                sources=next(iter(choices.values()))
                other=next((key for batch,key in sources.items() if batch!=r["batch"]),None)
                if other:
                    offers.setdefault(other,[]).append(field)
            if offers:
                r["fills"]=[dict(other=k,fields=v) for k,v in offers.items()]


class Store:
    def __init__(self,root):
        self.root=Path(root)

    def path(self,pid):
        if not isinstance(pid,str) or not STORE_ID.fullmatch(pid):
            raise ValueError("项目标识无效")
        path=self.root/(pid+".sqlite3")
        if path.is_symlink():
            raise ValueError("请使用独立项目文件")
        return path

    @contextmanager
    def connect(self,pid,write=False,*,timeout=4):
        path=self.path(pid)
        if not path.is_file():
            raise ValueError("项目不存在")
        with closing(sqlite3.connect(path.resolve().as_uri()+("?mode=rw" if write else "?mode=ro"),
                                     timeout=timeout,uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA:
                raise ValueError("未知项目版本，已禁止修改。请用创建此项目的版本打开。")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    def create(self,name):
        pid=uid()
        self.root.mkdir(parents=True,exist_ok=True)
        with atomic_path(self.path(pid)) as tmp,closing(sqlite3.connect(tmp)) as db:
            db.executescript(DDL)
            _append(db,dict(name=label(name),batches={},records={},snapshots={}),"新建项目")
            db.commit()
            validate(db)
        return pid

    def heads(self,*,timeout=4):
        """Read one current revision per published project, without loading asset blobs."""
        for p in sorted(self.root.glob("*.sqlite3")):
            # After a crash atomic_path can leave an unpublished temporary file.
            # Keep it on disk. Only committed IDs can be opened as projects.
            if not STORE_ID.fullmatch(p.stem):
                continue
            try:
                with self.connect(p.stem,timeout=timeout) as db:
                    event=_read(db)
                label(event["body"]["name"])
            except (ValueError,OSError,sqlite3.Error,KeyError,TypeError,RecursionError):
                event=None
            yield p.stem,event

    def list(self):
        return [dict(id=pid,name=event["body"]["name"],at=event["at"]) if event else
                dict(id=pid,name="不可读取，请检查版本或备份",damaged=True)
                for pid,event in self.heads()]

    def view(self,pid,rev=None):
        with self.connect(pid) as db:
            data=_read(db,rev)
            data["events"]=audit(db)
            supplements(data["body"]["records"])
            incremental(data["body"]["records"])
            for r in data["body"]["records"].values():
                r["progress"]=completeness(r)
                r.pop("history",None)
                for page in r.get("pages",[]):
                    page.pop("path",None)
            return data

    def png(self,pid,key):
        with self.connect(pid) as db:
            row=db.execute("SELECT data FROM assets WHERE digest=?",(key,)).fetchone()
            if not row or sha256(row[0]).hexdigest()!=key:
                raise ValueError("项目图标不可用")
            return row[0]

    def backup(self,pid):
        folder=self.root/"backups"
        folder.mkdir(exist_ok=True)
        key=uid()
        dest=folder/(key+".sqlite3")
        with self.connect(pid) as db,atomic_path(dest) as tmp,closing(sqlite3.connect(tmp)) as out:
            db.backup(out)
            validate(out)
        info=dict(project=pid,sha=sha256(dest.read_bytes()).hexdigest(),name=dest.name)
        with atomic_path(dest.with_suffix(".json")) as tmp:
            tmp.write_text(dump(info),encoding="utf-8")
        return key

    def backups(self,pid):
        self.path(pid)
        result=[]
        for p in (self.root/"backups").glob("*.json"):
            if not STORE_ID.fullmatch(p.stem):
                continue
            try:
                meta=json.loads(p.read_text("utf-8"))
                if meta.get("project")==pid:
                    result.append(dict(key=p.stem,time=datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")))
            except (ValueError,OSError,AttributeError):
                continue
        return sorted(result,key=lambda x:x["time"],reverse=True)

    def restore(self,pid,key):
        if not isinstance(key,str) or not STORE_ID.fullmatch(key):
            raise ValueError("备份标识无效")
        src=self.root/"backups"/(key+".sqlite3")
        info=json.loads(src.with_suffix(".json").read_text("utf-8"))
        blob=src.read_bytes()
        if info["project"]!=pid or sha256(blob).hexdigest()!=info["sha"]:
            raise ValueError("备份摘要或项目不一致")
        new_id=uid()
        with atomic_path(self.path(new_id)) as tmp:
            tmp.write_bytes(blob)
            with closing(sqlite3.connect(tmp)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                event=validate(db)
                body=event["body"]
                body["name"]=body["name"]+"（恢复副本）"
                _append(db,body,"从备份恢复",event["rev"])
                db.commit()
        return new_id

    def archive(self,pid,rev,name,version,records,blobs,fingerprint,duplicate=False):
        if not records or digest(records)!=fingerprint:
            raise ValueError("待归档记录已变化")
        with self.connect(pid,True) as db:
            current=_read(db)
            if current["rev"]!=rev:
                raise RuntimeError("项目已变化，请刷新")
            body=current["body"]
            if not duplicate and any(b["fingerprint"]==fingerprint for b in body["batches"].values()):
                raise RuntimeError("本批已归档，请打开已有批次或明确另存")
            batch=uid()
            body["batches"][batch]=dict(name=label(name),version=label(version,True),fingerprint=fingerprint)
            for sha,blob in blobs.items():
                actual,pixels,w,h=identify(blob)
                if sha!=actual:
                    raise ValueError("图标摘要不一致")
                db.execute("INSERT OR IGNORE INTO assets VALUES(?,?,?,?,?)",(sha,pixels,w,h,blob))
            added=[]
            for row in records:
                key=uid()
                record=deepcopy(row)
                record.update(batch=batch,order=len(body["records"]),version=version.strip(),
                              entity="",variant="",official="",history=[])
                body["records"][key]=record
                added.append(key)
            newrev=_append(db,body,"归档 "+name,rev)
            db.execute("INSERT INTO sources VALUES(?,?,?)",(batch,fingerprint,newrev))
            for key in added:
                record=body["records"][key]
                for field in ("icon","reference"):
                    if record.get(field):
                        db.execute("INSERT INTO roles VALUES(?,?,?,?)",(record[field],key,field,newrev))
            return batch

    def mutate(self,pid,rev,action,data,preview=False):
        with self.connect(pid,not preview) as db:
            current=_read(db)
            if current["rev"]!=rev:
                raise RuntimeError("项目有新修订，请刷新后重新核对")
            body=current["body"]
            records=body["records"]
            key=data.get("record")
            author=data.get("other")
            row=records.get(key)
            other=records.get(author)
            log=[]
            affected=[]
            if action=="undo":
                if not can_undo(current):
                    raise ValueError("当前操作不支持撤销")
                prev=_read(db,current["previous"])
                body=prev["body"]
                affected=[k for k,v in records.items() if body["records"].get(k)!=v]
                log.append("撤销 "+current["action"]+"。保留历史版本。")
                title="已撤销 "+current["action"]
            elif row:
                affected=[key]
                name=row["fields"].get("名称","")
                if action=="unassign":
                    if not row["entity"]:
                        raise ValueError("该来源尚未分配")
                    if row["official"]:
                        raise ValueError("此条已有正式成品，请先核对历史修订")
                    row.update(entity="",variant="")
                    title="退回未分配"
                    log.append("解除本条来源的身份关联，保留原图、文字和历史修订。")
                elif action in ("link","new","split"):
                    if not row["verified"] or not name:
                        raise ValueError("请先逐条核准文字和身份")
                    if action=="link":
                        if not other or not other["entity"] or other["category"]!=row["category"] or author==key:
                            raise ValueError("请选择当前项目同类别的已建档物品")
                        entity=other["entity"]
                        title="合并到 "+other["fields"].get("名称","")
                    else:
                        entity=uid()
                        title="拆为独立物品" if action=="split" else "新建物品"
                    variant=label(data.get("variant",""),True)
                    version=label(data.get("version",""),True)
                    row.update(entity=entity,variant=variant,version=version)
                    log.append(f"{name} → {title} · {variant or '标准'} · {version or '版本待核'}")
                    log.append(f"随本条移动全部 {len(row['pages'])} 个来源页。历史成品不替换。")
                elif action=="verify":
                    if not name:
                        raise ValueError("请先补全名称")
                    row["verified"]=True
                    row["conflicts"]=[]
                    title="人工核准记录"
                    log.append("已逐项核对身份、正文和冲突。仅核准本项目记录，不代替工作区确认。")
                elif action=="detach":
                    i=data.get("page")
                    if type(i) is not int or not 0<=i<len(row["pages"]) or len(row["pages"])<2:
                        raise ValueError("请选择一张副页")
                    page=row["pages"][i]
                    if not page["id"] or page["id"]==row["source"] or not any(
                            p["id"]==row["source"] for p in row["pages"]):
                        raise ValueError("无法确定主图归属，请在工作台核对后再归档")
                    title="拆出副页"
                    log.append(f"仅拆出第 {i+1} 页。主图和原修订留在原记录。新记录无成品，双方均需重新核实。")
                    row["pages"].pop(i)
                    row["verified"]=False
                    added=uid()
                    child=deepcopy(row)
                    child.update(source=page["id"],order=len(records),pages=[page],fields=page["values"],
                                 entity="",variant="",history=[],manual=[],conflicts=[],official="",icon="",
                                 reference="",binding={},params={},dimensions=[],pixels="",edu="待核",revision="")
                    records[added]=child
                    affected.append(added)
                elif action=="official":
                    if not row.get("entity") or not row["verified"] or not row["version"] or not row.get("icon"):
                        raise ValueError("请先核对物品、版本和工作图")
                    title="指定正式成品"
                    row["official"]=row["icon"]
                    log.append("把工作图指定为此记录的正式图，不更改素材库和其他记录。")
                elif action=="edit":
                    field=data.get("field")
                    value=data.get("value")
                    if field not in row["fields"] or not isinstance(value,str) or len(value)>100000:
                        raise ValueError("无效的修订字段")
                    if field=="类别":
                        raise ValueError("类别属于身份，需拆分或重新归档")
                    title="人工修订 "+field
                    self._edit(row,field,value,key)
                    log.append(title+" → "+(value or "人工留空"))
                elif action=="edu":
                    value=data.get("value")
                    if value not in ("有入口","无入口","待核"):
                        raise ValueError("科普入口状态无效")
                    row["edu"]=value
                    title="标记科普入口"
                    log.append(title+" → "+value)
                elif action in ("fill","image"):
                    if not other or author==key:
                        raise ValueError("请选择另一条记录")
                    diff=compare(row,other)
                    if action=="fill":
                        selected=data.get("fields")
                        allowed={f["field"] for f in diff["fields"] if f["allowed"] and f["field"]!="类别"}
                        allowed={f for f in allowed if not any(same_identity(row,r) and r["verified"] and
                                  r["fields"].get(f) and r["fields"][f]!=other["fields"][f] for r in records.values())}
                        if not isinstance(selected,list) or not selected or not set(selected)<=allowed:
                            raise ValueError("无法覆盖人工值、待核或冲突字段")
                        for k in dict.fromkeys(selected):
                            self._edit(row,k,other["fields"][k],author)
                            log.append(k+" ← "+other["fields"][k])
                        title="跨批补齐字段"
                    else:
                        if not other["verified"] or not other.get("official"):
                            raise ValueError("对方没有已核成品")
                        if row.get("pixels")==db.execute("SELECT pixels FROM assets WHERE digest=?",
                                                       (other["official"],)).fetchone()[0]:
                            raise ValueError("可见像素相同，无需换图")
                        title="选用历史图标"
                        row["icon"]=other["official"]
                        row["pixels"]=db.execute("SELECT pixels FROM assets WHERE digest=?",(row["icon"],)).fetchone()[0]
                        row["verified"]=False
                        log.append("替换本条工作图。原正式图保留，需重新核实。")
                else:
                    raise ValueError("未知修改")
            else:
                raise ValueError("请选择有效记录")
            if preview:
                return dict(summary=log,affected=affected)
            newrev=_append(db,body,title,rev)
            for k in affected:
                if k not in body["records"]:
                    continue
                r=body["records"][k]
                db.execute("INSERT INTO links VALUES(?,?,?,?)",(k,r["source"],r["entity"],newrev))
                for role in ("icon","official"):
                    if r.get(role):
                        db.execute("INSERT INTO roles VALUES(?,?,?,?)",(r[role],k,role,newrev))
            return dict(rev=newrev)

    @staticmethod
    def _edit(row,key,value,source):
        previous=row["fields"].get(key,"")
        row["history"].append(dict(key=key,before=previous,after=value,source=source))
        row["fields"][key]=value
        row["verified"]=False
        if key not in row["manual"]:
            row["manual"].append(key)
