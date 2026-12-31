'use strict';
async function openMaskEditor(record,call,refresh,message){
  const {id,rev,batch}=record;
  const post=(op,params={})=>call('/api/mask',{id,rev,batch,op,...params});
  const data=await post('open');
  const modal=document.createElement('dialog');
  modal.className='maskEditor';modal.setAttribute('aria-label','蒙版笔');
  modal.innerHTML=`
    <header><strong>蒙版笔</strong><span class="maskName"></span><button id="maskCancel">关闭</button></header>
    <section>
      <div class="maskStage"><img class="repairBefore" hidden alt="返修前"><canvas aria-label="直接修改透明度"></canvas></div>
      <aside>
        <details class="maskRepairs" open>
          <summary>图标检查与返修</summary>
          <div class="repairList"></div>
          <div class="repairZoom" hidden>
            <figure><canvas width="120" height="104"></canvas><figcaption>返修前 · 局部</figcaption></figure>
            <figure><canvas width="120" height="104"></canvas><figcaption>候选 · 局部</figcaption></figure>
          </div>
          <button id="repairPair" hidden>并排对照</button>
        </details>
        <div class="maskBar"><button id="maskUndo">撤销一笔</button><button id="maskRedo">重做</button><button id="maskBase">底色</button></div>
        <button id="maskRevert" hidden>撤销上次蒙版保存</button>
        <div class="maskModes">
          <button data-tool="erase">擦除</button><button data-tool="add">恢复</button>
          <button data-tool="soften">柔化</button><button data-tool="color">去杂色</button>
        </div>
        <button id="brushPreferences">本机偏好 · 底色与笔刷</button>
        <div class="maskOptions">
          <label>半径 <input id="brushRadius" type="range" min="1" max="100" value="12"><output></output></label>
          <label>硬度 <input id="brushHardness" type="range" min="0" max="100" value="80"><output></output></label>
          <label>强度 <input id="brushStrength" type="range" min="1" max="100" value="100"><output></output></label>
        </div>
        <div class="maskBar"><button id="maskShow">原图</button><button id="maskAlpha">透明度</button><button id="maskCompare">修改前</button></div>
        <p class="maskTip"></p>
        <details class="maskCompare"><summary>从其他模型局部替换</summary>
          <p>先生成候选蒙版，再在画布上拖出矩形。只替换框内的透明度，边界逐渐过渡。</p>
          <div class="maskBar"><select aria-label="候选模型"><option value="single_u2">U²-NetP</option><option value="single_ben2">BEN2</option><option value="single_lite">BiRefNet Lite</option></select>
          <button id="maskPredict">生成候选</button><button id="maskReplace" disabled>框选</button></div>
          <img hidden alt="候选蒙版">
        </details>
        <details class="maskTrace"><summary>裁框和边缘记录</summary><p></p></details>
      </aside>
    </section>
    <footer><span id="maskReport" role="status"></span><button id="maskSave" class="primary" disabled>保存为新版本</button></footer>`;
  const get=s=>modal.querySelector(s);
  const image=async encoded=>{
    const im=new Image();im.src='data:image/png;base64,'+encoded;await im.decode();return im;
  };
  get('.maskName').textContent=record.name;
  const before=await image(data.icon),original=data.source&&await image(data.source);
  const canvas=get('.maskStage canvas'),cx=canvas.getContext('2d',{willReadFrequently:true});
  canvas.width=before.width;canvas.height=before.height;
  const knobs=get('.maskOptions');
  for(const slider of knobs.querySelectorAll('input')){
    slider.oninput=()=>slider.nextElementSibling.value=slider.value+(slider.id==='brushRadius'?' px':'%');
    slider.oninput();
  }
  const report=t=>get('#maskReport').textContent=t;
  const notes={add:'恢复原图颜色和不透明度，范围限定在已对齐的主体裁框内。',erase:'拖动画笔擦去多余背景，松开后预览。',soften:'只柔化涂过的边缘，保留原有半透明区域。',color:'仅修整稳定背景旁的边缘颜色，不改变透明度。',replace:'拖动选择矩形，松开后预览局部替换。'};
  const strokes=[],redo=[];
  const plans=get('.repairList'),pair=get('#repairPair'),stage=get('.maskStage');
  get('.repairBefore').src=before.src;
  let highlight=null;
  const zoom=get('.repairZoom');
  function detail(edited,[x,y]){
    for(const [i,canvas] of [...zoom.querySelectorAll('canvas')].entries()){
      const context=canvas.getContext('2d');
      context.clearRect(0,0,canvas.width,canvas.height);
      context.imageSmoothingEnabled=false;
      const W=30,H=26;
      context.drawImage(i?edited:before,Math.floor(x-W/2),Math.floor(y-H/2),W,H,0,0,canvas.width,canvas.height);
    }
  }
  const diagnostics=data.diagnostics.slice();
  if(data.multi)diagnostics.push({why:'多帧局部修复 · 试验',advice:'限已有来源页。只在位置与原图颜色吻合时尝试修补。',proposal:'multi'});
  for(const note of diagnostics){
    const block=document.createElement('div');
    const action=document.createElement('button'),hint=document.createElement('small');
    action.textContent=note.proposal?'预览 · '+note.why:'定位 · '+note.why;
    hint.textContent=note.advice;
    if(note.proposal)action.dataset.plan=note.proposal;
    action.onclick=()=>run(async()=>{
      if(!note.proposal){
        highlight=note.box;marked=true;display='result';report(note.advice);
        return;
      }
      if(strokes.length)return;
      report('正在比较像素…');
      const result=await post('plan',{code:note.proposal});
      const edited=await image(result.icon);
      token=result.token;now=edited;changed=result.changed;
      detail(edited,result.focus);
      strokes.push({mode:'repair',code:note.proposal});redo.length=0;
      mode='erase';display='result';marked=false;highlight=null;
      get('.maskCompare img').hidden=true;
      report(result.info.why+' · '+changed+' 个像素变化。可撤销，保存前请核对。');
    });
    block.append(action,hint);plans.append(block);
  }
  if(!diagnostics.length)plans.textContent='未发现明显异常，请核对细节。';
  function sideBySide(value){
    stage.classList.toggle('paired',value);
    pair.setAttribute('aria-pressed',String(value));
    get('.repairBefore').hidden=!value;
    pair.textContent=value?'返回单图':'并排对照';
  }
  pair.onclick=()=>{display='result';marked=false;sideBySide(!stage.classList.contains('paired'));draw()};
  let mode='erase',display='result',now=before,stroke,token,busy=false,changed=0,base=0,marked=true;
  const trace=data.trace;
  const join=a=>a?.join('、')||'无';
  get('.maskTrace p').textContent=trace?[
    '原图 '+join(trace.source_size),'初框 '+join(trace.initial_box),'最终框 '+join(trace.final_box),
    '触边像素按左、上、右、下排列','扩框前 '+join(trace.initial_hits),
    ...Object.entries(trace.model_hits).map(([k,v])=>k+' '+join(v)),
    '修整后 '+join(trace.final_hits),'成品位置 '+join(trace.placement.placed),
    data.coverage!=null?'对比区域覆盖 '+Math.round(data.coverage*100)+'%':'未测覆盖率'
  ].join('\n'):'本条没有分阶段记录。';
  function draw(){
    cx.clearRect(0,0,canvas.width,canvas.height);
    cx.drawImage(display==='raw'?original:display==='before'?before:now,0,0);
    if(display==='alpha'){
      const im=cx.getImageData(0,0,canvas.width,canvas.height),v=im.data;
      for(let i=0;i<v.length;i+=4){v[i]=v[i+1]=v[i+2]=v[i+3];v[i+3]=255}
      cx.putImageData(im,0,0);
    }
    if(marked&&display==='result'&&!stroke){
      cx.strokeStyle='#f07a1b';cx.lineWidth=2;
      for(const {box:[l,t,r,b]} of highlight?[{box:highlight}]:data.risks)cx.strokeRect(l-2,t-2,r-l+4,b-t+4);
    }
    if(stroke){
      cx.strokeStyle=mode==='erase'?'#e0524990':'#00ae9690';cx.lineJoin=cx.lineCap='round';
      const [x,y]=stroke.path[0];
      if(mode==='replace'){
        const [u,v]=stroke.path.at(-1);
        cx.lineWidth=2;cx.strokeRect(x,y,u-x,v-y);
      }else{
        cx.lineWidth=2*stroke.radius;cx.beginPath();cx.moveTo(x,y);
        for(const p of stroke.path)cx.lineTo(...p);
        cx.stroke();
      }
    }
    for(const [k,name] of [['maskShow','raw'],['maskAlpha','alpha'],['maskCompare','before']])
      get('#'+k).setAttribute('aria-pressed',String(display===name));
  }
  function sync(){
    get('#maskUndo').disabled=!strokes.length;
    get('#maskRedo').disabled=!redo.length;
    get('#maskSave').disabled=!changed;
    get('#maskShow').disabled=!original;
    for(const b of plans.querySelectorAll('[data-plan]'))b.disabled=!!strokes.length;
    pair.hidden=!changed;
    zoom.hidden=strokes.length!==1||strokes[0].mode!=='repair';
    if(!changed)sideBySide(false);
    const repairing=[...strokes,...redo].some(s=>s.mode==='repair');
    get('#maskReplace').disabled=!token||repairing;
    get('#maskPredict').disabled=!original||repairing||[...strokes,...redo].some(s=>s.mode==='replace');
    for(const b of modal.querySelectorAll('[data-tool]')){
      b.setAttribute('aria-pressed',String(mode===b.dataset.tool));
      b.disabled=!original&&['add','color'].includes(b.dataset.tool);
    }
    get('#maskReplace').setAttribute('aria-pressed',String(mode==='replace'));
    get('.maskTip').textContent=notes[mode]+(!original?' 缺少可对齐的原图，部分操作不可用。':'');
  }
  async function run(fn){
    if(busy)return;
    busy=true;modal.setAttribute('aria-busy','true');
    try{await fn()}catch(e){report(e.message)}
    finally{busy=false;modal.removeAttribute('aria-busy');sync();draw()}
  }
  async function preview(next){
    const start=performance.now();
    const res=next.length?await post('preview',{strokes:next,token}):{changed:0};
    const im=next.length?await image(res.icon):before;
    now=im;changed=res.changed;display='result';marked=false;
    report(next.length+' 笔 · '+changed+' 个像素变化 · '+Math.round(performance.now()-start)+' ms');
  }
  function discard(){if(!busy&&(!strokes.length||confirm('放弃本次尚未保存的笔迹？')))modal.close()}
  modal.oncancel=e=>{e.preventDefault();discard()};
  modal.onclose=()=>modal.remove();
  get('#maskCancel').onclick=discard;
  const choose=name=>{mode=name;display='result';sync();draw()};
  for(const b of modal.querySelectorAll('[data-tool]'))b.onclick=()=>choose(b.dataset.tool);
  get('#maskUndo').onclick=()=>run(async()=>{await preview(strokes.slice(0,-1));redo.push(strokes.pop())});
  get('#maskRedo').onclick=()=>run(async()=>{await preview([...strokes,redo.at(-1)]);strokes.push(redo.pop())});
  get('#maskBase').onclick=()=>{get('.maskStage').dataset.base=base=(base+1)%3};
  for(const [k,name] of [['maskShow','raw'],['maskAlpha','alpha'],['maskCompare','before']])
    get('#'+k).onclick=()=>{display=display===name?'result':name;draw()};
  function point(e){
    const rect=canvas.getBoundingClientRect();
    return [[e.clientX-rect.left,rect.width,canvas.width],[e.clientY-rect.top,rect.height,canvas.height]]
      .map(([n,d,size])=>Math.max(0,Math.min(size-1,Math.floor(size*n/d))));
  }
  canvas.onpointerdown=e=>{
    if(busy||!e.isPrimary||e.button!==0||stroke)return;
    if(strokes.length>=100){report('已达到 100 笔，请先保存');return}
    display='result';canvas.setPointerCapture(e.pointerId);
    stroke={mode,path:[point(e)],radius:+get('#brushRadius').value,hardness:+get('#brushHardness').value,
      strength:+get('#brushStrength').value};draw();
  };
  canvas.onpointermove=e=>{
    if(!stroke||!e.isPrimary)return;
    if(stroke.path.length<4095)stroke.path.push(point(e));draw();
  };
  canvas.onpointercancel=()=>{stroke=null;draw()};
  canvas.onpointerup=e=>{
    if(!stroke||!e.isPrimary)return;
    const entry=stroke;stroke=null;entry.path.push(point(e));
    if(entry.mode==='replace'){
      const [x,y]=entry.path[0],[u,v]=entry.path.at(-1);
      entry.box=[Math.min(x,u),Math.min(y,v),Math.max(x,u)+1,Math.max(y,v)+1];delete entry.path;
    }
    run(async()=>{await preview([...strokes,entry]);strokes.push(entry);redo.length=0});
  };
  get('#maskPredict').onclick=()=>run(async()=>{
    report('正在生成候选蒙版…');
    const res=await post('candidate',{mode:get('.maskCompare select').value});
    token=res.token;
    const img=get('.maskCompare img');img.src='data:image/png;base64,'+res.mask;img.hidden=false;
    choose('replace');report('已生成候选 · '+res.ms+' ms · 在左侧框选要采用的区域');
  });
  function brushSettings(){
    return {base,radius:+get('#brushRadius').value,hardness:+get('#brushHardness').value,strength:+get('#brushStrength').value};
  }
  get('#brushPreferences').onclick=()=>LocalPreferences.open('mask',brushSettings,p=>{
    stage.dataset.base=base=p.base;
    for(const [key,value] of [['brushRadius',p.radius],['brushHardness',p.hardness],['brushStrength',p.strength]]){
      const input=get('#'+key);input.value=value;input.oninput();
    }
  });
  async function commit(op){
    if(op==='undo'&&!confirm('恢复上一次保存前的图标？本次未保存笔迹会丢弃。'))return;
    await post(op,{strokes,token});
    if(op==='apply'&&strokes.some(s=>!['repair','replace'].includes(s.mode)))LocalPreferences.observe('mask',brushSettings());
    modal.close();
    await refresh();message(op==='undo'?'已恢复上一次保存前的图标。':'已保存蒙版修改，请复核当前条目。');
  }
  get('#maskSave').onclick=()=>run(()=>commit('apply'));
  get('#maskRevert').hidden=!data.undo;
  get('#maskRevert').onclick=()=>run(()=>commit('undo'));
  modal.onkeydown=e=>{
    if(e.ctrlKey&&e.key.toLowerCase()==='z'){
      e.preventDefault();get(e.shiftKey?'#maskRedo':'#maskUndo').click();
    }
  };
  document.body.append(modal);modal.showModal();
  sync();draw();
  report(data.risks.length?'橙框标记 '+data.risks.length+' 处触边或独立小块，仅供核对。':'选区外保留原像素，关闭可放弃修改。');
}
