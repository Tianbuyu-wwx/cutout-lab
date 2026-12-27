// All geometry and selection remain local. Only confirmed crops go to the loopback service.
(()=>{
  'use strict';
  const G=GridGeometry,dialog=$('tilesDialog'),picker=$('tilesFile'),view=$('tilesView');
  const stage=$('tilesStage'),zoom=$('tilesZoom'),list=$('tilesList'),status=$('tilesStatus');
  const coords=['tilesX0','tilesY0','tilesX1','tilesY1'].map($);
  const rows=$('tilesRows'),cols=$('tilesCols');
  let bitmap=null,owner=0,anchors=[],active=0,drag=null,plan=null,items=[],prior=-1,sending=false;
  const busy=()=>timer||launching||loadingInputs;
  const notice=(message,warn=false)=>{status.textContent=message;status.classList.toggle('problem',warn);};
  const defaults='只保存勾选的格图。按独立素材处理，原截图请自行保留。';
  const selected=()=>items.filter(x=>x.button.getAttribute('aria-pressed')==='true');

  function mark(){
    const count=selected().length;
    $('tilesInfo').textContent=bitmap?bitmap.width+' × '+bitmap.height+'　·　'+(plan?'已选 '+count+' / '+items.length:'框选原图'):'';
    $('tilesAdd').disabled=!plan||!count||sending||!!drag;
    $('tilesAdd').textContent=count?'加入待处理（'+count+'）':'加入待处理';
    $('tilesNone').disabled=!count;
    $('tilesClose').disabled=sending;
    $('tilesEditor').disabled=!bitmap||!!drag;
    $('tilesEditor').hidden=!!plan;
    $('tilesReview').hidden=!plan;
    $('tilesReview').inert=sending;
    view.style.cursor=plan?'pointer':'crosshair';
    $('tilesGuide').textContent=plan?'点原图或右侧小图选格，绿色底纹表示已选。':
      (active?'右下格 · 从格子一角拖至对角':'左上格 · 从格子一角拖至对角');
  }
  function paint(){
    if(!bitmap||!dialog.open)return;
    const w=bitmap.width,h=bitmap.height,ratio=Math.min(stage.clientWidth/w,stage.clientHeight/h);
    if(!ratio)return;
    view.style.width=Math.max(1,Math.floor(w*ratio))+'px';
    view.style.height=Math.max(1,Math.floor(h*ratio))+'px';
    const density=Math.min(2,window.devicePixelRatio||1);
    view.width=Math.round(parseInt(view.style.width)*density);
    view.height=Math.round(parseInt(view.style.height)*density);
    const ctx=view.getContext('2d');
    ctx.drawImage(bitmap,0,0,view.width,view.height);
    const outline=(x,y,dx,dy,hot)=>{
      const box=[x*view.width/w,y*view.height/h,dx*view.width/w,dy*view.height/h];
      ctx.strokeStyle='#062e38';ctx.lineWidth=(hot?4:2.4)*density;ctx.strokeRect(...box);
      ctx.strokeStyle=hot?'#6fffe3':'#fff';ctx.lineWidth=(hot?2.5:1)*density;ctx.strokeRect(...box);
      if(hot){ctx.fillStyle='rgba(0,192,155,.25)';ctx.fillRect(...box);}
    };
    if(plan){
      for(const item of items)outline(...item.box,item.button.getAttribute('aria-pressed')==='true');
    }else{
      for(let i=0;i<2;i++){
        const r=drag&&active===i?G.rect(drag.start,drag.point):anchors[i];
        if(r&&r.every(Number.isInteger))outline(r[0],r[1],r[2]-r[0],r[3]-r[1],active===i);
      }
    }
  }
  new ResizeObserver(paint).observe(stage);
  function focusBox(i){
    active=i;
    $('tilesFirst').setAttribute('aria-pressed',String(!i));
    $('tilesLast').setAttribute('aria-pressed',String(!!i));
    coords.forEach((input,j)=>{
      input.value=Number.isFinite(anchors[i]?.[j])?anchors[i][j]:'';
      if(bitmap)input.max=j%2?bitmap.height:bitmap.width;
    });
    mark();paint();
  }
  function edit(reset=false){
    for(const x of items)x.canvas.width=x.canvas.height=0;
    items=[];prior=-1;plan=null;list.replaceChildren();drag=null;
    if(reset)anchors=[null,null];
    focusBox(0);notice(defaults);
  }
  function preview(){
    if(!bitmap||drag||plan)return;
    const config={first:anchors[0],last:anchors[1],width:bitmap.width,height:bitmap.height,
      rows:rows.valueAsNumber,cols:cols.valueAsNumber};
    try{
      const boxes=G.boxes(config);
      for(const [i,box] of boxes.entries()){
        const [x,y,w,h]=box,canvas=document.createElement('canvas');
        canvas.width=w;canvas.height=h;
        const ctx=canvas.getContext('2d',{willReadFrequently:true});
        ctx.drawImage(bitmap,x,y,w,h,0,0,w,h);
        const pixels=ctx.getImageData(0,0,w,h).data;
        const data=new Uint32Array(pixels.buffer);
        const blank=data.every(k=>k===data[0]);
        const button=document.createElement('button'),label=document.createElement('span');
        button.type='button';button.className='tilesItem';button.disabled=blank;
        const address=(Math.floor(i/config.cols)+1)+' 行 '+(i%config.cols+1)+' 列';
        label.textContent=blank?'空白':(Math.floor(i/config.cols)+1)+' · '+(i%config.cols+1);
        button.setAttribute('aria-label',address+(blank?' 空白':''));
        button.title=address+' · '+w+' × '+h+' · 左上点 '+x+', '+y;
        button.setAttribute('aria-pressed','false');
        button.append(canvas,label);
        const toggle=e=>{
          if(sending)return;
          const start=e.shiftKey&&prior>=0?prior:i;
          const value=String(button.getAttribute('aria-pressed')!=='true');
          for(let k=Math.min(start,i);k<=Math.max(start,i);k++){
            const entry=items[k].button;
            if(!entry.disabled)entry.setAttribute('aria-pressed',value);
          }
          prior=i;mark();paint();
        };
        button.onclick=toggle;
        items.push({i,box,canvas,button,toggle});list.append(button);
      }
      config.token=Array.from(crypto.getRandomValues(new Uint8Array(16)),
        n=>n.toString(16).padStart(2,'0')).join('');
      plan=config;
      $('tilesSummary').textContent='共 '+items.length+' 格 · '+boxes[0][2]+' × '+boxes[0][3];
      mark();paint();list.scrollTop=0;
      notice(items.every(x=>x.button.disabled)?'未找到可选内容，请调整网格。':defaults);
    }catch(e){edit();notice(e.message,true);}
  }
  function pointer(e){
    const p=G.point(e.clientX,e.clientY,view.getBoundingClientRect(),bitmap.width,bitmap.height);
    $('tilesPointer').textContent='X '+p.x+'　Y '+p.y;
    if($('tilesZoomOn').checked&&stage.clientWidth>320&&stage.clientHeight>160){
      const right=e.clientX<stage.getBoundingClientRect().left+stage.clientWidth/2;
      zoom.style.right=right?'8px':'auto';zoom.style.left=right?'auto':'8px';
      const ctx=zoom.getContext('2d');
      ctx.imageSmoothingEnabled=false;
      ctx.fillStyle='#19232a';ctx.fillRect(0,0,148,148);
      ctx.drawImage(bitmap,p.x-18.5,p.y-18.5,37,37,0,0,148,148);
      for(const [color,r] of [['#092c34',3],['#ffda65',1]]){
        ctx.fillStyle=color;ctx.fillRect(74-r/2,0,r,148);ctx.fillRect(0,74-r/2,148,r);
      }
      zoom.hidden=false;
    }
    return p;
  }
  view.onclick=e=>{
    if(!plan||sending||!bitmap)return;
    zoom.hidden=true;
    const bounds=view.getBoundingClientRect();
    const p={x:Math.floor((e.clientX-bounds.left)*bitmap.width/bounds.width),
             y:Math.floor((e.clientY-bounds.top)*bitmap.height/bounds.height)};
    const item=items.find(({box:[x,y,w,h]})=>p.x>=x&&p.x<x+w&&p.y>=y&&p.y<y+h);
    if(!item||item.button.disabled)return;
    item.toggle(e);
    item.button.scrollIntoView({block:'nearest'});
  };
  view.onpointerdown=e=>{
    if(!bitmap||drag||sending||plan||e.button!==0||!e.isPrimary)return;
    e.preventDefault();view.setPointerCapture(e.pointerId);
    const p=pointer(e);
    drag={start:p,point:p,id:e.pointerId};mark();
  };
  view.onpointermove=e=>{
    if(!bitmap||sending||!e.isPrimary)return;
    const p=pointer(e);
    if(drag&&e.pointerId===drag.id){drag.point=p;paint();}
  };
  view.onpointerleave=()=>{if(!drag)zoom.hidden=true;};
  view.onlostpointercapture=()=>{if(drag){drag=null;zoom.hidden=true;mark();paint();}};
  view.onpointerup=e=>{
    if(!drag||e.pointerId!==drag.id)return;
    const r=G.rect(drag.start,pointer(e));
    drag=null;zoom.hidden=true;
    if(r[2]-r[0]<20||r[3]-r[1]<20){
      mark();paint();notice('格子过小，至少框出 20 × 20 像素。',true);return;
    }
    anchors[active]=r;
    focusBox(!active&&!anchors[1]?1:active);
    notice(anchors.every(Boolean)?'确认行列数与边界，再点「预览切图」。':'请继续框选右下方的最后一个完整格。');
  };
  coords.forEach(input=>input.oninput=()=>{anchors[active]=coords.map(el=>el.valueAsNumber);notice(defaults);paint();});
  rows.oninput=cols.oninput=()=>notice(defaults);
  $('tilesFirst').onclick=()=>focusBox(0);
  $('tilesLast').onclick=()=>focusBox(1);
  $('tilesReset').onclick=()=>edit(true);
  $('tilesEdit').onclick=()=>edit();
  $('tilesPreview').onclick=preview;
  $('tilesNone').onclick=()=>{
    for(const item of items)item.button.setAttribute('aria-pressed','false');
    prior=-1;mark();paint();
  };
  function clear(){
    owner++;drag=null;zoom.hidden=true;
    bitmap?.close();bitmap=null;
    view.width=view.height=0;zoom.width=148;
    picker.value='';$('tilesPointer').textContent='仅在本机读取';
    edit(true);
  }
  $('tilesAdd').onclick=async()=>{
    if(!plan||!selected().length||sending||busy())return;
    const picks=selected();
    sending=true;mark();
    try{
      const form=new FormData(),digests=[];
      let bytes=0;
      for(const [n,item] of picks.entries()){
        notice('正在核对所选格图 '+(n+1)+' / '+picks.length);
        const blob=await new Promise(resolve=>item.canvas.toBlob(resolve,'image/png'));
        if(!blob||!window.crypto?.subtle)throw Error('无法核验格图，请在本机窗口重试。');
        bytes+=blob.size;
        if(bytes>63*1024*1024)throw Error('图片合计超过 63 MiB，请减少选择。');
        const digest=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
        digests.push(Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join(''));
        form.append('tiles',blob,'tile.png');
      }
      form.append('grid',JSON.stringify({...plan,selected:picks.map(x=>x.i),digests}));
      const result=await updateInputs('/api/grid/import',{method:'POST',body:form});
      if(result?.added!==picks.length){
        notice('导入未确认，请关闭窗口核对队列和提示后再试。',true);
        return;
      }
      dialog.close();
    }catch(e){notice(e.message,true);}
    finally{sending=false;mark();}
  };
  $('tilesClose').onclick=()=>{if(!sending)dialog.close();};
  dialog.oncancel=e=>{if(sending)e.preventDefault();};
  dialog.onclose=clear;
  $('tilesOpen').onclick=()=>{if(!busy()&&!dialog.open)picker.click();};
  picker.onchange=async()=>{
    const file=picker.files[0];
    if(!file||dialog.open||busy()){picker.value='';return;}
    clear();const session=owner;
    rows.value=4;cols.value=6;
    dialog.showModal();notice('正在读取截图…');
    try{
      if(file.size>32*1024*1024)throw Error('请选择不超过 32 MiB 的截图。');
      const bytes=new Uint8Array(await file.slice(0,12).arrayBuffer());
      const magic=String.fromCharCode(...bytes);
      if(!(magic.startsWith('\x89PNG\r\n\x1a\n')||magic.startsWith('\xff\xd8\xff')||
          magic.startsWith('BM')||(magic.startsWith('RIFF')&&magic.endsWith('WEBP'))))
        throw Error('请选择 PNG、JPG、WebP 或 BMP 截图。');
      const image=await createImageBitmap(file);
      if(session!==owner||!dialog.open){image.close();return;}
      if(Math.max(image.width,image.height)>8192||image.width*image.height>24000000||
         Math.min(image.width,image.height)<40){
        image.close();throw Error('截图单边需 40 至 8192 像素，总计不超过 2400 万像素。');
      }
      bitmap=image;edit(true);
    }catch(e){
      if(session===owner)notice(e.name==='Error'?e.message:'无法读取截图，请检查文件内容。',true);
    }
  };
})();
