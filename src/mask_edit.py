"""Non-destructive local edits in exported pixel space. Never rescale outside the selection."""
import cv2
import numpy as np
from PIL import Image


def box_of(values, size):
    if (not isinstance(values, (tuple, list)) or len(values)!=4
            or not all(type(n) is int for n in values)
            or not (0<=values[0]<values[2]<=size[0] and 0<=values[1]<values[3]<=size[1])):
        raise ValueError("选区超出画布")
    return tuple(values)


def geometry(meta, source_size, size):
    if meta.get("edit_canvas") or not meta.get("geometry"):
        raise ValueError("缺少可对齐的原图坐标，请先用模型重做")
    a,b,c,d = box_of(meta.get("crop_box"),source_size)
    l,t,r,bottom = box_of(meta["geometry"].get("trim"),(c-a,d-b))
    placed = box_of(meta["geometry"].get("placed"),size)
    return (a+l,b+t,a+r,b+bottom),placed


def project(im, meta, size):
    """Place raw RGB or a new source-coordinate mask on the existing output canvas."""
    trim,(l,t,r,b)=geometry(meta,im.size,size)
    result=Image.new(im.mode,size)
    result.paste(im.crop(trim).resize((r-l,b-t), Image.Resampling.BILINEAR),(l,t))
    return result


def to_source(point, meta, source_size, size):
    (x,y,u,v),(l,t,r,b)=geometry(meta,source_size,size)
    a,c=point
    if not (l<=a<r and t<=c<b):
        return None
    return x+(a-l+.5)*(u-x)/(r-l)-.5,y+(c-t+.5)*(v-y)/(b-t)-.5


def risks(icon):
    a=np.array(icon.convert("RGBA"))[:,:,3]
    n,labels,stats,_=cv2.connectedComponentsWithStats((a>127).astype("uint8"))
    if n<2:
        return []
    main=1+np.argmax(stats[1:,4])
    out=[]
    for i in np.argsort(-stats[1:,4])[:20]+1:
        x,y,w,h,area=map(int,stats[i])
        if area<4:
            continue
        if i!=main:
            out.append(dict(why="独立小块",box=[x,y,x+w,y+h]))
        if x==0 or y==0 or x+w==icon.width or y+h==icon.height:
            for side,indices in enumerate((labels[:,0],labels[0,:],labels[:,-1],labels[-1,:])):
                pts=np.flatnonzero(indices==i)
                if not len(pts):
                    continue
                l,r=int(pts.min()),int(pts.max()+1)
                k=min(10,icon.width,icon.height)
                box=([0,l,k,r],[l,0,r,k],[icon.width-k,l,icon.width,r],[l,icon.height-k,r,icon.height])[side]
                out.append(dict(why="触及画布",box=box))
    return out


def _brush(stroke,size):
    radius=stroke.get("radius")
    pts=stroke.get("path")
    if type(radius) is not int or not 1<=radius<=150 or not isinstance(pts,list) or not 1<=len(pts)<=4096:
        raise ValueError("笔迹或半径无效")
    if not all(isinstance(p,list) and len(p)==2 and all(type(k) is int and 0<=k<n for k,n in zip(p,size)) for p in pts):
        raise ValueError("笔迹超出画布")
    xy=np.array(pts,np.int32)
    l,t=np.maximum(xy.min(axis=0)-radius-2,0)
    r,b=np.minimum(xy.max(axis=0)+radius+3,size)
    line=np.ones((b-t,r-l),np.uint8)
    xy-=np.array([l,t],np.int32)
    line[xy[0,1],xy[0,0]]=0
    cv2.polylines(line,[xy],False,0,1)
    dist=cv2.distanceTransform(line,cv2.DIST_L2,5)
    hardness=stroke.get("hardness",80)
    if type(hardness) is not int or not 0<=hardness<=100:
        raise ValueError("硬度无效")
    weight=np.clip((radius+.5-dist)/max(1,radius*(1-hardness/100)),0,1)
    return (slice(t,b),slice(l,r)),weight


def render(icon, strokes, *, source=None, candidate=None, footprint=None):
    if not isinstance(strokes,list) or len(strokes)>100 or max(icon.size)>2048:
        raise ValueError("最多处理 100 笔，画布上限 2048 像素")
    rgba=np.array(icon.convert("RGBA"))
    prev=rgba[:,:,3].copy()
    for stroke in strokes:
        if not isinstance(stroke,dict):
            raise ValueError("笔迹无效")
        mode=stroke.get("mode")
        strength=stroke.get("strength",100)
        if type(strength) is not int or not 1<=strength<=100:
            raise ValueError("强度无效")
        if mode=="replace":
            if candidate is None or candidate.size!=icon.size:
                raise ValueError("请重新取得同一来源的候选蒙版")
            l,t,r,b=box_of(stroke.get("box"),icon.size)
            area=slice(t,b),slice(l,r)
            yy,xx=np.ogrid[0:b-t,0:r-l]
            edge=np.minimum(np.minimum(xx,r-l-1-xx),np.minimum(yy,b-t-1-yy))
            weight=np.minimum(1,(edge+1)/min(5,max(1,min(b-t,r-l)//3)))
            goal=np.asarray(candidate.convert("L"))[area]
        else:
            area,weight=_brush(stroke,icon.size)
            if mode=="color":
                from matting import defringe
                if source is None:
                    raise ValueError("当前没有可对齐的原图")
                a=rgba[:,:,3]
                band=(cv2.dilate((a>8).astype(np.uint8),np.ones((7,7),np.uint8))>0)&(a==0)
                l,t,r,b=box_of(footprint,icon.size)
                band[:t]=band[b:]=False
                band[:,:l]=band[:,r:]=False
                bg=np.asarray(source)[area][band[area]]
                if len(bg)>=12 and np.std(bg,axis=0).max()<14:
                    corrected=defringe(rgba[:,:,:3],a.astype(np.float32)/255,background=np.median(bg,axis=0))
                    base=rgba[:,:,:3][area]
                    diff=corrected[area].astype(np.float32)-base
                    base[:]=np.rint(base+diff*weight[:,:,None]*(strength/100)).clip(0,255).astype(np.uint8)
                continue
            if mode=="soften":
                goal=cv2.GaussianBlur(rgba[:,:,3],(5,5),1.1)[area]
            elif mode in ("add","erase"):
                goal=255 if mode=="add" else 0
            else:
                raise ValueError("未知笔刷")
        alpha=rgba[:,:,3][area]
        value=np.rint(alpha+(np.float32(goal)-alpha)*weight*(strength/100)).clip(0,255).astype("uint8")
        reveal=(prev[area]==0)&(value>0)
        if reveal.any():
            if source is None or source.size!=icon.size or not footprint:
                if mode=="add":
                    raise ValueError("原图不可用，不能在空白处恢复颜色")
                value[reveal]=0
            else:
                x,y,u,v=box_of(footprint,icon.size)
                yy,xx=np.ogrid[area[0],area[1]]
                outside=(xx<x)|(xx>=u)|(yy<y)|(yy>=v)
                value[reveal&outside]=0
                rgb=rgba[:,:,:3][area]
                rgb[reveal&~outside]=np.asarray(source)[area][reveal&~outside,:3]
        alpha[:]=value
    if not rgba[:,:,3].any():
        raise ValueError("主体已被全部擦除，请撤销最后一笔")
    return Image.fromarray(rgba)
