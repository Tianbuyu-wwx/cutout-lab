// Standalone archive. Switching projects never changes the editor's live work or gallery.
(() => {
  const dlg=document.createElement('dialog');
  dlg.className='libraryDialog projectBox';
  dlg.setAttribute('aria-label','项目库');
  document.body.append(dlg);
  const el=(tag,text='',cls='')=>{const n=document.createElement(tag);n.textContent=text;n.className=cls;return n};
  const line=()=>el('div','','libRow'),note=s=>el('p',s,'libNote');
  let mapView={},destination='';
  let active='',current,header,main,status,picked='',batch='',busy=false,readonly=false,filter='',term='';
  const png=(key,title)=>{
    const img=el('img','','projectThumb');img.alt=title;img.loading='lazy';
    if(key)img.src='/api/projects/'+active+'/png/'+key;
    else img.hidden=true;
    return img;
  };
  const api=async(action,options={})=>{
    const finish=window.beginReviewWait?.();
    try{return await timedRequest(action,options)}finally{finish?.()}
  };
  const timedRequest=async(action,options={})=>{
    const resp=await fetch('/api/projects',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,project:active,rev:current?.rev,...options})});
    const result=await resp.json();
    if(!resp.ok)throw Error(result.error||'读取失败');
    return result;
  };
  function say(text,problem=false){
    status.hidden=!text;status.textContent=text;status.classList.toggle('isError',problem);
  }
  async function run(fn){
    if(busy)return;
    busy=true;dlg.setAttribute('aria-busy','true');say('');
    try{await fn()}catch(e){say(e.message,true)}
    finally{busy=false;dlg.removeAttribute('aria-busy')}
  }
  function button(host,name,fn,id='',cls=''){
    const b=el('button',name,cls);if(id)b.id=id;
    b.onclick=()=>run(fn);host.append(b);return b;
  }
  function input(host,name,value=''){
    const n=el('input');n.type='text';n.placeholder=name;n.setAttribute('aria-label',name);n.value=value;host.append(n);return n;
  }
  function select(host,label,options,old=''){
    const s=el('select');s.setAttribute('aria-label',label);
    for(const [k,name] of options)s.add(new Option(name,k));
    if([...s.options].some(o=>o.value===old))s.value=old;
    host.append(s);return s;
  }
  function setup(){
    header=el('div','','libHead');status=el('div','','libStatus');main=el('section','','libBody projectMain');
    status.setAttribute('role','status');
    dlg.replaceChildren(header,status,main);
    header.append(el('strong','项目库'));
    say('');
  }
  const close=()=>button(header,'关闭',()=>dlg.close(),'projectClose');
  async function home(){
    mapView={};
    active='';current=null;picked=batch=term=filter='';readonly=false;
    setup();close();
    const {projects}=await api('list');
    const form=line(),name=input(form,'新项目名称');
    button(form,'新建项目',async()=>{
      active=(await api('create',{name:name.value})).project;destination='';
      await load();
    },'projectCreate','primary');
    main.append(el('h3','本机项目'),form,note('项目库是独立的长期存档。归档、核准和补齐都只改项目副本，不会确认工作区或向素材库写入。'));
    for(const p of projects){
      const box=line();box.classList.add('projectCard');
      box.append(el('b',p.name),note(p.id.slice(0,8)+' · '+(p.at||'不可用')));
      if(!p.damaged)button(box,'打开',async()=>{
        active=p.id;await load();
        const target=destination;destination='';
        if(target==='version'||target==='gaps'){
          const btn=dlg.querySelector(target==='version'?'#projectVersions':'#projectCoverage');
          setTimeout(()=>{if(dlg.open&&btn?.isConnected)btn.click()},0);
        }
      },'','projectOpen');
      button(box,'查看备份',async()=>{active=p.id;await backups()});
      main.append(box);
    }
  }
  async function backups(){
    const {backups}=await api('backups');
    setup();button(header,'全部项目',home);close();
    main.append(el('h3','本机备份'),note('恢复将创建独立项目，不会替换原库。备份含来源路径和未公开资料，请妥善保管。'));
    if(!backups.length)main.append(note('暂无已登记的备份。'));
    for(const b of backups){
      const box=line();box.append(note(b.time+' · '+b.key.slice(0,8)));
      button(box,'恢复为副本',async()=>{
        if(!confirm('校验备份并另建项目？'))return;
        active=(await api('restore',{key:b.key})).project;
        picked=batch=filter=term='';await load();
      },'','projectRestore');main.append(box);
    }
  }
  async function archive(){
    const p=await api('inspect');
    main.replaceChildren(el('h3','归档当前工作区'),note('共 '+p.count+' 条，工作区已确认 '+p.verified+' 条。未确认内容保留为待核，项目内身份需要单独指定。'));
    if(p.duplicates.length)main.append(el('p','已有相同记录　'+p.duplicates.join('、'),'libWarn'));
    const form=line(),name=input(form,'批次名称'),version=input(form,'游戏版本（可留空）');
    main.append(form);
    button(form,p.duplicates.length?'仍另存一批':'确认归档',async()=>{
      const result=await api('archive',{name:name.value,version:version.value,fingerprint:p.fingerprint,duplicate:!!p.duplicates.length});
      batch=result.batch;term=picked=filter='';await load();say('已归档。没有自动合并物品或指定正式图。');
    },'projectArchiveCommit','primary');
    button(form,'取消',()=>load());
  }
  async function change(action,params={}){
    const payload={record:picked,...params};
    const preview=await api(action,{...payload,preview:true});
    if(!confirm(preview.summary.join('\n')+'\n受影响 '+preview.affected.length+' 条，只修改项目副本。继续吗？'))return;
    await api(action,{...payload,preview:false});await load();say('已保存新的项目修订。');
  }
  function caption(r){
    return [r.fields['名称']||'未命名',r.category,r.variant||'标准',r.version||'版本待核',
      current.body.batches[r.batch].name].join(' · ');
  }
  async function compare(host,id){
    const other=current.body.records[id],self=current.body.records[picked];
    if(!other)throw Error('请先选择要比较的历史记录。');
    const result=await api('compare',{record:picked,other:id});
    host.replaceChildren(el('b','当前工作图与历史工作图'));
    const images=line();images.append(png(self.icon,'当前工作图'),png(other.icon,'历史工作图'));
    host.append(images,note(result.visible_change?'图标可见像素不同':result.byte_change?'仅编码或透明像素不同':'图标内容一致'));
    const picks=[];
    for(const f of result.fields){
      const label=el('label','','projectDiff'),check=el('input');check.type='checkbox';
      check.disabled=!f.allowed;check.onchange=()=>{};
      label.append(check,el('span',f.field+'　'+(f.current||'空')+' → '+(f.other||'空')+(f.allowed?'':' · 仅对照')));
      host.append(label);picks.push([check,f.field]);
    }
    if(picks.some(([c])=>!c.disabled))button(host,'预览补齐',()=>change('fill',{other:id,fields:picks.filter(([c])=>c.checked).map(([,k])=>k)}),'projectFill');
    if(other.official){
      host.append(note('对方正式图'),png(other.official,'历史正式图'));
      button(host,'以对方正式图替换本条工作图',()=>change('image',{other:id}));
    }
    if(!result.fields.length)host.append(note('没有文字差异。'));
  }
  function details(pane,r){
    pane.replaceChildren();pane.scrollTop=0;
    if(!r)return;
    pane.append(el('h3',caption(r)),note((r.verified?'已核准':'待核准')+' · '+(r.entity?'物品 '+r.entity.slice(0,8):'未建立身份')+' · '+r.pages.length+' 个来源页'));
    const art=line();
    for(const [key,title] of [['icon','工作图'],['reference','参考图'],['official','正式图']]){
      const slot=el('div','','projectSlot');slot.append(note(title));
      if(r[key])slot.append(png(r[key],title));else slot.append(note('未指定'));
      art.append(slot);
    }
    pane.append(art);
    const missing=r.progress.missing;
    pane.append(note(missing.length?'待补　'+missing.join('、'):'已填写所需字段'));
    if(r.progress.unknown)pane.append(note('科普入口待核，未计入缺页。'));
    if(r.conflicts.length)pane.append(el('p','待核对冲突　'+r.conflicts.join('、'),'libWarn'));
    if(r.binding?.id)pane.append(note('归档时的素材库关联　'+r.binding.name+(r.binding.stale?'（当时已失效）':'')+' · '+r.binding.revision.slice(0,8)));
    const evidence=el('details');evidence.append(el('summary','查看来源与参数'));
    r.pages.forEach((p,i)=>{
      const source=line();source.append(note([p.tab,p.name,p.digest?.slice(0,12)].filter(Boolean).join(' · ')));
      if(!readonly&&p.id!==r.source&&r.pages.length>1)button(source,'拆出副页',()=>change('detach',{page:i}));
      evidence.append(source);
    });
    evidence.append(note(JSON.stringify(r.params)));pane.append(evidence);
    if(!readonly){
      const actions=line();pane.append(actions);
      if(!r.verified)button(actions,'人工核准本条',()=>change('verify'),'projectVerify');
      if(r.entity&&!r.official)button(actions,'退回未分配',()=>change('unassign'),'projectUnassign');
      if(r.entity&&r.verified&&r.version&&r.icon&&r.official!==r.icon)
        button(actions,'指定为正式图',()=>change('official'),'projectOfficial');
      if(r.museum){
        const edu=select(actions,'科普入口',['待核','有入口','无入口'].map(v=>[v,v]),r.edu);
        button(actions,'保存入口',()=>change('edu',{value:edu.value}));
      }
      const control=el('details'),wrap=line();
      control.open=!r.entity&&r.verified;
      control.append(el('summary','核准身份与跨批对照'),wrap);
      const variant=input(wrap,'变体（标准可留空）',r.variant),version=input(wrap,'游戏版本',r.version);
      button(wrap,r.entity?'拆为独立物品':'新建独立物品',()=>change(r.entity?'split':'new',{variant:variant.value,version:version.value}),'projectIdentity');
      const other=line();control.append(other);
      const choices=Object.entries(current.body.records).filter(([k,o])=>o.entity&&o.category===r.category&&k!==picked);
      const choice=select(other,'历史物品',[['','选择已核身份'],...choices.map(([k,o])=>[k,caption(o)+' · '+o.entity.slice(0,8)])]);
      const comparison=el('div','','projectCompare');
      if(r.fills?.length||r.disputed?.length){
        control.open=true;
        if(r.disputed?.length)control.append(note('不同来源记录不一致，暂不补齐 · '+r.disputed.join('、')));
        for(const match of r.fills||[]){
          const source=current.body.records[match.other];
          const row=line();
          row.append(note(current.body.batches[source.batch].name+' · '+match.fields.join('、')));
          button(row,'核对可补项',async()=>{
            choice.value=match.other;
            await compare(comparison,match.other);
            comparison.scrollIntoView({block:'nearest'});
          },'','projectQuickFill');
          control.append(row);
        }
      }
      if(r.supplements?.length){
        const candidates=el('div');
        candidates.append(note(r.supplements.length===1?'补拍来源待核，请对照两端':'多条可能的补拍归属，逐条核对'));
        for(const match of r.supplements){
          const o=current.body.records[match.other],pair=line();
          pair.append(png(o.icon,'原有工作图'),note(caption(o)+' · 可补 '+match.fields.join('、')));
          button(pair,'核对归属',()=>{
            choice.value=match.other;
            comparison.replaceChildren(note('本次　'+r.pages.map(p=>p.name).join('、')),
              note('历史　'+o.pages.map(p=>p.name).join('、')));
            for(const field of match.fields)comparison.append(note(field+'　'+r.fields[field]));
            comparison.append(note('确认是同一物品后可合并，再从历史条目逐项补齐。'));
          });
          candidates.append(pair);
        }
        control.append(candidates);
      }
      choice.onchange=()=>comparison.replaceChildren();
      button(other,'合并到此物品',()=>change('link',{variant:variant.value,version:version.value,other:choice.value}),'projectLink');
      button(other,'比较并补齐',()=>compare(comparison,choice.value),'projectCompare');
      control.append(comparison,note('合并按整条归属。名称和图片相同也不会自动合并。不同变体、版本或类别不能互补。'));
      pane.append(control);
    }
    pane.append(el('h3','项目字段'));
    for(const [key,value] of Object.entries(r.fields)){
      const field=el('div','','projectField');
      field.append(el('b',key),el('span',value||(r.manual.includes(key)?'人工留空':'未填写')));
      if(!readonly&&key!=='类别')button(field,'修改',()=>{
        const edit=el('textarea');edit.value=value;edit.rows=value.length>35?5:2;edit.setAttribute('aria-label',key);
        field.replaceChildren(el('b',key),edit);
        button(field,'保存',()=>change('edit',{field:key,value:edit.value}));
        edit.focus();
      });
      pane.append(field);
    }
    if(!readonly){
      const box=el('div','','projectHistory');pane.append(box);
      button(box,'字段履历',async()=>{
        const data=await api('history',{record:picked});
        box.replaceChildren(el('b','修订与来源'));
        if(!data.history.length)box.append(note('尚未修改字段'));
        for(const h of data.history.slice().reverse()){
          box.append(note(h.key+'　'+(h.before||'空')+' → '+(h.after||'空')+' · '+(h.source===picked?'人工':h.source.slice(0,8))));
          button(box,'恢复此前的'+h.key,()=>change('edit',{field:h.key,value:h.before}));
        }
      });
    }
  }
  async function load(history){
    current=await api('view',{history});
    readonly=!!history;
    const {records,batches,name}=current.body;
    setup();header.append(el('b',name),note('项目 '+active.slice(0,8)+' · '+Object.keys(batches).length+' 批'));
    button(header,'切换项目',home,'projectHome');
    if(readonly)button(header,'返回最新',()=>load());
    else{
      button(header,'归档当前批次',archive,'projectArchive','primary');
      button(header,'撤销',()=>change('undo'),'projectUndo');
      button(header,'校验',async()=>{const r=await api('check');say('项目结构和 '+r.assets+' 个资产校验通过。')},'projectCheck');
      button(header,'图鉴完整度',()=>CatalogMap.show({current,load,header,main,button,el,line,select,input,note,png,mapView,close,
        open:async id=>{batch=term=filter='';picked=id;await load()}
      }),'projectCoverage');
      button(header,'版本对照',()=>versionPanel({current,setup,load,header,main,api,say,button,el,line,select,input,note,png,close,run}),'projectVersions');
      button(header,'备份',async()=>{const r=await api('backup');say('已校验本地备份　out/projects/backups/'+r.backup+'.sqlite3')},'projectBackup');
      button(header,'恢复副本',backups,'projectBackups');
    }
    close();
    const controls=line();
    const query=input(controls,'查找名称或编号',term);
    const b=select(controls,'选择批次',[['','全部批次'],...Object.entries(batches).map(([k,v])=>[k,v.name+' · '+k.slice(0,6)])],batch);
    const f=select(controls,'盘点状态',[['','全部状态'],['gaps','有缺项'],['supplements','补拍待核'],['unknown','入口待核'],['ready','已齐'],['unverified','未核准身份']],filter);
    const versions=select(controls,'查看历史',[['','当前修订'],...current.events.map(e=>[e.rev,e.time+' · '+e.kind])],history);
    versions.onchange=()=>run(()=>load(versions.value));
    const count=note(''),split=el('div','','projectSplit'),list=el('div','','projectList'),pane=el('section','','projectDetail');
    split.append(list,pane);
    main.append(controls,count,split);
    if(readonly)say('正在只读查看历史修订。');
    function draw(){
      batch=b.value;term=query.value;filter=f.value;
      const rows=Object.entries(records).sort((a,b)=>a[1].order-b[1].order).filter(([,r])=>(!batch||r.batch===batch)
        &&(!term||[r.fields['名称'],r.fields['编号']].some(s=>s?.includes(term)))
        &&(!filter||({gaps:r.progress.missing.length,supplements:r.supplements?.length,unknown:r.progress.unknown,ready:r.progress.complete,
                         unverified:!r.entity||!r.verified||!r.version})[filter]));
      count.textContent='当前筛选 '+rows.length+' 条 · 已齐 '+rows.filter(([,r])=>r.progress.complete).length+
        ' 条 · 科普入口待核 '+rows.filter(([,r])=>r.progress.unknown).length+' 条';
      list.replaceChildren();
      if(!rows.some(([id])=>id===picked))picked=rows[0]?.[0]||'';
      let chosen;
      for(const [id,r] of rows){
        const btn=button(list,'',()=>{
          picked=id;chosen?.setAttribute('aria-pressed','false');btn.setAttribute('aria-pressed','true');
          chosen=btn;details(pane,r);
        },'','projectRecord');
        btn.setAttribute('aria-pressed',String(picked===id));
        if(picked===id)chosen=btn;
        const text=el('span');
        text.append(el('b',r.fields['名称']||'待命名'),note(batches[r.batch].name+' · '+(r.progress.complete?'已齐':!r.entity?'未建身份':r.verified?'有待补项':'需复核')));
        btn.append(png(r.icon,'工作图'),text);
      }
      if(!rows.length)list.append(note(Object.keys(records).length?'没有匹配的记录。':'先在工作台处理截图，再点击「归档当前批次」。'));
      details(pane,records[picked]);chosen?.scrollIntoView({block:'nearest'});
    }
    query.oninput=b.onchange=f.onchange=draw;draw();
  }
  dlg.oncancel=e=>{if(busy)e.preventDefault()};
  function open(target){if(!dlg.open){
    destination=['version','gaps'].includes(target)?target:'';
    setup();dlg.showModal();run(home);
  }}
  document.getElementById('projectBtn')?.addEventListener('click',open);
  window.openProjectArchive=open;
})();
