"""Local asset planning. A source image or OCR reading is never renamed or overwritten."""
import hashlib
import io
import json
import re
import unicodedata
from pathlib import Path
from uuid import uuid4
import zipfile

from PIL import Image

import dataset
import delivery
import image_features
import library_match
import proofdata
import review


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def filename(name):
    if (not isinstance(name,str) or not name.strip() or name!=name.strip() or name.endswith(".")
            or re.search(r'[<>:"/\\|?*\x00-\x1f]',name) or delivery.DEVICE.match(name)
            or len(name.encode("utf-16-le"))>168):
        raise ValueError("名称为空、过长或不能作为 Windows 文件名")
    return unicodedata.normalize("NFC",name)


def pairing(lines, pairs, ids):
    if not isinstance(lines,list) or not isinstance(pairs,dict) or len(lines)>5000:
        raise ValueError("名称列表无效或超过 5000 行")
    if any(not isinstance(n,str) or len(n)>256 or "\n" in n or "\r" in n for n in lines):
        raise ValueError("请按行填写名称")
    for k,i in pairs.items():
        if k not in ids or type(i)!=int or not 0<=i<len(lines) or not lines[i].strip():
            raise ValueError("图片或名称行无效")
    if len(set(pairs.values()))!=len(pairs):
        raise ValueError("同一行不能分配到多张图片")
    return dict(lines=lines,pairs=pairs)


def plan_names(rows, plan):
    occupied={}
    results=[]
    for key,row in rows.items():
        tick=plan["pairs"].get(key)
        before=row.get("名称","")
        proposed=before if tick is None else plan["lines"][tick]
        error=""
        try:
            proposed=filename(proposed)
        except ValueError as e:
            error=str(e)
        if proposed:
            occupied.setdefault(str(proposed).casefold(),[]).append(key)
        if tick is not None:
            results.append(dict(id=key,line=tick+1,before=before,name=proposed,
                                target=proposed+".png",error=error,rev=review.revision(row,dataset.DATA)))
    for change in results:
        if not change["error"] and len(occupied[change["name"].casefold()])>1:
            change["error"]="与其他条目重名"
    return results


def groups(rows):
    queries=[]
    meta={}
    for key,row in rows.items():
        path=row.get("图标")
        if not dataset.is_icon_name(path):
            continue
        try:
            buf=(dataset.DATA/path).read_bytes()
            ft=image_features.extract(buf)
            with Image.open(io.BytesIO(buf)) as im:
                w,h=im.size
            meta[key]=dict(width=w,height=h,pixels=ft["digest"],issues=ft["issues"])
            queries.append(dict(id=key,feature=ft))
        except (ValueError,SyntaxError,OSError):
            continue
    lookup={q["id"]:q["feature"] for q in queries}
    result=[]
    for ids in library_match.group_queries(queries):
        checks=[]
        for i,a in enumerate(ids):
            for b in ids[:i]:
                shape,texture=library_match._compare(*(library_match.unpack(lookup[x])[1] for x in (a,b)))
                checks.append(dict(left=a,right=b,shape=round(float(shape),4),texture=round(float(texture),4),
                                   exact=meta[a]["pixels"]==meta[b]["pixels"]))
        result.append(dict(ids=ids,checks=checks,exact=all(p["exact"] for p in checks)))
    return dict(groups=result,meta=meta)


def group_edits(data, ids):
    used=set()
    if not isinstance(data,list) or len(data)>len(ids):
        raise ValueError("分组格式无效")
    for g in data:
        members=g["ids"]
        if (not isinstance(members,list) or not members or not set(members)<=ids or len(members)!=len(set(members))
                or used.intersection(members) or g["representative"] not in members or
                not isinstance(g.get("reason",""),str) or len(g.get("reason",""))>200):
            raise ValueError("分组成员或代表无效")
        used.update(members)
    return data


def _resize_subject(subject, dims):
    """Keep the usual filtered pixels. Recover coverage only if an outer edge rounded away."""
    scaled=subject.resize(dims, Image.Resampling.LANCZOS)
    w,h=dims
    bbox=scaled.getchannel("A").getbbox()
    if bbox==(0,0,w,h):
        return scaled,0
    import numpy as np
    # Projection of source pixel centres. A contributing speck below the first
    # representable opacity level gets just 1/255 and its own unassociated RGB.
    # Limit the repair to the lost fringe, never fill a hole in the surviving box.
    left,top,right,bottom=bbox or (0,0,0,0)
    sw,sh=subject.size
    out=np.array(scaled)
    px=((2*np.arange(sw,dtype=np.int64)+1)*w)//(2*sw)
    count=0
    for y0 in range(0,sh,128):
        y1=min(sh,y0+128)
        py=((2*np.arange(y0,y1,dtype=np.int64)+1)*h)//(2*sh)
        fringe=((px<left)|(px>=right))[None,:] | ((py<top)|(py>=bottom))[:,None]
        if not fringe.any():
            continue
        src=np.asarray(subject.crop((0,y0,sw,y1)))
        sy,sx=np.nonzero(fringe & (src[:,:,3]>0))
        if not len(sx):
            continue
        dest,first=np.unique(py[sy]*w+px[sx],return_index=True)
        dy,dx=divmod(dest,w)
        keep=out[dy,dx,3]==0
        dy,dx,first=dy[keep],dx[keep],first[keep]
        out[dy,dx,:3]=src[sy[first],sx[first],:3]
        out[dy,dx,3]=1
        count+=len(first)
    return Image.fromarray(out),count


def render(blob,size,percent):
    if type(size)!=int or size not in (256,512,1024) or type(percent)!=int or not 50<=percent<=98:
        raise ValueError("请选择 256、512 或 1024，主体占比为 50 到 98")
    with Image.open(io.BytesIO(blob)) as im:
        if im.format!="PNG":
            raise ValueError("仅支持 PNG 成品")
        rgba=im.convert("RGBA")
    alpha=rgba.getchannel("A")
    bbox=alpha.getbbox()
    if not bbox or alpha.getextrema()[0]==255:
        raise ValueError("空图或没有透明背景，请先重核")
    subject=rgba.crop(bbox)
    longest=round(size*percent/100)
    factor=longest/max(subject.size)
    dims=tuple(max(1,round(n*factor)) for n in subject.size)
    scaled,restored=_resize_subject(subject,dims)
    if scaled.getchannel("A").getbbox()!=(0,0,*dims):
        raise ValueError("缩放后无法保留主体外沿，请提高规格")
    out=Image.new("RGBA",(size,size))
    offset=tuple((size-n)//2 for n in dims)
    out.paste(scaled,offset)
    stream=io.BytesIO()
    out.save(stream,format="PNG")
    return stream.getvalue(),dict(放大=factor>1,占比=percent,偏移=offset,原始主体=subject.size,尺寸=dims,微透明边缘像素=restored)


def render_plan(rows, options, batch):
    sizes=options.get("sizes",[512])
    if not isinstance(sizes,list) or not sizes or len(sizes)>3 or len(set(sizes))!=len(sizes):
        raise ValueError("请选择输出规格")
    by_kind=options.get("categories",True)
    named=options.get("named",True)
    overrides=options.get("overrides",{})
    if type(by_kind)!=bool or type(named)!=bool or not isinstance(overrides,dict):
        raise ValueError("无效的文件夹选项")
    names=set()
    ids=set()
    for i,r in enumerate(rows,1):
        rid=proofdata.record_id(r)
        tag=digest([batch,rid])[:20]
        if tag in ids:
            raise ValueError("重复的匿名标识")
        ids.add(tag)
        name=filename(r.get("名称")) if named else f"{i:04d}"
        if named and delivery.PLACEHOLDER.match(name):
            raise ValueError("先核实名称或切换为序号")
        folder=filename(r.get("类别") or "未分类")+"/" if by_kind else ""
        if not dataset.is_icon_name(r.get("图标")):
            raise ValueError(f"第 {i} 项缺少成品")
        source=(dataset.DATA/r["图标"]).read_bytes()
        for size in sizes:
            data,stats=render(source,size,overrides.get(rid,options.get("percent",86)))
            path=f"icons/{folder}{size}/{name}.png"
            if path.casefold() in names or len(path.encode("utf-16-le"))>360:
                raise ValueError("输出路径重复或太长，请使用序号或缩短名称")
            names.add(path.casefold())
            yield data,dict(项目=tag,文件=path,规格=size,sha256=hashlib.sha256(data).hexdigest(),**stats)


def export(rows,options,batch,dest):
    dest=Path(dest)/("多规格_"+uuid4().hex[:12]+".zip")
    manifest=[]
    with dataset.atomic_path(dest) as tmp:
        with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
            for data,entry in render_plan(rows,options,batch):
                z.writestr(entry["文件"],data)
                manifest.append(entry)
            if not manifest:
                raise ValueError("没有选中图片")
            z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() or len(z.namelist())!=1+len(manifest):
                raise ValueError("交付校验失败")
            for r in manifest:
                if hashlib.sha256(z.read(r["文件"])).hexdigest()!=r["sha256"]:
                    raise ValueError("交付图片校验失败")
    return dest,manifest
