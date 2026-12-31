"""Optional icon repair proposals. Never infer an item identity or write files."""
import cv2
import numpy as np
from PIL import Image


def _rect(mask):
    x,y,w,h=cv2.boundingRect(mask.astype("uint8"))
    return [x,y,x+w,y+h]


def _components(mask):
    return cv2.connectedComponentsWithStats(mask.astype("uint8"),connectivity=8)


def _fringe(rgb,a):
    # Limit colour-only cleanup to the semitransparent boundary adjacent to
    # both clear background and opaque paint. Preserve bright/blue interiors.
    core=a>=240
    rim=(a>=12)&(a<224)&(cv2.dilate((a<=8).astype("uint8"),np.ones((5,5),"uint8"))>0)
    if not rim.any() or not core.any():
        return
    distance,labels=cv2.distanceTransformWithLabels((~core).astype("uint8"),cv2.DIST_L2,5,
                                                    labelType=cv2.DIST_LABEL_PIXEL)
    y,x=np.where(rim&(distance<=3))
    if not len(y):
        return
    table=np.zeros((int(labels.max())+1,3),dtype=np.int16)
    table[labels[core]]=rgb[core]
    here=rgb[y,x].astype(np.int16)
    inside=table[labels[y,x]]
    r,g,b=here.T
    dr,dg,db=(here-inside).T
    white=(here.min(1)>190)&(np.ptp(here,axis=1)<33)&(np.min(here-inside,1)>32)
    blue=(b>172)&(b-r>48)&(g-r>22)&(db-dr>40)&(db>32)&(dg>10)
    # A few contrast spikes or a naturally blue fin should not generate a
    # task. Require a connected run and check for similar opaque paint nearby.
    red,green,blue_channel=rgb.astype(np.int16).transpose(2,0,1)
    pale=(rgb.min(2)>184)&(np.ptp(rgb,axis=2)<48)
    cyan=(blue_channel>160)&(blue_channel-red>30)&(green-red>15)
    for name,condition,paint in [("疑似白边",white,pale),("疑似蓝边",blue,cyan)]:
        if condition.sum()<6:
            continue
        protect=cv2.dilate((core&paint).astype("uint8"),np.ones((11,11),"uint8"))
        condition&=protect[y,x]==0
        if condition.sum()<6:
            continue
        area=np.zeros_like(a,dtype=bool)
        area[y[condition],x[condition]]=True
        count,components=cv2.connectedComponents(cv2.dilate(area.astype("uint8"),np.ones((3,3),"uint8")))
        support=np.bincount(components[area],minlength=count)
        condition&=support[components[y,x]]>=max(6,max(a.shape)//48)
        if not condition.any():
            continue
        area[:]=False
        area[y[condition],x[condition]]=True
        yield name,area,inside[condition]


def inspect(icon,meta=None):
    """Return spatial hints and independent candidate images, never a merged fix."""
    if max(icon.size)>2048:
        raise ValueError("仅支持最长边不超过 2048 的成品")
    pixels=np.asarray(icon.convert("RGBA"))
    alpha=pixels[:,:,3]
    solid=alpha>=128
    visible=alpha>8
    notes=[]
    candidates={}
    def note(why,area,advice,code=None,edit=None):
        row=dict(why=why,box=_rect(area),pixels=int(area.sum()),advice=advice)
        if code and edit is not None:
            candidates[code]=Image.fromarray(edit)
            row["proposal"]=code
        notes.append(row)
    if not solid.any():
        return [dict(why="主体透明度偏低",box=[0,0,*icon.size],pixels=int(visible.sum()),
                     advice="请对照原图，检查透明材质或重新抠图。")],{}
    l,t,r,b=_rect(visible)
    w,h=icon.size
    if min(l,t,w-r,h-b)==0 or any(((meta or {}).get('trace') or {}).get('final_hits') or []):
        note("可能裁断",visible,"对照原图与裁框记录，必要时换帧或扩大裁框重做。")
    if abs((l+r)-w)>.22*w or abs((t+b)-h)>.22*h:
        note("主体偏移",visible,"先检查构图和画面外侧是否带入背景。")
    n,labels,stats,_=_components(visible)
    main=1+np.argmax(stats[1:,4])
    # Only suggest removing tiny detached flecks separated from the main
    # subject. Never erase a component automatically.
    scale=int(stats[main,4])
    small=np.flatnonzero(stats[:,4]<=max(3,min(96,scale//500)))
    small=small[(small!=0)&(small!=main)]
    if len(small):
        away=cv2.dilate((labels==main).astype("uint8"),np.ones((9,9),"uint8"))==0
        nearby=np.unique(labels[~away])
        dust=np.isin(labels,np.setdiff1d(small,nearby))
        if dust.any() and dust.sum()<=max(3,scale//100) and scale>=100:
            changed=pixels.copy()
            changed[:,:,3][dust]=0
            note("零散小块",dust,"核对是否为独立饰物。预览仅改变小块的透明度。","dust",changed)
    for why,area,colors in _fringe(pixels[:,:,:3],alpha):
        corrected=pixels.copy()
        corrected[:,:,:3][area]=np.rint(.65*colors+.35*pixels[:,:,:3][area]).astype("uint8")
        note(why,area,"比较深浅底色。只调整边缘颜色，透明度保持不变。",
             "white" if why=="疑似白边" else "blue",corrected)
    # A transparent island can be a real gap. Never offer blind filling.
    count,holes,boxes,_=_components(~visible)
    internal=[i for i in range(1,count) if 4<=boxes[i,4]<=max(12,scale//100)
              and boxes[i,0]>0 and boxes[i,1]>0 and boxes[i,0]+boxes[i,2]<w and boxes[i,1]+boxes[i,3]<h]
    if internal:
        note("内部透明区",np.isin(holes,internal),"对照原图辨别孔洞或天然间隙。")
    opened=cv2.morphologyEx(solid.astype("uint8"),cv2.MORPH_OPEN,np.ones((3,3),"uint8"))
    thin=solid&(opened==0)
    count,runs,boxes,_=_components(thin)
    narrow=[i for i in range(1,count) if max(boxes[i,2:4])>=max(6,max(icon.size)//40)
            and min(boxes[i,2:4])<=max(3,max(boxes[i,2:4])//4)]
    if narrow:
        note("细长边缘",np.isin(runs,narrow),"对照原图检查须、鳍或细肢是否连续。")
    return notes,candidates


def _translation(source,target,radius):
    # Reject fractional or non-rigid motion. A high score alone cannot
    # establish agreement, so verify both directions and rigid overlap too.
    padded=cv2.copyMakeBorder(target,radius,radius,radius,radius,cv2.BORDER_CONSTANT,value=0)
    score=cv2.matchTemplate(padded,source,cv2.TM_CCORR_NORMED)
    _,peak,_,(x,y)=cv2.minMaxLoc(score)
    return peak,(x-radius,y-radius)


def consensus(icon,others,source,footprint):
    """Experimental 3–5 frame alpha repair. Return None for ambiguous evidence.

    Never borrow colour from another page. Pixels must match two aligned
    masks and the registered original at this location.
    """
    if (not 2<=len(others)<=4 or source is None or source.size!=icon.size or
            max(icon.size)>1024 or any(im.size!=icon.size for im in others)):
        return None
    from mask_edit import box_of
    l,t,r,b=box_of(footprint,icon.size)
    pixels=np.asarray(icon.convert("RGBA"))
    rgb=np.asarray(source.convert("RGB"))
    alpha=pixels[:,:,3]
    primary=(alpha>=200).astype("uint8")
    if primary.sum()<100:
        return None
    # Limit the change to existing contour neighbourhoods, inside the
    # known source footprint. Never synthesise missing source colours.
    eligible=(cv2.dilate(primary,np.ones((7,7),"uint8"))!=0)&(alpha<=32)
    eligible[:t]=eligible[b:]=False
    eligible[:,:l]=eligible[:,r:]=False
    # Focus on complete, enclosed dropouts. An opening to the exterior may
    # be a natural notch, even when a different pose covers the same place.
    count,labels,stats,_=_components(alpha<=32)
    inside=np.zeros(count,bool)
    for i in range(1,count):
        x,y,w,h,n=stats[i]
        if n<=64 and x>0 and y>0 and x+w<icon.width and y+h<icon.height:
            inside[i]=True
    supported=inside[labels]&eligible
    if not supported.any():
        return None
    # Use the lowest observed opacity around the hole and in both
    # registered views. A fixed threshold would leave visible pale dots
    # inside solid shapes. Never promote a translucent rim to solid.
    opacity=cv2.erode(np.where(supported,255,alpha).astype("uint8"),np.ones((9,9),"uint8"))
    votes=np.zeros_like(alpha)
    accepted=0
    radius=min(12,max(3,max(icon.size)//48))
    distinct={pixels.tobytes()}
    for image in others:
        other=np.asarray(image.convert("RGBA"))
        key=other.tobytes()
        if key in distinct:
            continue
        distinct.add(key)
        plane=(other[:,:,3]>=200).astype("uint8")
        if plane.sum()<100:
            continue
        score,(x,y)=_translation(plane,primary,radius)
        reverse,shift=_translation(primary,plane,radius)
        if min(score,reverse)<.98 or shift!=(-x,-y):
            continue
        warped=cv2.warpAffine(other,np.float32([[1,0,x],[0,1,y]]),icon.size,flags=cv2.INTER_NEAREST)
        strong=warped[:,:,3]>=200
        overlap=(primary>0)&strong
        if overlap.sum()<.96*((primary>0)|strong).sum():
            continue
        # Lighting and fins can change outside the gap. Verify a fixed
        # neighbourhood at the repair site against the original RGB instead.
        # All pixels in a hole must be backed by the same two other frames.
        error=np.abs(warped[:,:,:3].astype(np.int16)-rgb)
        local=cv2.blur(error.mean(axis=2,dtype=np.float32),(9,9))
        coverage=cv2.boxFilter(strong.astype("uint8"),-1,(9,9),normalize=False)
        match=supported&strong&(error.max(2)<=18)&(local<=7)&(coverage>=78)
        good=np.bincount(labels[match],minlength=count)
        full=(good==stats[:,4])&inside
        if full.any():
            valid=full[labels]
            votes+=valid
            np.minimum(opacity,warped[:,:,3],out=opacity,where=valid)
            accepted+=1
    agreed=supported&(votes>=max(2,accepted))
    # Weak opacity next to an edge is a reason to leave the entire hole.
    strong_count=np.bincount(labels[agreed&(opacity>=200)],minlength=count)
    allowed=agreed&(strong_count==stats[:,4])[labels]
    if not allowed.any() or allowed.sum()>primary.sum()*.01:
        return None
    result=pixels.copy()
    result[:,:,:3][allowed]=rgb[allowed]
    result[:,:,3][allowed]=opacity[allowed]
    return Image.fromarray(result),accepted,_rect(allowed),int(allowed.sum())
