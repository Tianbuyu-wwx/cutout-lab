'use strict';
// Source coordinates stay in the reference frame. A different aspect ratio
// needs an explicit matching landmark before it can produce a crop.
const RecipeGeometry=(()=>{
  function project(layout,size,anchor=null){
    const [w,h]=layout.size,[W,H]=size;
    if(!anchor&&Math.abs(W*h/(w*H)-1)>.01)throw Error('比例不同，请在当前图片点选同一锚点或单独重画。');
    const k=Math.min(W/w,H/h),sx=anchor?k:W/w,sy=anchor?k:H/h;
    const [ax,ay]=layout.anchor;
    const [dx,dy]=anchor?[anchor[0]-ax*k,anchor[1]-ay*k]:[0,0];
    const convert=(x,i)=>Math.round(i%2?x*sy+dy:x*sx+dx);
    const regions={};
    for(const [key,box] of Object.entries(layout.regions)){
      const [l,t,r,b]=box.map(convert);
      if(l<0||t<0||r>W||b>H||Math.min(r-l,b-t)<(key==='icon'?20:8)||
         Math.max(r-l,b-t)>(key==='icon'?2048:4096)||(r-l)*(b-t)>4194304)
        throw Error('选区太小、太大或超出画面，请核对锚点或重画。');
      regions[key]=[l,t,r,b];
    }
    return {regions,anchor:layout.anchor.map(convert),size:size.slice()};
  }
  return {project};
})();
if(typeof module==='object'&&module.exports)module.exports=RecipeGeometry;
if(typeof document!=='undefined')(()=>{
  const definitions=[
    ['recording','整理录屏','选帧、检查遮挡并分批加入'],
    ['new','新增物品','框主体和文字，检查后加入'],
    ['version','更新版本','选项目后打开版本对照'],
    ['images','批量图标','按同一选区准备多张主体'],
    ['library','扩充素材','导入样图并核对身份'],
    ['gaps','补齐缺项','选项目后查看图鉴完整度']
  ];
  const dlg=document.createElement('dialog');
  dlg.id='recipeDialog';dlg.setAttribute('aria-label','本机工作流');
  dlg.innerHTML=`<header><b>本机工作流</b><span>仅当前游戏</span><button id="recipeClose">关闭</button></header>
    <div class="recipeMain">
      <section id="recipePresets"></section>
      <section id="recipePersonal"><b>常用</b><div id="recipeSaved"></div></section>
      <details id="recipeEdit">
        <summary>新建或调整</summary>
        <div class="recipeLine">
          <input id="recipeName" placeholder="工作流名称" aria-label="工作流名称" maxlength="40">
          <select id="recipeKind" aria-label="用途"></select>
          <select id="recipeModel" aria-label="工作流模型"></select>
          <select id="recipeSize" aria-label="工作流尺寸"></select>
        </div>
        <section id="recipeEditor">
          <div class="recipeLine"><button id="recipeChoose">选择截图</button>
          <input hidden type="file" id="recipePhotos" multiple accept=".jpg,.jpeg,.png,.bmp,.webp">
          <select id="recipeSwitch" aria-label="换图核对"></select>
          <select id="recipeField" aria-label="框选字段">
          <option value="icon">主体</option><option value="title">名称</option>
          <option value="description">描述</option><option value="anchor">锚点</option><option value="origin">重设模板锚点</option>
          </select><button id="recipeRemove">清除该框</button>
          <button id="recipeReset">在当前图重画</button><button id="recipeBack">撤销框选</button></div>
          <p>拖框标记主体，可选名称和描述。选锚点后点击固定标记，换图后点击同一处可校正偏移。裁图将作为独立素材，请自行保留原图。</p>
          <div class="recipeFrame">
            <canvas id="recipeCanvas" aria-label="拖框标记区域" hidden></canvas>
            <div id="recipeSample"></div>
          </div>
          <div class="recipeLine"><button id="recipePreview">逐张预览</button>
          <button id="recipeRead">从选区读字</button><span id="recipeInfo"></span></div>
          <section id="recipeReview"></section>
          <button id="recipeAdd" class="primary" hidden>加入已核对的主体</button>
        </section>
        <div class="recipeLine"><button id="recipeSave">保存工作流</button>
        <button id="recipeApply">使用这组设置</button><button id="recipeExport">导出设置</button></div>
      </details>
      <div class="recipeLine"><button id="recipeImport">预览导入设置</button>
        <input type="file" hidden accept=".json" id="recipeFile">
        <button id="recipeUndo">撤销上次保存或移除</button></div>
    </div>
    <footer id="recipeStatus" role="status"></footer>`;
  document.body.append(dlg);
  const node=id=>dlg.querySelector('#recipe'+id),name=node('Name'),kind=node('Kind'),model=node('Model'),
    size=node('Size'),edit=node('Edit'),field=node('Field'),choice=node('Switch'),canvas=node('Canvas'),
    review=node('Review'),status=node('Status'),ctx=canvas.getContext('2d');
  const label={icon:'主体',title:'名称',description:'描述'};
  let lastKind='new';
  let state,images=[],template=null,index=0,history=[],pending=[],drag=null,token='',busy=false,dirty=false;
  function el(tag,text,cls=''){
    const x=document.createElement(tag);x.textContent=text;x.className=cls;return x;
  }
  function say(t){status.textContent=t}
  function available(){return !timer&&!launching&&!loadingInputs}
  function clearSamples(){
    for(const item of images)item.bitmap.close();
    images=[];index=0;history=[];choice.replaceChildren();dropPreview();
    canvas.width=canvas.height=1;canvas.hidden=true;node('Sample').replaceChildren();
  }
  function dropPreview(){
    pending=[];review.replaceChildren();node('Add').hidden=true;
    node('Read').disabled=true;node('Info').textContent='';token='';
  }
  function reset(){clearSamples();template=null;dirty=false;drag=null}
  function accept(){return !(dirty||pending.length)||confirm('放弃未保存的框选、预览或文字？')}
  async function guard(fn){
    if(busy)return;
    busy=true;dlg.querySelector('.recipeMain').inert=true;node('Close').disabled=true;
    try{await fn()}catch(e){say(e.message||'操作未完成，请重试。')}
    finally{busy=false;dlg.querySelector('.recipeMain').inert=false;node('Close').disabled=false}
  }
  async function api(path,body){
    const form=body instanceof FormData;
    const r=await fetch('/api/studio/'+path,{method:'POST',headers:form?{}:{'Content-Type':'application/json'},
      body:form?body:JSON.stringify(body)});
    const data=await r.json();
    if(!r.ok)throw Error(data.error||'读取失败');
    return data;
  }
  const profile=(op,data={})=>api('profile',{op,revision:state?.revision,...data});
  function button(host,title,fn){
    const b=el('button',title);host.append(b);b.onclick=()=>guard(fn);return b;
  }
  function refreshKind(){
    lastKind=kind.value;
    const custom=['new','images'].includes(kind.value);
    node('Editor').hidden=!custom;model.hidden=size.hidden=!custom;
    if(!custom){clearSamples();template=null}
    node('Apply').textContent=custom?'应用模型和尺寸':'打开此工具';
  }
  function options(){
    return {name:name.value.trim(),preset:kind.value,settings:{model:model.value,size:Number(size.value)},
      layout:template&&template.regions.icon?structuredClone(template):null};
  }
  function configure(item){
    reset();name.value=item.name;kind.value=item.preset;model.value=item.settings.model;size.value=String(item.settings.size);
    template=structuredClone(item.layout);refreshKind();edit.open=true;
    say(template?'选一组截图核对位置。预览中的名称和描述仅供校对。':'调整后可保存为常用工作流。');
    edit.scrollIntoView({block:'start'});
  }
  function drawList(){
    const host=node('Saved');host.replaceChildren();
    if(!state.items.length)host.append(el('p','保存后可从这里直接打开。'));
    for(const item of state.items){
      const row=el('div','','recipeLine');host.append(row);
      button(row,item.name,()=>{if(accept())return launch(item)});
      row.append(el('span',definitions.find(q=>q[0]===item.preset)[1]+(item.layout?' · 含模板':'')));
      button(row,'调整',()=>{if(accept())configure(item)});
      button(row,'移除',async()=>{
        if(!confirm('移除「'+item.name+'」？'))return;
        state=await profile('remove',{name:item.name});drawList();say('已移除，可撤销。');
      });
    }
    node('Undo').disabled=!state.undo;
  }
  function setOptions(item){
    if(!available())throw Error('请等当前任务结束。');
    for(const [id,value]of [['runMode','auto'],['mode',item.settings.model],['size',item.settings.size]]){
      $(id).value=String(value);$(id).dispatchEvent(new Event('change',{bubbles:true}));
    }
  }
  async function launch(item){
    if(!available())throw Error('请等当前任务结束。');
    if(['new','images'].includes(item.preset)){
      configure(item);node('Photos').click();return;
    }
    dlg.close();
    if(item.preset==='recording')$('recordingOpen').click();
    else if(item.preset==='library')await window.cutoutLibrary.open('import');
    else window.openProjectArchive(item.preset);
  }
  for(const [id,title,desc] of definitions){
    kind.add(new Option(title,id));
    const b=button(node('Presets'),title,()=>{
      if(accept())return launch({name:title,preset:id,settings:batchSettings(),layout:null});
    });
    b.append(el('small',desc));b.dataset.preset=id;
  }
  for(const [control,id]of [[model,'mode'],[size,'size']])
    for(const opt of $(id).options)control.add(new Option(opt.text,opt.value));
  kind.onchange=()=>{
    if(!['new','images'].includes(kind.value)&&template&&!accept()){kind.value=lastKind;return}
    refreshKind();dirty=true;
  };
  for(const n of [name,model,size])n.onchange=()=>{dirty=true};
  function draw(){
    const item=images[index];canvas.hidden=!item;node('Sample').replaceChildren();
    node('Back').disabled=!history.length;
    if(!item)return;
    const [W,H]=item.size,k=Math.min(1,1500/Math.max(W,H));
    canvas.width=Math.round(W*k);canvas.height=Math.round(H*k);
    ctx.drawImage(item.bitmap,0,0,canvas.width,canvas.height);
    if(!template)return;
    let projection;
    try{projection=RecipeGeometry.project(template,item.size,item.anchor)}
    catch(e){say(e.message);return}
    const [x,y]=projection.anchor;
    ctx.strokeStyle='#ffcc55';ctx.lineWidth=2;
    ctx.beginPath();ctx.moveTo(x*k-10,y*k);ctx.lineTo(x*k+10,y*k);ctx.moveTo(x*k,y*k-10);ctx.lineTo(x*k,y*k+10);ctx.stroke();
    for(const [key,box]of Object.entries(projection.regions)){
      const [l,t,r,b]=box;
      ctx.strokeStyle=({icon:'#13acfb',title:'#fa9737',description:'#32cc9c'})[key];
      ctx.strokeRect(l*k,t*k,(r-l)*k,(b-t)*k);
      const preview=crop(item,box);node('Sample').append(el('small',label[key]),preview);
    }
  }
  function crop(item,[l,t,r,b]){
    const c=el('canvas','');c.width=r-l;c.height=b-t;
    c.getContext('2d').drawImage(item.bitmap,l,t,c.width,c.height,0,0,c.width,c.height);return c;
  }
  function mark(){history.push(structuredClone([template,images.map(i=>i.anchor),index]));if(history.length>24)history.shift();dirty=true;dropPreview()}
  function point(e){
    const rect=canvas.getBoundingClientRect(),[w,h]=images[index].size;
    return [Math.min(w,Math.max(0,Math.round((e.clientX-rect.left)*w/rect.width))),
      Math.min(h,Math.max(0,Math.round((e.clientY-rect.top)*h/rect.height)))];
  }
  function fresh(item){return {size:item.size.slice(),anchor:item.size.map(n=>Math.floor(n/2)),regions:{}}}
  canvas.onpointerdown=e=>{
    if(busy||!images.length||drag||e.button!==0||!e.isPrimary)return;
    if(pending.length&&!confirm('重新框选会清空本次预览和修改，继续吗？'))return;
    canvas.setPointerCapture(e.pointerId);drag=[e.pointerId,...point(e)];
  };
  canvas.onpointermove=e=>{
    if(drag?.[0]!==e.pointerId||['anchor','origin'].includes(field.value))return;
    const [x,y]=point(e),[w,h]=images[index].size;
    ctx.drawImage(images[index].bitmap,0,0,canvas.width,canvas.height);
    ctx.strokeStyle='#ffb821';ctx.lineWidth=3;
    ctx.strokeRect(drag[1]*canvas.width/w,drag[2]*canvas.height/h,(x-drag[1])*canvas.width/w,(y-drag[2])*canvas.height/h);
  };
  canvas.onpointerup=e=>{
    if(drag?.[0]!==e.pointerId)return;
    const [x,y]=point(e),[,a,b]=drag;drag=null;
    const item=images[index];
    try{
      if(field.value==='origin'){
        if(x>=item.size[0]||y>=item.size[1])throw Error('请点选画面内的位置。');
        const current=template?RecipeGeometry.project(template,item.size,item.anchor):fresh(item);
        mark();template=current;template.anchor=[x,y];images.forEach(i=>i.anchor=null);
      }else if(field.value==='anchor'){
        if(x>=item.size[0]||y>=item.size[1])throw Error('请点选画面内的位置。');
        mark();
        if(!template||!template.regions.icon){template=template||fresh(item);template.anchor=[x,y]}
        else item.anchor=[x,y];
      }else{
        const current=template?RecipeGeometry.project(template,item.size,item.anchor):fresh(item);
        current.regions[field.value]=[Math.min(a,x),Math.min(b,y),Math.max(a,x),Math.max(b,y)];
        RecipeGeometry.project(current,item.size);
        mark();template=current;images.forEach(i=>i.anchor=null);
      }
      say('请换图核对位置，确认各选区都没有隐私内容。');
    }catch(e){say(e.message)}
    draw();
  };
  canvas.onlostpointercapture=()=>{if(drag){drag=null;draw()}};
  node('Reset').onclick=()=>{if(!accept()||!images.length)return;mark();template=fresh(images[index]);images.forEach(i=>i.anchor=null);draw()};
  node('Remove').onclick=()=>{
    if(!template||['anchor','origin'].includes(field.value)||pending.length&&!accept())return;
    mark();delete template.regions[field.value];draw();
  };
  node('Back').onclick=()=>{
    if(!history.length||pending.length&&!accept())return;
    const [old,points,i]=history.pop();template=old;images.forEach((img,k)=>img.anchor=points[k]);
    index=i;choice.value=String(i);dropPreview();dirty=true;draw();say('已撤销上一步框选。');
  };
  choice.onchange=()=>{index=Number(choice.value);say('核对当前截图位置。');draw()};
  node('Choose').onclick=()=>node('Photos').click();
  node('Photos').onchange=e=>guard(async()=>{
    const files=Array.from(e.target.files);e.target.value='';
    if(!files.length||pending.length&&!accept())return;
    if(files.length>16)throw Error('一次最多选 16 张截图。');
    const next=[];let pixels=0;
    try{
      for(const f of files){
        if(f.size>32*1024*1024||!/^image\/(jpeg|png|webp|bmp)$/.test(f.type))throw Error('请选择单张不超过 32 MiB 的 PNG、JPEG、WebP 或 BMP。');
        const bitmap=await createImageBitmap(f),size=[bitmap.width,bitmap.height];
        pixels+=size[0]*size[1];next.push({bitmap,size,anchor:null});
        if(Math.min(...size)<32||Math.max(...size)>8192||size[0]*size[1]>24000000||pixels>64000000)
          throw Error('请减少图片或降低分辨率，每批不超过 6400 万像素。');
      }
    }catch(e){next.forEach(x=>x.bitmap.close());throw e}
    clearSamples();images=next;
    for(const [i,item]of images.entries())choice.add(new Option('第 '+(i+1)+' 张 · '+item.size.join(' × '),String(i)));
    if(!template)template=fresh(images[0]);
    say('建议先选锚点，再框主体和可选文字。');draw();
  });
  function sync(){
    const n=pending.filter(p=>p.check.checked).length;
    node('Add').hidden=!pending.length;node('Add').disabled=!n;
    node('Read').disabled=!pending.some(p=>p.crops.title||p.crops.description);
    node('Info').textContent='已核对 '+n+' / '+pending.length+' 张';
  }
  node('Preview').onclick=()=>{
    if(!images.length||!template?.regions.icon){say('请先选截图并拖框标记主体。');return}
    if(pending.length&&!accept())return;
    dropPreview();let skipped=0;
    for(const [i,item] of images.entries()){
      const row=el('div','','recipeRow');review.append(row);
      let projected;
      try{projected=RecipeGeometry.project(template,item.size,item.anchor)}
      catch(e){skipped++;row.textContent='第 '+(i+1)+' 张暂未选入。'+e.message;continue}
      const crops={};
      for(const [key,box]of Object.entries(projected.regions))crops[key]=crop(item,box);
      const check=el('input','');check.type='checkbox';check.onchange=sync;
      const pick=el('label','');pick.append(check,el('b','核对第 '+(i+1)+' 张'),crops.icon);row.append(pick);
      const entry={crops,check};
      for(const [key,tag,length]of [['title','input',80],['description','textarea',2048]]){
        const cell=el('div',''),input=el(tag,'');
        input.placeholder=label[key]+'（可留空）';input.maxLength=length;input.setAttribute('aria-label',label[key]+(i+1));
        input.oninput=()=>{check.checked=false;sync()};
        if(crops[key])cell.append(crops[key]);cell.append(input);row.append(cell);
        entry[key]=input;
      }
      pending.push(entry);
    }
    token=crypto.randomUUID().replaceAll('-','');sync();
    say('逐张检查隐私、裁框和文字，再勾选。'+(skipped?skipped+' 张需要调整锚点或单独框选。':''));
    review.scrollIntoView({block:'nearest'});
  };
  function png(c){return new Promise((ok,bad)=>c.toBlob(b=>b?ok(b):bad(Error('画面编码失败')),'image/png'))}
  node('Read').onclick=()=>guard(async()=>{
    let failures=0;
    for(const [i,p]of pending.entries()){
      const body=new FormData();
      for(const key of ['title','description']){
        if(p.crops[key]&&!p[key].value)body.append(key,await png(p.crops[key]),'part.png');
      }
      if(![...body.keys()].length)continue;
      say('在本机读取文字 '+(i+1)+' / '+pending.length);
      try{
        const out=await api('read',body);
        for(const key of body.keys()){
          if(out[key]&&out[key].length<=p[key].maxLength){p[key].value=out[key];p.check.checked=false}
          else failures++;
        }
      }catch{failures++}
    }
    sync();say('请核对识别结果，已有文字已保留。'+(failures?'部分选区未读出，请手动填写。':''));
  });
  node('Add').onclick=()=>guard(async()=>{
    if(!available())throw Error('请先等待当前处理完成。');
    const picks=pending.filter(p=>p.check.checked),items=[],body=new FormData();
    if(!picks.length)return;
    let bytes=0;
    for(const p of picks){
      const blob=await png(p.crops.icon);bytes+=blob.size;
      if(bytes>63*1024*1024)throw Error('图片过大，请减少勾选。');
      const hash=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
      const digest=Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('');
      items.push({digest,title:p.title.value,description:p.description.value});
      body.append('subjects',blob,'subject.png');
    }
    body.append('selection',JSON.stringify({token,items}));
    const result=await updateInputs('/api/studio/import',{method:'POST',body});
    if(result?.added!==items.length)throw Error('未确认加入结果，请先检查待处理列表。');
    for(const p of picks){
      p.check.checked=false;
      const row=p.check.closest('.recipeRow');row.inert=true;row.append(el('b','已加入'));
    }
    pending=pending.filter(p=>!picks.includes(p));token=crypto.randomUUID().replaceAll('-','');
    sync();say('已加入 '+items.length+' 张。可继续核对其余内容，或应用设置后检查整批列表。');
  });
  node('Save').onclick=()=>guard(async()=>{
    if(!state)throw Error('本机设置不可用，关闭后重试。');
    const item=options();
    if(!item.name)throw Error('请给常用工作流命名。');
    if(template&&!item.layout)throw Error('请框选主体，再保存模板。');
    if(state.items.some(p=>p.name===item.name)&&!confirm('覆盖同名工作流？可撤销这次保存。'))return;
    state=await profile('save',{profile:item});dirty=false;drawList();
    say('已保存到当前游戏。截图和核对文字未写入工作流。');
  });
  node('Undo').onclick=()=>guard(async()=>{
    state=await profile('undo');drawList();say('已切回上一版常用列表。当前预览未变。');
  });
  node('Apply').onclick=()=>guard(async()=>{
    const item=options();
    if(!accept())return;
    if(!['new','images'].includes(item.preset))return launch(item);
    setOptions(item);dlg.close();
    $('stat').textContent='已选择模型和尺寸，请检查待处理列表后启动。';
  });
  node('Export').onclick=()=>guard(async()=>{
    if(template&&!template.regions.icon)throw Error('请先框选主体。');
    const item=(await profile('preview',{profile:options()})).preview;
    const href=URL.createObjectURL(new Blob([JSON.stringify(item,null,2)],{type:'application/json'}));
    const a=el('a','');a.href=href;a.download='CutoutLab-workflow.json';a.click();
    setTimeout(()=>URL.revokeObjectURL(href),30000);
  });
  node('Import').onclick=()=>node('File').click();
  node('File').onchange=e=>guard(async()=>{
    const f=e.target.files[0];e.target.value='';
    if(!f||!accept())return;
    if(f.size>32768)throw Error('请选择小于 32 KiB 的工作流 JSON。');
    let data;try{data=JSON.parse(await f.text())}catch{throw Error('文件格式错误，请检查 JSON。')}
    const result=await profile('preview',{profile:data});
    configure(result.preview);dirty=true;
    say('导入预览，尚未保存或应用。请先核对游戏、用途和截图选区。');
  });
  node('Close').onclick=()=>{if(!busy&&accept())dlg.close()};
  dlg.oncancel=e=>{if(busy||!accept())e.preventDefault()};
  dlg.onclose=reset;
  $('recipeOpen').onclick=()=>{
    if(busy||dlg.open||!available())return;
    reset();edit.open=false;state=null;name.value='';kind.value='new';field.value='icon';model.value=$('mode').value;size.value=$('size').value;
    refreshKind();node('Saved').replaceChildren();node('Undo').disabled=true;dlg.showModal();
    guard(async()=>{
      say('正在读取当前游戏的设置…');
      state=await profile('list');drawList();say('选择要完成的任务，或自定义一个常用工作流。');
    });
  };
})();
