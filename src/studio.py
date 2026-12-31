"""Data-only local profiles and opt-in, manually reviewed subject crops."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from threading import RLock
from uuid import uuid4

from PIL import Image,PngImagePlugin

from dataset import atomic_path
import game_spaces
from local_preferences import validate as validate_settings

PRESETS=("recording","new","version","images","library","gaps")
REGIONS={"icon","title","description"}
LOCK=RLock()
MARKER="CutoutLab.Subject"
LIMIT=64*1024*1024


def text(value,limit):
    if (not isinstance(value,str) or len(value)>limit or any(
            (ord(c)<32 and c not in "\n\t") or 0xd800<=ord(c)<=0xdfff for c in value)):
        raise ValueError("请检查文字长度和格式")
    return value.strip()


def layout(value):
    def point(p,n):
        return isinstance(p,list) and len(p)==n and all(type(v) is int for v in p)
    if (not isinstance(value,dict) or set(value)!={"size","anchor","regions"}
            or not point(value["size"],2) or not point(value["anchor"],2)):
        raise ValueError("模板尺寸或锚点无效")
    (w,h),(x,y),regions=value["size"],value["anchor"],value["regions"]
    if (not 32<=w<=8192 or not 32<=h<=8192 or w*h>24000000 or not 0<=x<w or not 0<=y<h
            or not isinstance(regions,dict) or not {"icon"}<=regions.keys()<=REGIONS):
        raise ValueError("请在截图内标记锚点和主体")
    for key,p in regions.items():
        if not point(p,4):
            raise ValueError("需要整数坐标")
        l,t,r,b=p
        if not (0<=l<r<=w and 0<=t<b<=h and min(r-l,b-t)>=8 and max(r-l,b-t)<=4096):
            raise ValueError("范围太小、太大或越界")
        if key=="icon" and (min(r-l,b-t)<20 or max(r-l,b-t)>2048):
            raise ValueError("主体边长须为 20 至 2048 像素")
    return value


def profile(value):
    if not isinstance(value,dict) or set(value)!={"name","preset","settings","layout"}:
        raise ValueError("仅支持已知字段的本机工作流")
    name=text(value["name"],40)
    if not name or name!=value["name"] or "\n" in name or value["preset"] not in PRESETS:
        raise ValueError("请核对工作流名称和用途")
    validate_settings("batch",value["settings"])
    if value["layout"] is not None:
        if value["preset"] not in ("new","images"):
            raise ValueError("此用途不需要截图模板")
        layout(value["layout"])
    return value


def profiles(root,payload):
    if not isinstance(payload,dict) or not payload.keys()<={"op","profile","name","revision"}:
        raise ValueError("请检查工作流请求")
    op=payload.get("op","list")
    path=Path(root)/"out"/"studio.json"
    with LOCK:
        if path.is_symlink() or path.resolve()!=path.absolute():
            raise ValueError("请检查游戏空间目录")
        db=dict(space=game_spaces.TAG,revision="new",items=[],previous=None)
        if path.exists():
            if path.stat().st_size>524288:
                raise ValueError("工作流记录过大")
            db=json.loads(path.read_bytes())
            if (not isinstance(db,dict) or set(db)!={"space","revision","items","previous"}
                    or db["space"]!=game_spaces.TAG or not isinstance(db["revision"],str)):
                raise ValueError("记录不属于此游戏空间")
            for items in [db["items"]]+([db["previous"]] if db["previous"] is not None else []):
                if (not isinstance(items,list) or len(items)>40 or
                        len({profile(p)["name"]for p in items})!=len(items)):
                    raise ValueError("请检查工作流记录")
        if op=="history":
            current={p["name"]:p for p in db["items"]}
            previous={p["name"]:p for p in db["previous"] or []}
            changes=[]
            if db["previous"] is not None:
                for name in sorted(set(current)|set(previous)):
                    if current.get(name)!=previous.get(name):
                        kind="恢复" if name not in current else "移除" if name not in previous else "还原设置"
                        changes.append(dict(name=name,action=kind))
                if not changes and db["previous"]!=db["items"]:
                    changes.append(dict(name="常用列表",action="还原排序"))
            return dict(changes=changes,revision=db["revision"])
        if op=="preview":
            return dict(preview=profile(payload.get("profile")))
        if op!="list":
            if db["revision"]!=payload.get("revision"):
                raise RuntimeError("工作流已变更，请重新核对")
            saved=db["items"]
            if op=="undo" and db["previous"] is not None:
                db["items"]=db["previous"]
            elif op=="save":
                item=profile(payload.get("profile"))
                db["items"]=[item]+[p for p in saved if p["name"]!=item["name"]]
                if len(db["items"])>40:
                    raise ValueError("每个游戏最多保存 40 个工作流")
            elif op=="remove" and any(p["name"]==payload.get("name") for p in saved):
                db["items"]=[p for p in saved if p["name"]!=payload["name"]]
            else:
                raise ValueError("请选择可用的操作")
            db["previous"]=saved
            db["revision"]=uuid4().hex
            path.parent.mkdir(parents=True,exist_ok=True)
            with atomic_path(path) as tmp:
                tmp.write_text(json.dumps(db,ensure_ascii=False),"utf8")
        return dict(revision=db["revision"],items=db["items"],undo=db["previous"] is not None)


def image_field(file,icon=False):
    blob=file.stream.read(12*1024*1024+1)
    if len(blob)>12*1024*1024:
        raise ValueError("单张选区请控制在 12 MiB 以内")
    with Image.open(BytesIO(blob),formats=["PNG"]) as im:
        if (im.is_animated or min(im.size)<(20 if icon else 8) or max(im.size)>(2048 if icon else 4096)
                or im.width*im.height>4194304):
            raise ValueError("请选择清晰的静态小图")
        result=im.convert("RGBA" if icon else "RGB")
    result.info.clear()
    if icon and (not result.getbbox() or all(lo==hi for lo,hi in result.getextrema())):
        raise ValueError("主体框只有空白或纯色")
    return result,sha256(blob).hexdigest()


def read_text(fields):
    from ocr_desc import get_ocr
    import numpy as np
    out={}
    if not fields or not fields.keys()<={"title","description"}:
        raise ValueError("请先框选标题或描述")
    for key,file in fields.items():
        crop,_=image_field(file)
        if crop.width*crop.height>2000000:
            raise ValueError("请缩小文字选区")
        words,_=get_ocr()(np.asarray(crop))
        out[key]=('' if key=="title" else '\n').join(w.strip() for _,w,_ in words or [])
    return out


@contextmanager
def stage(meta,files,uploads):
    if (not isinstance(meta,dict) or set(meta)!={"token","items"} or not isinstance(meta["token"],str)
            or not re.fullmatch("[0-9a-f]{32}",meta["token"]) or not isinstance(meta["items"],list)
            or not 1<=len(meta["items"])==len(files)<=16):
        raise ValueError("请核对选中的主体与预览")
    folder=uploads/("subject-"+meta["token"])
    folder.mkdir(parents=True)
    paths=[]
    try:
        for i,(row,file) in enumerate(zip(meta["items"],files,strict=True),1):
            icon,digest=image_field(file,True)
            if (not isinstance(row,dict) or set(row)!={"digest","title","description"}
                    or digest!=row["digest"]):
                raise ValueError("主体与预览不一致")
            data=dict(title=text(row["title"],80),description=text(row["description"],2048),
                      space=game_spaces.TAG)
            path=folder/f"未命名-主体-{i:02}.png"
            paths.append(path)
            marker=PngImagePlugin.PngInfo()
            marker.add_text(MARKER,"1")
            icon.save(path,"PNG",pnginfo=marker)
            data["digest"]=sha256(path.read_bytes()).hexdigest()
            path.with_suffix(".json").write_text(json.dumps(data,ensure_ascii=False),"utf8")
        yield paths
    except BaseException:
        for path in paths:
            path.with_suffix(".json").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        folder.rmdir()
        raise


def is_subject(img):
    return img.info.get(MARKER)=="1"


def subject(path,digest):
    # A copied or externally edited PNG can be processed, but cannot supply text.
    fallback=dict(name=path.stem,subject=True,name_suspect=True)
    if (not re.fullmatch(r"未命名-主体-[0-9]{2}\.png",path.name)
            or not re.fullmatch("subject-[0-9a-f]{32}",path.parent.name)):
        return fallback
    try:
        side=path.with_suffix(".json")
        if (path.parent.parent!=game_spaces.HOME/"out"/"uploads" or side.resolve()!=side.absolute()
                or side.is_symlink() or side.stat().st_size>16384):
            return fallback
        data=json.loads(side.read_bytes())
        if (not isinstance(data,dict) or set(data)!={"title","description","space","digest"}
                or data["space"]!=game_spaces.TAG or digest!=data["digest"]):
            return fallback
        title=text(data["title"],80)
        return dict(fallback,name=title or path.stem,desc=text(data["description"],2048))
    except (ValueError,OSError,RecursionError):
        return fallback
