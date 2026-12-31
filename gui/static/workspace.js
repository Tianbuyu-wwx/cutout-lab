/* Shared navigation, private queue, batch summary and local review history. */
(function(){
  'use strict';
  function summary(rows){
    const count=f=>rows.filter(f).length;
    return {total:rows.length,accepted:count(x=>x.status==='已确认'),drafts:count(x=>x.has_draft),
      blocked:count(x=>x.error||x.held||x.conflicts?.length||x.has_draft||x.status==='需重核'),
      failures:count(x=>!!x.error),stale:count(x=>x.status==='需重核')};
  }
  function estimate(items){
    const live=items.find(x=>x.state==='active');
    if(!live||!live.total||live.elapsed<2||!live.progress||live.progress>live.total)return null;
    const waiting=items.filter(x=>x.state==='ready'||x.state==='paused');
    const same=waiting.every(x=>Object.keys(live.settings).every(k=>live.settings[k]===x.settings[k]));
    const seconds=n=>Math.ceil(live.elapsed*n/live.progress),left=live.total-live.progress;
    return {remaining:seconds(left),
      all:same?seconds(left+waiting.reduce((s,x)=>s+x.count,0)):null};
  }
  function modelName(settings){
    if(settings.mode==='manual')return '手动模式';
    return ({single_ben2:'BEN2',single_u2:'U²-NetP',single_lite:'BiRefNet-lite',assist_cpu:'低负载半自动',
      fuse_union:'三模型并集',fuse_vote:'三模型投票',fuse_smart:'三模型融合'})[settings.model]||'自动处理';
  }
  function duration(n){
    const value=Math.max(0,Math.ceil(n));
    return value<60?value+' 秒':Math.floor(value/60)+' 分 '+value%60+' 秒';
  }
  if(typeof module!=='undefined'&&module.exports){module.exports={summary,estimate,duration};return}
  const $=id=>document.getElementById(id),proof=!!$('guideOpen');
  const review=()=>window.reviewWorkspace;
  const el=(tag,text='',cls='')=>{
    const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;
  };
  const box=cls=>el('div','',cls),line=()=>box('hubLine'),note=s=>el('p',s,'hubNote');
  const dlg=el('dialog');dlg.id='hub';dlg.setAttribute('aria-labelledby','hubTitle');
  const head=box('hubHead'),nav=el('nav'),body=box('hubBody'),info=el('p','','hubAlert');
  const heading=el('h2','工作台');heading.id='hubTitle';
  head.append(heading,el('span','本机处理 · Ctrl + K'));
  nav.setAttribute('aria-label','工作台导航');
  info.setAttribute('role','status');info.hidden=true;
  dlg.append(head,nav,body,info);document.body.append(dlg);
  let section='',token=0,locked=false,tasks=null,tick,reading=false,failures=0,tasksWasBusy=false;
  const tabs={home:'首页',capture:'采集',tasks:'处理队列',review:'审核中心',catalog:'图鉴库',delivery:'交付中心',compare:'多图对照',history:'操作历史'};
  const ping=(s,warn=false)=>{info.textContent=s;info.hidden=!s;info.classList.toggle('problem',warn)};
  const clock=s=>new Date(s*1000).toLocaleString('zh-CN',{hour12:false});
  async function api(path,params,allowEmpty=false){
    const response=await fetch('/api/'+path,params===undefined?{cache:'no-store'}:
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(params)});
    if(allowEmpty&&response.status===404)return [];
    const data=await response.json();
    if(!response.ok)throw Error(data.error||'暂时无法打开，请重试');
    return data;
  }
  async function run(fn){
    if(locked)return;
    locked=true;dlg.setAttribute('aria-busy','true');ping('');
    try{await fn()}catch(e){ping(e.message||'操作未完成，请刷新后重试。',true)}
    finally{locked=false;dlg.removeAttribute('aria-busy')}
  }
  function button(host,label,fn,id='',primary=false){
    const b=el('button',label,primary?'primary':'');if(id)b.id=id;
    b.type='button';b.onclick=()=>run(fn);host.append(b);return b;
  }
  button(head,'关闭',()=>dlg.close(),'hubClose');
  dlg.oncancel=e=>{if(locked)e.preventDefault()};
  dlg.onclose=()=>{section='';token++;body.replaceChildren();ping('')};
  for(const [key,name]of Object.entries(tabs)){
    const b=button(nav,name,()=>show(key),'hub-'+key);b.dataset.tab=key;
  }
  function clearForChange(){
    if(review()?.dirty())throw Error('有修改尚未保存。请先按 Ctrl + S 保存，或等待当前操作结束。');
  }
  function route(target,id){
    if(target!==proof){
      clearForChange();location.href=(target?'/proof':'/')+(id?'#go-'+id:'');return;
    }
    const ctrl=$(id);
    if(!ctrl||ctrl.disabled)throw Error('当前入口尚未就绪，请检查批次或等待处理结束。');
    dlg.close();ctrl.click();
  }
  function sectionTitle(s,desc){
    body.append(el('h3',s));if(desc)body.append(note(desc));
  }
  function actions(){
    const row=line();body.append(row);return row;
  }
  function step(host,label,desc,fn){
    const b=button(host,'',fn);b.append(el('b',label),el('span',desc));return b;
  }
  async function rows(){
    if(proof&&review()?.items().length)return review().items();
    return api('review',undefined,true);
  }
  function metrics(values){
    const grid=box('hubStats');
    for(const [label,n]of values){const c=box('');c.append(el('strong',String(n)),el('span',label));grid.append(c)}
    body.append(grid);
  }
  async function home(key){
    const [data,images,jobs]=await Promise.all([rows(),api('images'),api('tasks')]);
    if(key!==token)return;
    const stats=summary(data);
    const ready=jobs.items.filter(i=>i.state==='done').length;
    const todo=jobs.items.filter(i=>['active','paused','ready','failed'].includes(i.state)).length;
    const next=stats.drafts?'review':ready||todo?'tasks':stats.total>stats.accepted?'review':images.length&&!stats.total?'tasks':stats.total?'delivery':'capture';
    sectionTitle('接下来做什么',window.cutoutSpaceName||'当前游戏空间');
    const lead=box('hubLead'),text=box('');
    const words={
      capture:['先选一组图片或录屏','拖入截图，或从录屏中挑选画面。敏感画面请先排除。'],
      tasks:[ready?'有 '+ready+' 批结果可以载入':todo?'查看后台处理进度':'待处理 '+images.length+' 张图片','可直接处理当前一批，也可以分批排队。每批结果单独保留。'],
      review:[stats.drafts?'有 '+stats.drafts+' 条草稿待恢复':'还剩 '+(stats.total-stats.accepted)+' 条待确认','从上次的位置继续，先核对风险和未保存的改动。'],
      delivery:['当前批次已全部确认','核对清单后选择规格，导出到本机。']
    }[next];
    text.append(el('b',words[0]),note(words[1]));lead.append(text);
    button(lead,'打开'+tabs[next],()=>show(next),'hubNext',true);body.append(lead);
    metrics([['待处理图片',images.length],['当前批次',stats.total],['已确认',stats.accepted],['需留意',stats.blocked]]);
    const grid=box('hubSteps');body.append(grid);
    step(grid,'01　选素材','图片、录屏或自定义选区',()=>show('capture'));
    step(grid,'02　处理与核对','先处理异常，再抽查成品',()=>show(stats.total?'review':'tasks'));
    step(grid,'03　保存与交付','工作包留进度，交付只选确认项',()=>show('delivery'));
    body.append(note('快捷操作　Ctrl + K 打开工作台　Alt + 1 至 6 切换前六项　Alt + C 对照　Alt + H 历史'));
    if(proof)button(actions(),'返回导入页',()=>route(true,'back'));
  }
  function capture(){
    sectionTitle('选择素材来源','原图请自行保留。导入后检查缩略图和文件名。');
    const grid=box('hubSteps');body.append(grid);
    step(grid,'截图','可一次选择多张本机图片',()=>route(false,'imageFiles'));
    step(grid,'录屏','先看选帧，再补缺页与遮挡',()=>route(false,'recordingOpen'));
    step(grid,'模板','按游戏保存框选位置和常用设置',()=>route(false,'recipeOpen'));
    step(grid,'网格切图','按行列拆分整齐排列的物品',()=>route(false,'tilesOpen'));
    step(grid,'本地工作包','恢复以前保存的校对批次',()=>route(false,'importBundleBtn'));
    step(grid,'采集设置','查看收件箱、监听和出错记录',()=>route(false,'settingsBtn'));
    if(proof)body.append(note('采集在导入页打开。请先保存当前修改。'));
  }
  async function reviewTab(key,delivery){
    const data=await rows();
    if(key!==token)return;
    const s=summary(data);
    sectionTitle(delivery?'本地交付摘要':'审核中心',s.total?'只统计当前已保存的记录。':'还没有处理结果。');
    if(!s.total){button(actions(),'选择素材',()=>show('capture'));return}
    metrics([['总条目',s.total],['已确认',s.accepted],['有草稿',s.drafts],['需重核',s.stale]]);
    const row=actions();
    if(delivery){
      button(row,'预览交付规格',()=>route(true,'deliveryBtn'),'hubDelivery',true).disabled=!s.accepted;
      button(row,'保存整批工作包',()=>route(true,'exportBtn'),'hubBundle');
      body.append(note('还剩 '+(s.total-s.accepted)+' 条未确认。工作包包含未确认条目，请单独保留原图。'));
      if(s.total>s.accepted)button(actions(),'去核对',()=>show('review'));
      const record=await api('assets',{action:'open',batch:data[0].batch,rows:data.map(({id,rev})=>({id,rev}))});
      if(key!==token)return;
      if(record.deliveries?.length){
        sectionTitle('近期交付','当前批次的本机记录，文件移动后请自行核对。');
        for(const x of record.deliveries.slice().reverse()){
          const block=box('hubEntry');block.append(el('b',x.at+' · '+x.kind+' · '+x.items.length+' 项'),note('SHA256　'+x.sha256));body.append(block);
        }
      }
      return;
    }
    button(row,'继续引导审核',()=>route(true,'guideOpen'),'hubGuide',true);
    if(proof){
      const count=ReviewGuide.plan(data).rows.evidence.length;
      if(count)button(row,'核对名称来源 · '+count,()=>{
        clearForChange();dlg.close();return review().evidence();
      },'hubEvidence');
    }
    button(row,'并排看图',()=>show('compare'));
    button(row,'查看操作历史',()=>show('history'));
    body.append(note('抠图失败 '+s.failures+' 条。切换条目时保存编辑，确认仍需你操作。按 Ctrl + S 保存，Alt + 左右键切换。'));
    if(s.failures)body.append(note('在异常条目点「单独重跑此图」。原图移动后，请用「找回原图」再继续。'));
    if(proof&&s.drafts)button(actions(),'定位有草稿的条目',()=>{
      if(!$('riskFilter').querySelector('option[value="有草稿"]')&&![...$('riskFilter').options].some(x=>x.value==='有草稿'))return route(true,'guideOpen');
      clearForChange();dlg.close();$('riskFilter').value='有草稿';$('riskFilter').dispatchEvent(new Event('change'));
    });
  }
  function catalog(){
    sectionTitle('图鉴库','选择项目后查看缺项和版本变化。跨批补充只写入项目副本。');
    const grid=box('hubSteps');body.append(grid);
    step(grid,'完整度地图','按类别、地区与编号查缺项',()=>{dlg.close();window.openProjectArchive('gaps')});
    step(grid,'版本变化','对照本次新增、变化和未覆盖的范围',()=>{dlg.close();window.openProjectArchive('version')});
    step(grid,'素材库','搜索、检查近似项和库外物品',()=>route(proof,'libraryBtn'));
  }
  function compare(){
    sectionTitle('并排对照','左右图只供核对。可选同一条目的不同页面，或比较近似条目。');
    const api=review(),list=api?.compare();
    if(!list?.length){button(actions(),'打开成品校对',()=>route(true,'guideOpen'));return}
    const grid=box('hubPictures'),tools=actions();
    body.append(grid);
    const controls=[];
    function pane(idx){
      const card=box('hubPane'),select=el('select'),source=el('select'),img=el('img'),desc=note('');
      select.setAttribute('aria-label',idx?'右侧条目':'左侧条目');
      source.setAttribute('aria-label',idx?'右侧画面':'左侧画面');
      list.forEach((r,i)=>select.add(new Option((i+1)+'　'+api.title(r),String(i))));
      function draw(){
        const r=list[select.selectedIndex],mode=source.value;
        img.alt=api.title(r)+' · '+source.selectedOptions[0].text;
        desc.textContent=img.alt;
        img.onerror=()=>{desc.textContent='画面不可用，请检查来源或成品。'};
        img.src=mode==='icon'||mode==='mask'?api.iconURL(r)+(mode==='mask'?'&alpha=1':''):api.rawURL(r,Number(mode))+'?full=1';
      }
      function update(){
        const r=list[select.selectedIndex];
        source.replaceChildren(new Option('成品','icon'),new Option('蒙版','mask'));
        r.pages.forEach((name,i)=>source.add(new Option('来源 '+(i+1)+'　'+name,String(i))));
        if(!idx&&r.pages.length)source.value=String(Math.min(api.page(),r.pages.length-1));
        draw();
      }
      select.onchange=update;source.onchange=draw;
      const viewport=box('hubViewport');viewport.append(img);
      card.append(select,source,viewport,desc);grid.append(card);
      controls.push({select,source,update,draw,img,viewport});update();
    }
    pane(0);pane(1);
    button(tools,'原图与成品',()=>{
      controls[1].select.selectedIndex=controls[0].select.selectedIndex;
      controls.forEach(x=>x.update());
    });
    button(tools,'下一条成品',()=>{
      controls[1].select.selectedIndex=(controls[0].select.selectedIndex+1)%list.length;
      for(const p of controls){p.update();p.source.value='icon';p.draw()}
    }).disabled=list.length<2;
    const zoom=el('select');zoom.setAttribute('aria-label','同步缩放');
    for(const scale of [1,2,4])zoom.add(new Option(scale+' 倍',String(scale)));
    zoom.onchange=()=>{
      const v=controls[0].viewport;
      const x=(v.scrollLeft+v.clientWidth/2)/v.scrollWidth;
      const y=(v.scrollTop+v.clientHeight/2)/v.scrollHeight;
      for(const {img,viewport}of controls){
        img.style.width=img.style.height=Number(zoom.value)*100+'%';
        viewport.scrollLeft=x*viewport.scrollWidth-viewport.clientWidth/2;
        viewport.scrollTop=y*viewport.scrollHeight-viewport.clientHeight/2;
        viewport.classList.toggle('zoomed',zoom.value!=='1');
      }
    };
    tools.append(zoom);
    for(const [i,p]of controls.entries()){
      p.img.draggable=false;
      let drag;
      const v=p.viewport;
      v.onpointerdown=e=>{
        if(e.button!==0||zoom.value==='1')return;
        v.setPointerCapture(e.pointerId);
        drag=[e.clientX+v.scrollLeft,e.clientY+v.scrollTop];
      };
      v.onpointermove=e=>{if(drag){v.scrollLeft=drag[0]-e.clientX;v.scrollTop=drag[1]-e.clientY}};
      v.onlostpointercapture=()=>{drag=null};
      p.viewport.onscroll=()=>{
        const other=controls[1-i].viewport;
        if(other.scrollLeft!==p.viewport.scrollLeft)other.scrollLeft=p.viewport.scrollLeft;
        if(other.scrollTop!==p.viewport.scrollTop)other.scrollTop=p.viewport.scrollTop;
      };
    }
  }
  const historyKinds={edit:'校对',mask:'蒙版',project:'项目',workflow:'工作流',preference:'偏好'};
  function defaultsText(scope,x){
    if(scope==='batch')return modelName(x)+' · '+x.size+' px';
    if(scope==='mask')return ['透明格','深色','白色'][x.base]+' · 半径 '+x.radius+' · 硬度 '+x.hardness+'% · 强度 '+x.strength+'%';
    return x.sizes.join('、')+' px · '+x.percent+'% · '+(x.categories?'分目录':'同目录')+' · '+(x.named?'按名称':'按编号');
  }
  async function toolPreview(item,key,trigger){
    clearForChange();
    const panel=box('hubRestore'),opts=line();
    const heading=el('b',historyKinds[item.kind]+' · '+item.label);
    panel.append(heading);
    let apply;
    if(item.kind==='mask'){
      const {id,batch,rev,guard,token}=item,origin={id,batch,rev,guard,token};
      const preview=await api('mask',{...origin,op:'history-preview'});
      const pair=box('hubHistoryPair');
      for(const [title,src]of [['当前图标',preview.current],['撤销后',preview.previous]]){
        const f=el('figure'),img=el('img');img.src='data:image/png;base64,'+src;img.alt=title;
        f.append(img,el('figcaption',title));pair.append(f);
      }
      await Promise.all(Array.from(pair.querySelectorAll('img'),img=>img.decode()));
      panel.append(pair,note('仅回退这张图标最近的蒙版修改。请重新核对确认状态，已导出的文件保持原样。'));
      apply=()=>api('mask',{...origin,op:'history-undo',receipt:preview.receipt});
    }else if(item.kind==='project'){
      const change={action:'undo',project:item.project,rev:item.rev};
      const result=await api('projects',{...change,preview:true});
      panel.append(note(result.summary.join(' ')),note('影响 '+result.affected.length+' 条项目记录，当前校对批次保持原样。'));
      apply=()=>api('projects',{...change,preview:false});
    }else if(item.kind==='workflow'){
      for(const c of item.changes)panel.append(note(c.action+'「'+c.name+'」'));
      panel.append(note('仅回退已保存的常用列表，已导入的素材和排队任务保持原样。'));
      apply=()=>api('studio/profile',{op:'undo',revision:item.revision});
    }else if(item.kind==='preference'){
      panel.append(note('当前　'+defaultsText(item.scope,item.current)),note('回退后　'+defaultsText(item.scope,item.previous)),
        note('移除最近一版偏好。'+(item.enabled?'保留启用状态。':'仍为停用。')+'现有画面和队列参数保持原样。'));
      apply=()=>api('local-preferences',{op:'rollback',scope:item.scope,revision:item.revision});
    }else return;
    if(key!==token||!trigger.isConnected)return;
    body.querySelector('.hubRestore')?.remove();
    const cancel=button(opts,'取消',()=>{panel.remove();trigger.focus()});
    const submit=button(opts,'确认回退',async()=>{
      if(key!==token||!panel.isConnected)return;
      clearForChange();
      submit.disabled=true;
      try{await apply()}
      catch(e){throw Error(e.message+' 请刷新历史后核对结果。')}
      try{
        if(item.kind==='mask')await window.reviewStudio?.refresh();
        await show('history');ping('已回退「'+item.label+'」。请核对当前版本。');
      }catch{ping('回退已完成，请重新打开工作台查看最新状态。',true)}
    },'hubRestoreApply',true);
    panel.append(opts);
    trigger.closest('.hubEntry').after(panel);
    cancel.focus({preventScroll:true});panel.scrollIntoView({block:'nearest'});
  }
  async function history(key){
    sectionTitle('本机操作历史','按最近变化排列。校对逐步撤销，其他工具可以单独预览并回退最近一版。');
    const data=await Promise.allSettled([api('history'),api('history/tools')]);
    if(key!==token)return;
    const list=data[0].value?.items||[],tools=data[1].value;
    const unavailable=[...tools?.unavailable||[]];
    if(!tools)unavailable.push('工具历史');
    if(!data[0].value)unavailable.push('校对历史');
    if(unavailable.length)body.append(note('暂时无法读取「'+unavailable.join('、')+'」，请核对文件后刷新。'));
    const all=[...list.map(x=>({...x,kind:'edit'})),...tools?.items||[]].sort((a,b)=>b.at-a.at);
    const bar=actions(),results=box('hubHistory');
    const filter=el('select');filter.setAttribute('aria-label','筛选操作来源');
    for(const [kind,label]of Object.entries({all:'全部来源',...historyKinds})){
      const count=kind==='all'?all.length:all.filter(x=>x.kind===kind).length;
      if(count)filter.add(new Option(label+'（'+count+'）',kind));
    }
    if(all.length)bar.append(filter);
    button(bar,'刷新历史',()=>show('history'),'hubHistoryRefresh');
    body.append(results);
    if(!all.length){results.append(note('暂无可显示的操作。'));return}
    function draw(){
      results.replaceChildren();
      for(const item of all){
        if(filter.value!=='all'&&filter.value!==item.kind)continue;
        const row=box('hubEntry'),txt=box('');
        row.dataset.source=item.kind;
        const label=item.kind==='edit'?item.label+' · '+item.count+' 条':item.label;
        const detail=item.kind==='edit'?(item.current?'':' · 批次或内容已变')+
          (item.fields.length?'　'+item.fields.join('、'):''):
          item.kind==='project'?' · '+item.action:item.draft?' · 请先处理草稿':'';
        txt.append(el('span',historyKinds[item.kind],'hubKind'),el('b',label),note(clock(item.at)+detail));
        row.append(txt);results.append(row);
        if(item.kind!=='edit'){
          const b=button(row,'预览回退',()=>toolPreview(item,key,b));
          b.disabled=!!item.draft;
        }else if(item.undo)button(row,'撤销这一步',async()=>{
          clearForChange();
          if(!confirm('撤销「'+item.label+'」，恢复此前保存的内容或确认状态？'))return;
          await api('history',{op:'undo',token:item.token});
          await window.reviewStudio?.refresh();
          await show('history');ping('已撤销，请核对恢复后的内容。');
        },'hubUndo');
      }
    }
    filter.onchange=draw;draw();
    if(list.length)button(actions(),'清空校对历史',async()=>{
      if(!confirm('清空文字、核名和确认的撤销记录？已保存的内容与其他工具历史会保留。此操作无法撤销。'))return;
      await api('history',{op:'clear',token:list[0].token});await show('history');
    });
  }
  const stateName={active:'处理中',ready:'等待',done:'可载入',opened:'已载入',failed:'失败',paused:'已暂停'};
  function status(data){
    if(!data)return;
    tasks=data;
    const todo=data.items.filter(t=>t.state!=='opened').length;
    const current=data.items.find(t=>t.state==='active');
    if(!proof&&$('run')&&!document.body.classList.contains('pending')){
      $('run').disabled=data.busy;
      $('addTask').disabled=data.busy;
      if(data.busy)$('stat').textContent=current?.progress?'后台处理中 '+current.progress+' / '+current.total:'正在后台处理，请在工作台查看进度';
      else if(tasksWasBusy)$('stat').textContent='后台队列已停止，去工作台查看结果。';
    }
    tasksWasBusy=data.busy;
    $('hubOpen').textContent=todo?'工作台 · '+todo:'工作台';
    if($('stepRun'))$('stepRun').textContent=data.busy?'处理中':'处理队列';
    clearTimeout(tick);
    if(data.busy)tick=setTimeout(refreshTasks,1800);
  }
  async function refreshTasks(){
    if(reading||locked||document.hidden){tick=setTimeout(refreshTasks,2500);return}
    reading=true;
    try{
      const previous=tasks;
      const data=await api('tasks');
      if(locked||previous!==tasks){
        if(!tasks||tasks.busy)tick=setTimeout(refreshTasks,1800);
        return;
      }
      failures=0;status(data);
      if(section==='tasks'&&dlg.open)drawTasks(data);
    }catch{
      if(section==='tasks')ping('进度暂时不可用，正在重试。',true);
      if(++failures<=8)tick=setTimeout(refreshTasks,4000);
    }finally{reading=false}
  }
  async function taskChange(op,item=null,payload={}){
    if(op==='open'){
      clearForChange();
      if(!confirm('将这批结果载入校对页？当前成果会先在本机备份。请先导出需要保留的工作包。'))return;
    }
    if(op==='remove'&&!confirm('从队列移除这批任务及其临时结果？原图和已载入的成果保留。'))return;
    if(op==='start'&&!confirm('按顺序处理所有等待和暂停的任务？请保持软件打开，处理完成后自行选择载入。'))return;
    const data=await api('tasks',{op,version:tasks.version,key:item?.key,revision:tasks.revision,...payload});
    status(data);
    if(op==='open'){location.href='/proof';return}
    drawTasks(data);
    if(op==='add')ping('已记住本批文件和设置。可以返回选择下一批，或开始队列。');
  }
  async function addBatch(){
    const input=window.batchWorkspace?.selection();
    if(!input?.ids.length)throw Error('请先在导入页选择图片，等待当前任务结束。');
    await taskChange('add',null,input);
  }
  function drawTasks(data){
    const previous=body.scrollTop,focus=document.activeElement?.id;
    body.replaceChildren();
    sectionTitle('后台队列','先加入当前列表，再换一组图片。每批单独处理，原图请勿移动。关闭软件后重新打开队列，点击继续。');
    const row=actions();
    if(data.busy)button(row,data.stopping?'正在暂停…':'暂停队列',()=>taskChange('pause'),'pauseQueue').disabled=data.stopping;
    else{
      if(!proof)button(row,'加入当前列表',addBatch,'enqueueBatch');
      else button(row,'去导入页',()=>route(true,'back'));
      button(row,data.items.some(t=>t.state==='paused')?'继续队列':'开始队列',()=>taskChange('start'),'runQueue',true)
        .disabled=!data.items.some(t=>['ready','paused'].includes(t.state));
    }
    button(row,'刷新',()=>show('tasks'),'reloadQueue');
    if(data.warning)body.append(note(data.warning));
    if(data.items.some(x=>x.state==='opened'))body.append(note('继续校对会恢复所选批次的编辑和确认状态。移除前请先保存需要的工作包。'));
    if(!data.items.length)body.append(note('队列为空。单批处理也可以在导入页直接开始。'));
    const eta=estimate(data.items);
    for(const item of data.items){
      const block=box('hubEntry'),txt=box(''),opts=line();
      const title=item.count+' 张 · '+item.sample;
      txt.append(el('b',stateName[item.state]+'　'+title));
      txt.append(note(clock(item.created)+' · '+modelName(item.settings)+' · '+item.settings.size+' px'+(item.seconds?' · 用时 '+duration(item.seconds):'')));
      if(item.state==='active'){
        const progress=el('progress');progress.max=item.total||item.count;
        if(item.progress)progress.value=item.progress;
        txt.append(progress,note(item.progress?item.progress+' / '+item.total+
          (eta?' · 本批剩余约 '+duration(eta.remaining)+(eta.all!==null?' · 整队约 '+duration(eta.all):''):''):'准备模型与原图…'));
      }
      if(item.reason)txt.append(note(item.reason));
      if(item.failed)txt.append(note(item.failed+' 条处理失败，请载入后逐项修复。'));
      if(!data.busy){
        if(item.state==='failed')button(opts,'重新排队',()=>taskChange('retry',item));
        if(['done','opened'].includes(item.state))button(opts,item.state==='done'?'载入校对':'继续校对',()=>taskChange('open',item),'open-'+item.key,true);
        button(opts,'移除',()=>taskChange('remove',item));
      }
      block.append(txt,opts);body.append(block);
    }
    body.scrollTop=previous;
    if(focus&&body.contains($(focus)))$(focus).focus({preventScroll:true});
  }
  async function show(tab='home'){
    if(!dlg.open)dlg.showModal();
    const key=++token;section=tab;body.replaceChildren();body.scrollTop=0;ping('');
    for(const b of nav.children)b.setAttribute('aria-current',String(b.dataset.tab===tab));
    if(tab==='home')return home(key);
    if(tab==='capture')return capture();
    if(tab==='catalog')return catalog();
    if(tab==='review'||tab==='delivery')return reviewTab(key,tab==='delivery');
    if(tab==='compare')return compare();
    if(tab==='history')return history(key);
    const data=await api('tasks');status(data);
    if(key===token)drawTasks(data);
  }
  $('hubOpen').onclick=()=>run(()=>show());
  document.querySelectorAll('.appbar [data-open]').forEach(b=>b.onclick=()=>run(()=>show(b.dataset.open)));
  if($('addTask'))$('addTask').onclick=()=>run(async()=>{await show('tasks');await addBatch()});
  document.addEventListener('keydown',e=>{
    if(e.isComposing||e.repeat||e.defaultPrevented||e.shiftKey||e.metaKey||
        document.querySelector('dialog[open]:not(#hub),.modal.on')||document.body.classList.contains('lines'))return;
    if(e.ctrlKey&&!e.altKey&&e.key.toLowerCase()==='k'){
      e.preventDefault();if(dlg.open&&!locked)dlg.close();else run(()=>show());return;
    }
    if(!e.altKey||e.ctrlKey||e.target.closest('textarea,input,select,[contenteditable]'))return;
    const tab=({c:'compare',h:'history'})[e.key.toLowerCase()]||(/^[1-6]$/.test(e.key)&&Object.keys(tabs)[Number(e.key)-1]);
    if(tab){e.preventDefault();run(()=>show(tab))}
  });
  window.addEventListener('focus',()=>{if(!locked&&!document.hidden)refreshTasks()});
  refreshTasks();
  window.batchWorkspace?.reconnect().catch(()=>{});
  const target=location.hash.slice(4);
  if(location.hash.startsWith('#go-')&&['guideOpen','deliveryBtn','exportBtn','imageFiles','recordingOpen','recipeOpen','tilesOpen','importBundleBtn','settingsBtn'].includes(target)){
    window.history.replaceState(null,'',location.pathname);
    let left=100;
    const ready=()=>{
      if($(target)&&!$(target).disabled&&(!proof||review()?.items().length)){
        if(target==='imageFiles'){run(()=>show('capture'));return}
        $(target).click();
      }else if(--left)setTimeout(ready,120);
      else run(()=>show(proof?'review':'capture'));
    };
    ready();
  }
})();
