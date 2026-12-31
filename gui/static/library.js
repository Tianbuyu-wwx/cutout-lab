// Two explicit workflows: choosing an identity and curating reference images.
// A search response is never assigned to a working field on its own.
(() => {
  'use strict';
  const byId=id=>document.getElementById(id);
  const make=(tag,text='',cls='',id='')=>{
    const el=document.createElement(tag);
    if(text!==null)el.textContent=text;
    if(cls)el.className=cls;
    if(id)el.id=id;
    return el;
  };
  const div=cls=>make('div','',cls), row=()=>div('libRow');
  const note=s=>make('p',s,'libNote'), title=s=>make('h3',s);
  const image=(src,alt)=>{
    const img=make('img','','libImage');img.alt=alt;img.loading='lazy';img.src=src;
    return img;
  };
  function select(options,caption,id){
    const s=make('select','','',id);s.setAttribute('aria-label',caption);
    for(const [value,label] of options)s.add(new Option(label,value));
    return s;
  }
  function input(caption,value='',id=''){
    const i=make('input','','',id);i.type='text';i.value=value??'';i.autocomplete='off';
    i.placeholder=caption;i.setAttribute('aria-label',caption);return i;
  }
  function checkbox(caption,onchange){
    const box=make('input');box.type='checkbox';box.setAttribute('aria-label',caption);
    box.onchange=()=>onchange(box.checked);return box;
  }
  function button(host,label,fn,cls='',id=''){
    const b=make('button',label,cls,id);b.type='button';b.onclick=()=>run(fn);
    host.append(b);return b;
  }
  const api=async(path,body)=>{
    const finish=window.beginReviewWait?.();
    try{return await timedRequest(path,body)}finally{finish?.()}
  };
  const timedRequest=async(path,body)=>{
    const resp=await fetch(path.startsWith('/api/')?path:'/api/library'+path,{
      cache:'no-store',...(body!==undefined?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})
    });
    let data;
    try{data=await resp.json()}catch{throw Error('本地服务未返回有效结果，请重试。')}
    if(!resp.ok || data.error)throw Error(data.error||'操作失败，请重试。');
    return data;
  };
  function panel(id,name){
    const dlg=make('dialog','','libraryDialog',id);
    dlg.setAttribute('aria-label',name);
    document.body.append(dlg);return dlg;
  }
  const lib=panel('libraryDialog','本地素材库'), delivery=panel('deliveryDialog','导出交付');
  let dialog,header,nav,status,body,footer,ctx,snapshot,work,preview;
  let busy=false,dirty=false;
  const uri=s=>encodeURIComponent(s);
  const sampleURL=id=>'/api/library/png/'+uri(id)+'?v='+uri(snapshot.revision);
  const identify=r=>({id:r.id,rev:r.rev});
  const accepted=r=>r.status==='已确认';
  const detail=item=>[item.category,item.number,item.size,item.version].filter(Boolean).join(' · ');
  const catalogItem=id=>snapshot.items.find(x=>x.id===id);
  function alertMessage(msg,problem=false){
    status.textContent=msg||'';status.hidden=!msg;status.classList.toggle('isError',problem);
  }
  function canDiscard(){
    return !dirty||confirm('还有未提交的修改或勾选。放弃这些内容吗？');
  }
  function close(){
    if(busy||!canDiscard())return;
    dialog.close();
    dialog.replaceChildren();ctx=work=snapshot=preview=null;dirty=false;
  }
  for(const d of [lib,delivery])d.oncancel=e=>{e.preventDefault();close()};
  async function run(action){
    if(busy)return;
    busy=true;dialog.setAttribute('aria-busy','true');
    alertMessage('');
    try{await action()}
    catch(err){alertMessage(err.message||'操作失败，请重试。',true)}
    finally{busy=false;dialog.removeAttribute('aria-busy')}
  }
  function screen(tab){
    dirty=false;preview=null;
    for(const b of nav.children)b.setAttribute('aria-pressed',String(b.dataset.tab===tab));
    body.replaceChildren();body.scrollTop=0;
    footer.replaceChildren();footer.hidden=true;
    alertMessage('');
  }
  function foot(...children){footer.hidden=false;footer.append(...children)}
  function empty(host,text,reason){
    const area=div('libEmpty');
    area.append(title(text),note(reason));host.append(area);return area;
  }
  async function load(){
    snapshot=await api('');
    const n=snapshot.items.reduce((sum,x)=>sum+x.samples.filter(s=>s.active).length,0);
    const shared=new Set(snapshot.items.flatMap(x=>x.samples.filter(s=>s.shared&&s.active).map(s=>s.digest)));
    byId('libCount').textContent=snapshot.items.length+' 个物品 · '+n+' 张有效样图 · '+shared.size+' 组共图 · '+snapshot.items.filter(x=>x.title_sample).length+' 份标题';
  }
  async function open(mode,context=null){
    if(lib.open||delivery.open)return;
    ctx=context;work=null;preview=null;dirty=false;
    dialog=mode==='delivery'?delivery:lib;
    header=div('libHead');nav=div('libTabs');status=div('libStatus');status.setAttribute('role','status');
    body=div('libBody');footer=div('libFoot');
    header.append(make('strong',dialog===lib?'本地素材库':'导出交付'),make('span','','libNote','libCount'));
    const exit=make('button','关闭','',dialog===lib?'libClose':'deliveryClose');exit.onclick=close;
    header.append(exit);
    dialog.replaceChildren(header,nav,status,body,footer);
    nav.hidden=dialog!==lib;status.hidden=footer.hidden=true;
    if(dialog===lib){
      const tab=(label,key,fn,id='')=>{
        const b=button(nav,label,async()=>{if(canDiscard())await fn()},'',id);
        b.dataset.tab=key;
      };
      tab('全部物品','catalog',async()=>{await load();catalog()},'libCatalog');
      tab('导入建库','import',()=>imports(),'libImports');
      if(ctx){
        tab('当前条目','match',()=>lookup('match'),'libCurrent');
        tab('批量检索','scan',scan,'libScan');
      }
      tab('记录与备份','manage',async()=>{await load();manage()},'libManage');
    }
    dialog.showModal();
    await run(async()=>{
      if(dialog===delivery){exportView();return}
      body.append(note('正在读取本机素材库…'));
      await load();
      if(mode==='import')imports();
      else if(mode==='add'||mode==='match')await lookup(mode);
      else catalog();
    });
  }
  function split(){
    const canvas=div('libSplit'),main=div('libMain'),aside=div('libAside');
    canvas.append(main,aside);body.append(canvas);return [main,aside];
  }
  function itemFields(host,item={},notify=()=>{dirty=true}){
    const entries=[['name','标准名称'],['category','类别'],['number','图鉴编号'],['version','游戏版本'],['size','尺寸'],['latin','学名']];
    const form=div('libForm'),fields={};
    for(const [key,label] of entries){
      const box=make('label',label),el=input(label,item[key]);
      el.dataset.key=key;el.oninput=()=>notify(key,el.value);fields[key]=el;
      box.append(el);form.append(box);
    }
    host.append(form);
    return ()=>Object.fromEntries(entries.map(([k])=>[k,fields[k].value.trim()]));
  }
  function itemPicker(){
    return select([['','请选择已有物品'],...snapshot.items.map(x=>[x.id,[x.name,detail(x)].filter(Boolean).join(' · ')])],'选择已有物品');
  }
  function confirmImpact(info){
    const {history,affected}=info;
    const live=affected.map(x=>({
      kind:'本批',name:x.name,record:x.id.slice(0,8),
      before:x.was_stale?'失效':'匹配',after:x.stale?'失效':'匹配'
    }));
    const rows=[...live,...history.rows];
    const changed=x=>x.before!==x.after||x.image_before!==x.image_after;
    const changes=rows.filter(changed);
    const invalid=live.filter(x=>changed(x)&&x.after==='失效').length;
    const restored=live.filter(x=>changed(x)&&x.after==='匹配').length;
    const affectedHistory=history.rows.filter(changed).length;
    const dlg=make('dialog','','libraryDialog libImpact','libImpact');
    dlg.setAttribute('aria-labelledby','libImpactHeading');
    const head=div('libHead'),content=div('impactContent'),actions=div('libFoot');
    head.append(make('strong','确认'+info.action,'','libImpactHeading'),note('有效样图 '+info.active_before+' → '+info.active_after+' 张'));
    const summary=div('impactSummary');
    const change=div('libRow');
    if(info.sample)change.append(image(sampleURL(info.sample),'本次操作的样图'));
    const subject=div('');
    const effect=[];
    if(invalid)effect.push('本批将失效 '+invalid+' 条');
    if(restored)effect.push('本批将恢复 '+restored+' 条');
    if(affectedHistory)effect.push('历史状态变化 '+affectedHistory+' 处');
    if(info.titles_removed)effect.push('移除标题样本 '+info.titles_removed+' 份');
    subject.append(make('b',info.detail),make('p',effect.join(' · ')||'未发现关联状态变化',invalid?'libWarn':'libNote'));
    change.append(subject);
    summary.append(change);
    if(info.changes.length){
      const items=make('details');
      items.append(make('summary','涉及 '+info.items+' 个物品，查看样图和标题变化'));
      for(const x of info.changes){
        const name=x.name&&x.next_name&&x.name!==x.next_name?x.name+' → '+x.next_name:x.next_name||x.name;
        const label=x.title_before===x.title_after?'':x.title_after?' · 恢复标题':' · 移除标题';
        items.append(note(name+'  #'+x.id+'　有效样图 '+x.before+' → '+x.after+label));
      }
      summary.append(items);
    }
    content.append(summary);
    if(info.action==='恢复备份'){
      content.append(make('p','将替换整个图库，并先在本机备份当前图库。','libWarn'));
    }
    const count=kind=>rows.filter(x=>x.kind===kind).length;
    const scope=div('impactCounts');
    const totals=[['本批关联',live.length],['项目归档',count('项目')],['留存校对',count('校对')]];
    if(history.backups)totals.push(['自动备份',count('备份')]);
    for(const [name,n] of totals){
      const box=div('');box.append(make('b',String(n)),make('span',name));scope.append(box);
    }
    content.append(scope,note('已检查 '+history.projects+' 个项目、'+history.retained+' 份留存校对、'+history.backups+' 份自动备份。同一条目可能同时出现在多处。'));
    if(history.skipped.length){
      const warning=make('details','','libWarn');
      warning.append(make('summary',history.skipped.length+' 处无法核对，影响范围可能不完整'),note(history.skipped.join('、')));
      content.append(warning);
    }
    if(rows.length){
      const tools=row(),list=div('impactList');
      const filter=select([['all','全部关联'],['changed','状态变化'],['本批','仅本批'],['项目','仅项目'],['校对','仅留存校对'],['备份','仅自动备份']],'影响范围','libImpactFilter');
      const search=input('查项目、批次或物品','','libImpactSearch');
      const result=make('small');result.setAttribute('role','status');
      tools.append(filter,search,result);
      const sorted=[...changes,...rows.filter(x=>!changed(x))];
      function draw(){
        const term=search.value.trim().toLowerCase();
        const view=sorted.filter(x=>(filter.value==='all'||filter.value===x.kind||filter.value==='changed'&&changed(x))&&
          [x.name,x.item,x.project,x.project_id,x.batch,x.batch_id,x.version,x.record].some(s=>s&&s.toLowerCase().includes(term)));
        result.textContent=view.length+' 条';
        list.replaceChildren();
        let pos=0;
        function more(){
          for(const x of view.slice(pos,pos+40)){
            const line=div('impactLine'),from=[x.project,x.project_id,x.batch,x.batch_id,x.version].filter(Boolean).join(' · ');
            const label=x.name+(x.item&&x.name!==x.item?' / '+x.item:'');
            const state=make('strong',x.before===x.after?x.after:x.before+' → '+x.after);
            line.classList.toggle('isChanged',changed(x));
            line.append(make('b',label),state,note((from||'当前批次')+'　#'+x.record));
            if(x.image_before){
              const text=x.image_before===x.image_after?x.image_after:x.image_before+' → '+x.image_after;
              line.append(note('归档参考图在图库中　'+text));
            }
            if(x.limited||x.archived_stale){
              line.append(note([x.limited?'旧记录缺少完整绑定证据，请核对原图':'',x.archived_stale?'归档时已失效':''].filter(Boolean).join(' · ')));
            }
            list.append(line);
          }
          pos+=40;
          if(view.length>pos){
            const next=make('button','再看 '+Math.min(40,view.length-pos)+' 条');
            next.onclick=()=>{next.remove();more()};list.append(next);
          }
        }
        more();
      }
      filter.onchange=search.oninput=draw;
      tools.classList.add('impactTools');
      content.append(tools,list);
      draw();
    }
    actions.append(note('历史记录只核对图库一侧。不会更改成品、归档或自动换绑。'));
    const cancel=make('button','取消','','libImpactCancel');
    const yes=make('button','确认'+info.action,'primary','libImpactApply');
    actions.append(cancel,yes);
    dlg.append(head,content,actions);
    document.body.append(dlg);
    return new Promise(resolve=>{
      cancel.onclick=()=>dlg.close('cancel');
      yes.onclick=()=>dlg.close('apply');
      dlg.onclose=()=>{dlg.remove();resolve(dlg.returnValue==='apply')};
      cancel.autofocus=true;
      dlg.showModal();
    });
  }
  async function change(op,params,after,message){
    const request={op,revision:snapshot.revision,...params};
    const info=await api('/impact',request);
    if(op!=='alias'||info.affected.length||info.history.rows.length||info.history.skipped.length){
      if(!await confirmImpact(info))return;
    }
    await api('/action',{...request,impact:info.impact});
    dirty=false;work=null;
    await load();
    if(ctx)await ctx.refresh();
    after();alertMessage(message);
  }
  function catalog(focusId=''){
    screen('catalog');
    const [main,aside]=split(),tools=row(),grid=div('libTiles');
    const search=input('搜索名称、别名或编号','','libSearch');
    const categories=['',...new Set(snapshot.items.map(x=>x.category).filter(Boolean))];
    const filter=select(categories.map(c=>[c,c||'全部类别']),'按类别筛选');
    tools.append(search,filter);
    let diagnostics=null,selectedId=focusId;
    const pending=checkbox('仅看待排查',()=>draw());
    const check=button(tools,'检查样图',async()=>{
      if(!canDiscard())return;
      const res=await api('/diagnostics',{revision:snapshot.revision});
      dirty=false;diagnostics=res.samples;
      const reviews=snapshot.items.filter(needsReview).length;
      pending.disabled=false;
      alertMessage('每个物品最多比较 '+res.limit+' 张样图，'+reviews+' 个物品待排查。代表姿态仅供参考，不会自动换图。');
      draw(selectedId);
    },'','libDiagnostics');
    check.disabled=!snapshot.items.length;
    pending.disabled=true;pending.id='libOnlyIssues';
    const toggle=make('label','仅看待排查','libRow');toggle.prepend(pending);tools.append(toggle);
    function needsReview(item){
      return !item.samples.some(s=>s.active)||item.samples.some(s=>{
        const d=diagnostics?.[s.id];
        return d&&(d.issues.length||d.similar_to||!d.selected);
      });
    }
    button(tools,'导入 PNG / ZIP',()=>{if(canDiscard())imports()},'primary');
    main.append(tools,grid);
    if(!snapshot.items.length){
      const start=empty(main,'先核对一批参考图','导入命名 PNG、旧成果包或素材库备份。待核准图片不会用于检索。');
      button(start,'选择文件夹',()=>readPreview('folder'),'primary','libPreviewFolder');
      button(start,'选择文件',()=>readPreview('file'),'','libPreviewFile');
      aside.append(title('从哪里开始'),note('同一物品可以保留多个姿态。每张样图都需核对，单张成品也可以建档。'),note('校对工作台的“加入素材库”可以收录本批已确认的主图。'));
      return;
    }
    let active;
    function inspect(item,tile){
      if(active===tile||!canDiscard())return;
      dirty=false;
      selectedId=item.id;
      active?.setAttribute('aria-pressed','false');active=tile;tile.setAttribute('aria-pressed','true');
      aside.replaceChildren();aside.scrollTop=0;
      const start=row(),saveAfter=()=>catalog(item.id);
      start.append(title('物品资料'));
      button(start,'保存修改',async()=>{
        const values=read();
        if(!values.name)throw Error('标准名称不能为空。');
        await change('edit',{item_id:item.id,...values},saveAfter,'物品资料已保存。');
      },'primary','libSaveItem');
      aside.append(start);
      const read=itemFields(aside,item);
      aside.append(note('别名　'+(item.aliases?.join('、')||'未设置')));
      const alias=row(),entry=input('新增别名');
      alias.append(entry);aside.append(alias);
      button(alias,'添加',async()=>{
        if(!entry.value.trim())throw Error('请先输入别名。');
        if(canDiscard())await change('alias',{item_id:item.id,alias:entry.value.trim()},saveAfter,'别名已保存。');
      });
      const heading=row(),sample=item.title_sample;
      heading.append(title('标题样本'));
      button(heading,sample?'更换截图':'添加截图',()=>readPreview('title',item.id),'','libTitleAdd');
      aside.append(heading);
      if(sample){
        aside.append(titleImage('/api/library/title/'+uri(item.id)+'?v='+uri(snapshot.revision),item.name,sample.width),
          note([sample.category,sample.number,sample.size].join(' · ')+'。修改物品资料会移除此样本。'));
        button(heading,'移除',async()=>{
          if(canDiscard())
            await change('clear_title',{item_id:item.id},saveAfter,'已移除标题样本。');
        },'danger','libTitleClear');
      }else aside.append(note('可选。用另一张万象馆原图帮助核对生僻字。'));
      aside.append(title('参考图 · '+item.samples.length));
      for(const s of item.samples){
        const sample=row();sample.classList.add('libSample');
        const src=s.source||{};
        const provenance=src.file||[src.origin,src.title].filter(Boolean).join(' · ')||'校对主图';
        const label=note((s.active?'已启用':'已停用')+(s.shared?' · 共图':'')+' · '+provenance);
        const d=diagnostics?.[s.id];
        if(d){
          const details=[d.selected?'参与检索':'未参与检索',...d.issues];
          if(d.representative)details.push('代表姿态');
          if(d.similar_to)details.push('与第 '+(1+item.samples.findIndex(x=>x.id===d.similar_to))+' 张近似');
          label.append(make('span',details.join(' · '),'libDiagnostic'));
        }
        label.title=[src.batch,src.record,s.at].filter(Boolean).join(' / ');
        sample.append(image(sampleURL(s.id),item.name),label);
        button(sample,s.active?'停用':'启用',async()=>{
          if(!canDiscard())return;
          await change('toggle',{item_id:item.id,sample_id:s.id,active:!s.active},saveAfter,s.active?'已停用该样图。':'已启用该样图。');
        },s.active?'danger':'');
        aside.append(sample);
      }
    }
    function draw(preferred){
      if(!canDiscard()){search.value=search.dataset.last;filter.value=filter.dataset.last;pending.checked=pending.dataset.last==='true';return}
      pending.dataset.last=String(pending.checked);
      search.dataset.last=search.value;filter.dataset.last=filter.value;
      dirty=false;active=null;aside.replaceChildren();grid.replaceChildren();
      const term=search.value.trim().toLowerCase();
      const list=snapshot.items.filter(x=>(!pending.checked||needsReview(x))&&(!filter.value||x.category===filter.value)
        &&[x.name,x.number,x.latin,...(x.aliases||[])].some(v=>String(v||'').toLowerCase().includes(term)));
      let first,sel;
      for(const item of list){
        const sample=item.samples.find(s=>s.active)||item.samples[0];
        const tile=button(grid,'',()=>inspect(item,tile),'libTile');
        tile.setAttribute('aria-pressed','false');tile.title=[item.name,detail(item)].filter(Boolean).join(' / ');
        if(sample)tile.append(image(sampleURL(sample.id),item.name));
        tile.append(make('b',item.name),make('small',sample?.active?(item.category||'未分类')+' · '+item.samples.filter(s=>s.active).length+' 张':'无有效样图'));
        if(diagnostics&&needsReview(item))tile.append(make('small','样图待排查','libWarn'));
        if(!first)first=[item,tile];
        if(preferred===item.id)sel=[item,tile];
      }
      if(first){inspect(...(sel||first));if(sel)sel[1].scrollIntoView({block:'nearest'})}
      else aside.append(note('没有找到这个物品，试试其他名称、编号或类别。'));
    }
    search.oninput=()=>draw();filter.onchange=()=>draw();draw(focusId);
  }
  function titleImage(url,name,width){
    const img=image(url,name);
    img.className='libTitleImage';
    img.style.width=Math.round(36*width)+'px';
    return img;
  }
  const pendingScan=x=>x.status!=='candidate'&&x.status!=='poor'&&x.status!=='empty'&&!x.binding;
  async function focusedIntake(picker){
    if(!canDiscard())return;
    const rows=work.results.filter(pendingScan).map(identify);
    const focus={batch_id:work.batch_id,revision:work.revision,rows};
    alertMessage(picker==='folder'?'请选择透明 PNG 文件夹。正在核对文件名和已核准的标题…':
      '请选择另一批万象馆原图。正在本机逐张读取，可能需要几分钟…');
    const data=await api('/preview',{picker,focus});
    alertMessage('');
    if(data.cancelled)return;
    if(data.revision!==snapshot.revision)throw Error('图库已变化，请重新检索。');
    referencePreview(data,true,picker==='folder');
  }
  async function afterIntake(count,photos){
    const saved='已核准 '+count+(photos?' 张样图':' 份标题')+'。';
    // A new scan is a separate read. A failed refresh must not replay a successful import.
    dirty=false;work=null;screen('scan');
    try{
      await load();await ctx.refresh();
      work=await search(ctx.items().filter(ctx.hasIcon));
      drawScan('new');
      alertMessage(saved+'已重新检索，现有 '+work.results.filter(x=>!x.binding&&x.status!=='candidate').length+' 项未关联待核。');
    }catch(err){
      alertMessage(saved+'刷新失败，请点“批量检索”重试。'+err.message,true);
    }
  }
  function referencePreview(data,fromPixels=false,photos=false){
    screen('import');
    const [main,aside]=split(),selected=new Map();
    const count=make('span','','libSummary','libTitleCount');
    foot(count);
    const submit=button(footer,photos?'追加所选样图':'核准所选标题',async()=>{
      const rows=[...selected].map(([item_id,index])=>({index,item_id,op:photos?'sample':'title',reviewed:true}));
      const replaces=rows.filter(r=>data.rows[r.index].replace).length;
      const message=photos?'已逐张对照这 '+rows.length+' 张图片？将追加到手动指定的物品，保留原图。':
        '保存 '+rows.length+' 份已核对的标题样本？'+(replaces?'将替换其中 '+replaces+' 份已有样本。':'已有样本会保留。');
      if(!rows.length||!confirm(message))return;
      await api('/import',{token:data.token,revision:data.revision,rows});
      if(data.focus)return afterIntake(rows.length,photos);
      dirty=false;work=null;
      await load();catalog(selected.keys().next().value);
      alertMessage('已核准 '+rows.length+' 份标题样本。请重新检索查看结果。');
    },'primary','libTitleCommit');
    const assigned=new Set();
    function totals(){
      dirty=!!selected.size||assigned.size>0;submit.disabled=!selected.size;
      count.textContent='已勾选 '+selected.size+' / '+data.rows.length+' 份';
    }
    const available=data.rows.filter(r=>!r.invalid),byId=new Map(snapshot.items.map(i=>[i.id,i]));
    const skipped=make('details','','libPoseSkipped');
    skipped.open=!available.length;
    skipped.append(make('summary','有 '+(data.rows.length-available.length)+' 张需另行核对'));
    const manual=make('details','','libPoseSkipped'),unpaired=available.filter(r=>r.manual).length;
    manual.open=!!unpaired&&available.length===unpaired;
    manual.append(make('summary','手动指定物品 · '+unpaired+' 张'));
    if(data.focus){
      const {usable,requested,total}=data.focus,bar=row();
      bar.append(title(photos?'按需补样图':'按需补标题'));
      button(bar,'返回检索',()=>{if(canDiscard())drawScan('new')},'','libFocusBack');
      main.append(bar,make('p','待核项中有 '+usable+' / '+requested+' 项可按原图筛选。文件夹共 '+total+
        ' 张，列出 '+data.rows.length+' 张。','libHint','libFocusSummary'));
      aside.append(title('先核实资料，再决定是否收录'),
        note('类别、编号和尺寸仅用于缩小范围。不同物品也可能相同。核准后会重新检索，不会改名或绑定当前条目。'));
      if(!data.rows.length){
        main.append(note(photos?'没有可核对的同名图片。请先补充标题，或在“导入建库”中手动查看。':
          '没有可核对的新标题。请选另一批原图，或在“导入建库”中查看全部。'));
        totals();return;
      }
    }
    if(!photos&&available.length>unpaired)main.append(title((fromPixels?'已找到同名物品':'逐字核对标题和物品')+' · '+(available.length-unpaired)+' 张'));
    if(unpaired)main.append(manual);
    if(photos)aside.append(note('文件名只用于筛选。请手动选同名物品，左边看库内样图，右边看新图。外观不同或版本不确定请跳过。'));
    else if(fromPixels)aside.append(note('按截图标题查找唯一同名物品。文件名、名称表和规则补字均不参与。未读全时展开“手动指定物品”。请对照字形和样图，再逐张勾选。'));
    if(!photos)aside.append(title('只勾选完全一致的标题'),
      note('核对黑底字形、标准名、编号和尺寸。橙色表示原始 OCR 与物品名有差异，请特别留意漏字。'),
      note('每个物品可勾选一份。保存字形、原图摘要和核对字段，不保存整张截图。检索时会排除同一截图的自我比对。'));
    for(const x of data.rows){
      const line=make(x.manual?'div':'label','','libTitleRow');
      const info=div('libInfo');
      info.append(make('b',x.name+(x.replace?' · 替换已有样本':'')),note('第 '+(x.index+1)+' 张 · '+x.file));
      if(x.invalid){
        info.append(make('span',x.error,'libWarn'));line.append(info);
      }else{
        const check=checkbox('核准标题 '+x.name,v=>{
          if(v&&selected.has(x.item_id)){
            check.checked=false;alertMessage('同一物品只能选一份，请先取消之前的勾选。',true);return;
          }
          if(v)selected.set(x.item_id,x.index);else selected.delete(x.item_id);
          alertMessage('');totals();
        });
        if(!photos)info.append(note(x.metadata),make('span','原始 OCR　'+(x.raw||'未读到'),x.raw===x.name?'libNote':'libWarn'));
        const url='/api/library/preview/'+data.token+'/'+x.index;
        const img=photos?image(url,'待核对的 '+x.file):titleImage(url,x.name,x.width);
        if(photos)img.classList.add('libTitleIcon');
        let icon;
        function ready(){
          const images=icon?[img,icon]:[img];
          check.disabled=!x.item_id||(photos&&byId.get(x.item_id)?.name!==x.name)||
            (fromPixels&&!icon)||!images.every(i=>i.complete&&i.naturalWidth);
          if(check.disabled&&check.checked){check.checked=false;selected.delete(x.item_id);totals()}
          if(line.isConnected&&images.some(i=>i.complete&&!i.naturalWidth))alertMessage('有图片加载失败，相关项不能勾选。请重新预览。',true);
        }
        function target(id){
          if(check.checked){selected.delete(x.item_id);check.checked=false}
          x.item_id=id;
          icon?.remove();icon=null;
          const item=byId.get(id),sample=item?.samples.find(s=>s.active&&!s.shared);
          if(x.manual){
            const wrong=photos&&item&&item.name!==x.name;
            info.firstChild.textContent=wrong?'名称不一致，请重新选择':item?.name||'待核对';
            info.firstChild.classList.toggle('libWarn',!!wrong);
          }
          if(fromPixels&&sample){
            icon=image(sampleURL(sample.id),'库内的'+item.name);
            icon.classList.add('libTitleIcon');
            icon.onload=icon.onerror=ready;line.prepend(icon);
          }
          check.setAttribute('aria-label',(photos?'追加样图 ':'核准标题 ')+(item?.name||'待指定')+' 第 '+(x.index+1)+' 张');
          ready();totals();
        }
        img.onload=img.onerror=ready;
        line.append(check,info,img);
        if(x.manual){
          const pick=select([['','请选择已有物品']],'第 '+(x.index+1)+' 张对应的物品');
          const fill=()=>{
            if(pick.options.length!==1)return;
            for(const item of snapshot.items){
              if((!photos&&item.title_sample)||item.version||!item.samples.some(s=>s.active)||item.samples.some(s=>s.active&&s.shared))continue;
              pick.add(new Option([item.name,detail(item)].filter(Boolean).join(' · '),item.id));
            }
          };
          pick.onfocus=pick.onpointerdown=fill;
          pick.onchange=()=>{
            if(pick.value)assigned.add(x.index);else assigned.delete(x.index);
            target(pick.value);
          };
          info.append(pick);
        }
        target(x.item_id);
      }
      (x.invalid?skipped:x.manual?manual:main).append(line);
    }
    if(available.length!==data.rows.length)main.append(skipped);
    totals();
  }
  async function readPreview(picker,item_id){
    if(!canDiscard())return;
    const titles=['title','titles','read_titles'].includes(picker);
    alertMessage(titles?'请选择万象馆截图。正在本机逐张复读标题，批量读取可能需要几分钟…':'请选择导入来源，正在生成核准清单…');
    const data=await api('/preview',{picker,item_id});
    if(data.cancelled){alertMessage('');return}
    if(!data.rows.length)throw Error('没有可供预览的 PNG。');
    if(!snapshot||snapshot.revision!==data.revision)await load();
    if(snapshot.revision!==data.revision)throw Error('图库刚刚发生变化，请重新选择文件。');
    if(titles)referencePreview(data,picker==='read_titles');else imports(data);
  }
  async function comparePoses(data){
    if(!canDiscard())return;
    const request={token:data.token,revision:data.revision};
    const pairs=await api('/poses',request);
    screen('import');
    const panel=div('libMain'),tools=row(),grid=div('libPoseGrid');
    tools.append(title('对照同名样图 · '+pairs.rows.length+' 组'));
    button(tools,'返回普通导入',()=>{if(canDiscard())imports(data)},'','libPoseBack');
    panel.append(tools,note('左边是库内样图，右边是待导入图片。请核对形状、颜色、名称与版本，只勾选确属同一物品的图片。'));
    const skipped=data.rows.length-pairs.rows.length;
    if(skipped){
      const details=make('details','','libPoseSkipped');
      details.open=!pairs.rows.length;
      details.append(make('summary',skipped+' 张未列入对照，可返回普通导入逐项核对'));
      for(const [reason,n] of Object.entries(pairs.skipped))details.append(note(reason+' · '+n+' 张'));
      panel.append(details);
    }
    panel.append(grid);body.append(panel);
    const count=make('span','','libSummary','libPoseCount');
    count.setAttribute('aria-live','polite');
    foot(count);
    const choices=[],selected=new Set(),used=new Map(),items=new Map(snapshot.items.map(i=>[i.id,i]));
    const save=button(footer,'追加所选样图',async()=>{
      const rows=choices.filter(c=>selected.has(c.pair)).map(c=>({...c.pair,reviewed:true}));
      if(!rows.length||!confirm('已逐张核对这 '+rows.length+' 张图片？将追加到 '+new Set(rows.map(x=>x.item_id)).size+' 个已有物品，保留原样图和资料。'))return;
      await api('/poses',{...request,rows});
      dirty=false;work=null;
      await load();if(ctx)await ctx.refresh();
      catalog();alertMessage('已追加 '+rows.length+' 张样图。可在“记录与备份”撤销本次追加。');
    },'primary','libPoseSave');
    function update(){
      used.clear();
      for(const p of selected)used.set(p.item_id,(used.get(p.item_id)||0)+1);
      dirty=selected.size>0;save.disabled=!dirty;
      count.textContent='已勾选 '+selected.size+' / '+choices.length+' 张 · '+used.size+' 个物品';
      for(const choice of choices)refresh(choice);
    }
    function refresh({pair,box,label,images}){
      const left=pair.slots-(used.get(pair.item_id)||0);
      const ready=images.every(img=>img.complete&&img.naturalWidth);
      const failed=images.some(img=>img.complete&&!img.naturalWidth);
      box.disabled=!ready||(!left&&!box.checked);
      label.textContent=failed?'图片加载失败，请重新预览':!ready?'等待两张图片加载':
        box.checked?'已选，保留原图':left?'追加这张图':'该物品名额已满';
    }
    for(const pair of pairs.rows){
      const item=items.get(pair.item_id);
      const card=make('label','','libPoseCard'),pics=div('libPosePics'),action=row();
      const images=[image(sampleURL(pair.sample_id),'库内的'+item.name),
                    image('/api/library/preview/'+uri(data.token)+'/'+pair.index,'待追加的'+item.name)];
      const label=make('span'),box=checkbox('追加 '+item.name+' 第 '+(pair.index+1)+' 张',v=>{
        if(v)selected.add(pair);else selected.delete(pair);
        update();
      });
      box.disabled=true;
      const choice={pair,box,label,images};
      for(const [i,img] of images.entries()){
        const frame=div('');
        img.onload=img.onerror=()=>{
          if(!img.naturalWidth&&box.checked){box.checked=false;selected.delete(pair);update()}
          else refresh(choice);
        };
        frame.append(img,make('small',i?'待导入 · 第 '+(pair.index+1)+' 张':'库内样图'));
        pics.append(frame);
      }
      action.append(box,label);
      card.append(make('b',item.name),note([item.category,item.number,item.size,item.version].filter(Boolean).join(' · ')),pics,action);
      choices.push(choice);
      grid.append(card);
    }
    update();
  }
  function imports(data=null){
    screen('import');
    preview=data;
    const [main,aside]=split(),tools=row();
    button(tools,'选择文件夹',()=>readPreview('folder'),'primary','libPreviewFolder');
    button(tools,'选择文件',()=>readPreview('file'),'','libPreviewFile');
    if(snapshot.items.length){
      button(tools,'按文件名补标题',()=>readPreview('titles'),'','libImportTitles');
      button(tools,'按原图读标题',()=>readPreview('read_titles'),'','libReadTitles');
    }
    if(data&&snapshot.items.length)button(tools,'对照同名样图',()=>comparePoses(data),'','libComparePoses');
    main.append(tools);
    if(!data){
      empty(main,'导入参考图','支持透明 PNG、带图标的工作包和素材库备份 ZIP。预览后只收录你勾选核准的样图。');
      if(snapshot.items.length)main.append(title('补充标题截图'),note('录屏截图还没改名时，点“按原图读标题”，选择只含万象馆原图的文件夹。逐张核对后勾选。已有标准名或 names.csv 的截图用“按文件名补标题”。请选与待检索图片不同的截图。'));
      aside.append(title('准备好名称'),note('默认从 PNG 文件名读取名称草稿。文件夹可同时放入 names.csv，列名为文件名、名称、类别、编号、尺寸、学名、版本。'),title('逐项检查冲突'),note('同名异图、共图、占位名等疑点需要逐项勾选。选择“追加样图”保留不同姿态，选择“添加别名”只记录名称。'),title('完整恢复'),note('如需替换本机图库，请在“记录与备份”中恢复本机备份。'));
      return;
    }
    const grid=div('libTiles'),count=make('span','','libSummary','libPickCount');
    const entries=data.rows.map(x=>({...x,op:'new',item_id:'',checked:false}));
    const suspicious=x=>x.issues?.length>0;
    const filter=select([['all','全部 '+entries.length],['issue','有提示 '+entries.filter(suspicious).length],['ok','无提示 '+entries.filter(x=>!suspicious(x)&&!x.invalid).length]],'筛选导入图片');
    tools.append(filter);
    main.append(note('名称仅为草稿。点缩略图可修改，勾选表示已核准图片和名称。'),grid);
    foot(count);
    button(footer,'勾选可见无提示项',()=>{
      for(const x of entries)if(!x.invalid&&!x.tile.hidden&&!suspicious(x))x.checked=x.box.checked=true;
      totals();
    });
    button(footer,'清空勾选',()=>{for(const x of entries)x.checked=x.box.checked=false;totals()});
    const commit=button(footer,'核准入库',async()=>{
      const chosen=entries.filter(x=>x.checked&&!x.invalid);
      const rows=chosen.map(x=>{
        const v={index:x.index,name:x.name.trim(),op:x.op,reviewed:true};
        for(const k of ['category','latin','version','number','size'])v[k]=String(x[k]||'').trim();
        if(v.op!=='new'){
          if(!x.item_id)throw Error('请给“'+(v.name||'未命名')+'”选择对应的已有物品。');
          v.item_id=x.item_id;
        }
        if(!v.name&&v.op!=='sample')throw Error('请先填写物品名或别名。');
        if(v.op==='alias')v.alias=v.name;
        return v;
      });
      if(!rows.length||!confirm('已逐项核对这 '+rows.length+' 项？其中 '+chosen.filter(suspicious).length+' 项有提示。未勾选项不会收录。'))return;
      await api('/import',{token:data.token,revision:data.revision,rows});
      dirty=false;work=null;
      await load();if(ctx)await ctx.refresh();
      catalog();alertMessage('已核准 '+rows.length+' 项。请核对物品及有效样图数量。');
    },'primary','libCommit');
    function totals(){
      const n=entries.filter(x=>x.checked).length;
      count.textContent='已勾选 '+n+' / '+entries.length+' 项 · 未选 '+(entries.length-n)+' 项';
      commit.disabled=n===0;
      dirty=n>0||entries.some(x=>x.edited);
    }
    let current;
    function inspect(x){
      current?.tile.classList.remove('isCurrent');
      current=x;x.tile.classList.add('isCurrent');
      aside.replaceChildren();aside.scrollTop=0;
      aside.append(title('核对这张图'),image(x.img.src,x.name),note(x.issues?.join(' · ')||'请核对名称与图片。'));
      if(x.invalid)return;
      const mode=select([['new','新建物品'],['sample','追加样图'],['alias','添加别名']],'入库方式');
      mode.value=x.op;
      const target=itemPicker();target.value=x.item_id;
      aside.append(mode,target);
      function set(key,v){
        x[key]=v;x.edited=true;
        if(key==='name')x.caption.textContent=v||'待命名';
        x.checked=x.box.checked=false;
        totals();
      }
      itemFields(aside,x,set);
      const labels=[...aside.querySelectorAll('.libForm label')];
      function refreshMode(){
        target.hidden=x.op==='new';
        labels.forEach((l,i)=>l.hidden=x.op==='sample'||(i>0&&x.op==='alias'));
        labels[0].firstChild.textContent=x.op==='alias'?'新增别名':'标准名称';
        x.desc.textContent=[x.issues?.join(' · '),x.op==='new'?'新物品':mode.selectedOptions[0].text+' · '+(catalogItem(x.item_id)?.name||'未指定')].filter(Boolean).join(' / ');
      }
      mode.onchange=()=>{set('op',mode.value);refreshMode()};
      target.onchange=()=>{set('item_id',target.value);refreshMode()};
      refreshMode();
      aside.append(note('修改后需要重新勾选本图。'));
    }
    for(const x of entries){
      const tile=x.tile=div('libChoice');
      x.name=String(x.name||'');
      x.box=checkbox('核准 '+(x.name||'未命名'),checked=>{x.checked=checked;if(suspicious(x))inspect(x);totals()});
      x.box.disabled=!!x.invalid;
      const btn=button(tile,'',()=>inspect(x),'libTile');
      x.caption=make('b',x.name||'待命名');
      x.desc=make('small',x.issues?.join(' · ')||'新物品',suspicious(x)?'libWarn':'');
      x.img=image('/api/library/preview/'+uri(data.token)+'/'+x.index,x.name);
      if(!x.invalid)btn.append(x.img);
      btn.append(x.caption,x.desc);
      tile.append(x.box);grid.append(tile);
    }
    filter.onchange=()=>{
      for(const x of entries)x.tile.hidden=filter.value==='ok'?x.invalid||suspicious(x):filter.value==='issue'&&!suspicious(x);
      const first=entries.find(x=>!x.tile.hidden);
      if(first)inspect(first);else aside.replaceChildren(note('此筛选下没有图片。'));
    };
    totals();inspect(entries[0]);
  }
  function fileSaved(path,label){
    const bar=row();bar.append(note(label+'　'+path));
    button(bar,'定位文件',()=>api('/api/reveal',{path}));
    foot(bar);
  }
  function manage(){
    screen('manage');
    const [main,aside]=split(),tools=row();
    tools.append(title('图库操作记录'));
    const undo=button(tools,'撤销最近一次',async()=>{
      await change('undo',{},manage,'已撤销最近一次更改。');
    },'','libUndo');
    undo.disabled=!snapshot.can_undo;
    main.append(tools);
    for(const item of snapshot.history){
      const line=div('libHistory');
      line.append(make('b',item.action+(item.undone?' · 已撤销':'')),make('small',item.at),note(item.detail));
      main.append(line);
    }
    if(!snapshot.history.length)empty(main,'还没有图库操作','核准样图后，可在这里回看操作。');
    aside.append(title('独立备份'),note('备份图库资料和已收录的参考图。工作包和原始截图请另外保存。'));
    button(aside,'备份素材库',async()=>{
      const res=await api('/backup',{});
      footer.replaceChildren();fileSaved(res.path,'已备份');
    },'primary','libBackup');
    aside.append(title('恢复本机图库'),note('恢复会替换整个图库。若只需要部分样图或别名，请在“导入建库”中选择 ZIP 并逐项核准。'));
    button(aside,'选择备份并恢复',async()=>{
      const info=await api('/restore',{revision:snapshot.revision,preview:true});
      if(info.cancelled||!await confirmImpact(info))return;
      await api('/restore',{revision:snapshot.revision,token:info.token,impact:info.impact});
      work=null;await load();if(ctx)await ctx.refresh();manage();alertMessage('图库已恢复，请核对有效样图与旧关联。');
    },'danger','libRestore');
    aside.append(title('本次检索缓存'),note('仅清除内存中的图标特征和原图复读结果。保留图库、关联与校对内容。'));
    button(aside,'清除检索缓存',async()=>{
      await api('/clear-cache',{});
      alertMessage('检索缓存已清除，下次查找会重新计算。');
    },'','libClearCache');
  }
  const states={candidate:'可供核对',ambiguous:'多项相似',unknown:'暂无匹配',conflict:'信息冲突',poor:'图片待修',empty:'暂无参考',insufficient:'证据不足'};
  const labelFor=res=>states[res.status]||'待核实';
  async function search(rows){
    if(!rows.length)throw Error('请先处理图片或打开工作包。');
    alertMessage('正在比对 '+rows.length+' 张成品，并在本机复核万象馆原图。首次批量检索可能需要几分钟…');
    const result=await api('/search',{ids:rows.map(x=>x.id)});
    if(result.revision!==snapshot.revision)await load();
    const valid=new Map(rows.map(x=>[x.id,x.rev]));
    if(result.revision!==snapshot.revision||result.results.length!==rows.length||
       result.results.some(x=>!valid.has(x.id)||x.rev!==valid.get(x.id))){
      throw Error('校对内容或图库已变化，请关闭后重新检索。');
    }
    alertMessage('');return result;
  }
  async function decide(op,targets,values,summary){
    if(!confirm(summary))return;
    await api('/decision',{op,rows:targets.map(identify),revision:work.revision,batch_id:work.batch_id,...values});
    dirty=false;work=null;
    await ctx.refresh();
    if(op==='new'||op==='sample'){
      await load();catalog();alertMessage('已收录当前主图。其他来源页没有加入素材库。');
    }else if(op==='undo_name'||op==='name'&&targets.length>1){
      await scan();alertMessage(op==='undo_name'?'已撤销最近一次素材库命名。':'已统一命名 '+targets.length+' 条，请重新校对。');
    }else{
      closeAfterDecision();
    }
  }
  function closeAfterDecision(){
    // Closing from a completed write must not discard an unsubmitted edit.
    dialog.close();dialog.replaceChildren();ctx=work=snapshot=preview=null;
  }
  function queryAside(host,r,result){
    host.append(title('当前主图'),image(ctx.iconURL(r),ctx.title(r)),make('b',ctx.title(r)));
    if(result.original_title||result.title_source)
      host.append(note('原始标题 '+(result.original_title||'未读到')+' · 名称来源 '+(result.title_source||'未注明')));
    if('reread' in result)host.append(note('原图复读 '+(result.reread||'未读全')+(result.evidence_page?' · 采用证据 '+result.evidence_page:'')));
    host.append(note([r.kind,r.number,r.range,r.status].filter(Boolean).join(' · ')));
    if(r.latin)host.append(note(r.latin));
    const binding=result.binding||r.binding;
    if(binding){
      host.append(note((binding.stale?'关联失效，请核对':'已关联')+' · '+(binding.name||'未知物品')));
      button(host,'解除关联',()=>decide('unbind',[r],{},'解除当前物品的关联？不修改名称或图库。'),'danger','libUnbind');
    }
    host.append(note('采用名称只改当前文本。绑定只保存关联。两个操作都不会把这张图加入素材库。'));
    if(accepted(r))button(host,'将主图加入素材库',()=>newReference(r,result),'','libEnterAdd');
    else host.append(note('核对并确认这条记录后，才能将主图入库。'));
  }
  function newReference(r,result){
    if(!accepted(r))throw Error('请先核对并确认当前条目。');
    screen('match');
    const [main,aside]=split();
    aside.append(title('将要收录的主图'),image(ctx.iconURL(r),ctx.title(r)),make('b',ctx.title(r)),
      note('只保存这一张主图的独立副本。合并页、相似图和之后的精修结果都不会自动入库。'));
    const info=row();info.append(title('新建物品'));
    button(info,'返回相似图',()=>{if(canDiscard())compare(r,result)});
    main.append(info,note('请核对标准名称和字段。这里的修改只写入图库。'));
    const read=itemFields(main,{name:r.fields[0][1],category:r.kind,number:r.number,size:r.range,latin:r.latin});
    button(main,'核准并新建物品',()=>{
      const data=read();
      if(!data.name)throw Error('请填写物品的标准名称。');
      return decide('new',[r],data,'已核实图片和名称“'+data.name+'”？将作为已核准参考图参与今后的检索。');
    },'primary','libCreate');
    if(snapshot.items.length){
      main.append(title('或追加到已有物品'),note('保留原物品名称和字段。请核对外观、类别、编号与版本。'));
      const line=row(),target=itemPicker(),example=div('libExample');
      line.append(target);
      const append=button(line,'核准并追加样图',()=>{
        if(!target.value)return;
        const name=catalogItem(target.value).name;
        return decide('sample',[r],{item_id:target.value},'已确认当前主图属于“'+name+'”？只追加样图，不修改物品资料。');
      },'','libAppend');
      append.disabled=true;
      target.onchange=()=>{
        example.replaceChildren();append.disabled=!target.value;
        const item=catalogItem(target.value);if(!item)return;
        for(const s of item.samples.filter(s=>s.active).slice(0,5))example.append(image(sampleURL(s.id),item.name));
      };
      main.append(line,example);
    }
  }
  async function lookup(mode){
    const r=ctx.current();
    if(!r)throw Error('请在工作台选择一个条目。');
    work=await search([r]);
    const result=work.results[0];
    if(mode==='add')newReference(r,result);
    else compare(r,result);
  }
  function evidenceViewer(main,state,r){
    const panel=div('libEvidence');
    panel.hidden=true;main.append(panel);
    const toggle=button(state,'核对原图',async()=>{
      if(panel.hidden)await show(0);
      else{panel.hidden=true;panel.replaceChildren();toggle.textContent='核对原图'}
    },'','libEvidence');
    async function show(page){
      const data=await api('/evidence',{...identify(r),batch_id:work.batch_id,page});
      const controls=row(),f=data.fields;
      controls.append(make('b',(f['标签页']||'来源页')+' · '+data.number+' / '+data.count));
      if(data.count>1){
        button(controls,'上一页',()=>show(page-1),'','libEvidencePrev').disabled=page===0;
        button(controls,'下一页',()=>show(page+1),'','libEvidenceNext').disabled=data.number===data.count;
      }
      panel.replaceChildren(controls);
      const fields=[f['类别'],f['编号'],f['尺寸'],f.version].filter(Boolean);
      panel.append(note('原始标题 '+(f['原始标题']||'未留存')+' · 记录名称 '+(f['名称']||'未读到')+
        '（'+(f['名称来源']||'来源不详')+'）'),note(fields.join(' · ')));
      if(data.unavailable)panel.append(make('p',data.unavailable,'libWarn'));
      else{
        const src=b64=>'data:image/png;base64,'+b64;
        const crop=image(src(data.original),'来源页左上角原图');
        panel.append(crop,note((data.low_contrast?'标题区域对比度低。':'')+'仅供人工核对，不作为推荐或入库依据。'));
        if(data.enhanced){
          let enhanced=false;
          const contrast=button(controls,'增强对比度',()=>{
            enhanced=!enhanced;
            crop.src=src(enhanced?data.enhanced:data.original);
            crop.alt=enhanced?'已增强的灰度预览':'来源页左上角原图';
            contrast.textContent=enhanced?'恢复原图':'增强对比度';
          },'','libContrast');
        }
      }
      panel.hidden=false;toggle.textContent='收起原图';
    }
  }
  function compare(r,result,scanView=null){
    screen(scanView?'scan':'match');
    const [main,aside]=split(),state=row();
    state.append(title(labelFor(result)));
    if(scanView){
      const i=scanView.ids.indexOf(r.id);
      button(state,'返回本批结果',()=>drawScan(scanView.filter,r.id),'','libBackToScan');
      const move=delta=>{
        const id=scanView.ids[i+delta];
        compare(scanView.lookup.get(id),scanView.data.get(id),scanView);
      };
      button(state,'上一张',()=>move(-1),'','libPrevious').disabled=i<=0;
      state.append(make('span',(i+1)+' / '+scanView.ids.length,'libNote'));
      button(state,'下一张',()=>move(1),'','libNext').disabled=i+1>=scanView.ids.length;
    }
    main.append(state,note(result.reason));
    if(r.museum)evidenceViewer(main,state,r);
    if(result.issues?.length&&!result.issues.every(s=>result.reason.includes(s)))
      main.append(make('p',result.issues.join(' · '),'libWarn'));
    queryAside(aside,r,result);
    const hints={
      ambiguous:'先比对标题字形、编号和版本。不同物品可能共用同一张图。',
      insufficient:'请核实原始截图和标题。没有独立证据时可保留原值。',
      conflict:'请对照当前主图和来源页，检查名称、类别和尺寸是否一致。',
      unknown:'可暂存或手动命名。如果是新物品，核对后再单独入库。',
      poor:'请在校对页查看透明成品和蒙版，必要时重新抠图或补拍。'
    };
    if(hints[result.status])main.append(make('p',hints[result.status],'libHint'));
    const candidates=result.candidates||[];
    if(!candidates.length){
      empty(main,'没有可供比较的样图','可以返回工作台核对图片或手动命名。');
      if(result.status==='empty')button(main,'导入建库',()=>imports());
      button(main,'回到工作台',close);
      return;
    }
    const list=make('details','','libCandidates');
    list.open=result.status==='candidate'||result.status==='ambiguous';
    list.append(make('summary','手动对照 '+candidates.length+' 个相似项'),
      note('仅供核对。配色距离和纹理差越小越相似，轮廓重合度越大越相似。这些数字不是正确概率。'));
    const f=n=>Number.isFinite(n)?n.toFixed(3):'—';
    for(const c of candidates){
      const item=catalogItem(c.item_id);
      const box=div('libCompare'),info=div('libInfo'),actions=row();
      box.append(image(sampleURL(c.sample_id),c.name),info);
      info.append(make('b',c.name),note(detail(item||{})),
        note('配色距离 '+f(c.distance)+' · 轮廓重合 '+f(c.shape)+' · 纹理差 '+f(c.texture)));
      const prefix=result.status==='candidate'&&c===candidates[0]?'':'没有确定匹配，请再次核对。';
      button(actions,'采用名称',()=>decide('name',[r],{name:c.name,item_id:c.item_id},
        prefix+'将“'+ctx.title(r)+'”改为“'+c.name+'”？请重新校对当前记录。')).dataset.op='name';
      button(actions,'绑定物品',()=>decide('bind',[r],{item_id:c.item_id},
        prefix+'确认当前图片属于“'+c.name+'”？只保存关联，不修改名称。')).dataset.op='bind';
      button(actions,'排除此项',()=>decide('reject',[r],{item_id:c.item_id},
        '将“'+c.name+'”标记为本图的错误候选？'),'link').dataset.op='reject';
      info.append(actions);list.append(box);
    }
    main.append(list);
    foot(note('证据不足时可暂存或手动录入。未采用的候选不会进入交付文件。'));
    button(footer,'保留原值',closeAfterDecision);
  }
  async function scan(){
    const rows=ctx.items().filter(ctx.hasIcon);
    work=await search(rows);drawScan();
  }
  function drawScan(filterKey='all',focusId=null){
    screen('scan');
    const [main,aside]=split(),tools=row(),lookup=new Map(ctx.items().map(r=>[r.id,r]));
    const data=new Map(work.results.map(x=>[x.id,x]));
    const tagged=new Set(),blocks=[];
    for(const group of work.groups||[]){
      const valid=group.filter(id=>data.has(id)&&!tagged.has(id));
      if(valid.length>1){blocks.push(valid);valid.forEach(id=>tagged.add(id))}
    }
    const singles=work.results.map(x=>x.id).filter(id=>!tagged.has(id));
    if(singles.length)blocks.push(singles);
    const filters=[['all','全部成品'],['new','未关联待核'],['group','外观分组'],...Object.entries(states)];
    const match=(id,k)=>k==='all'||(k==='new'&&!lookup.get(id).binding&&data.get(id).status!=='candidate')||
      (k==='group'&&tagged.has(id))||data.get(id).status===k;
    const filter=select(filters.map(([key,label])=>[key,label+' · '+work.results.filter(x=>match(x.id,key)).length]),'按匹配结果筛选','libScanFilter');
    filter.value=filterKey;
    tools.append(filter);
    button(tools,'重新检索',()=>{if(canDiscard())return scan()});
    if(work.metrics){
      const m=work.metrics;
      const timing=make('details','','libNote','libTiming');
      timing.append(make('summary','检索用时 '+(m.elapsed_ms/1000).toFixed(2)+' 秒'),
        note('建立索引 '+m.index_ms+' ms · 主图特征 '+m.feature_ms+' ms · 原图复核 '+m.verify_ms+
          ' ms · 分组 '+m.group_ms+' ms · 复用图标特征 '+m.feature_hits+' 次，新计算 '+m.feature_misses+' 次'+
          (m.supplementary||m.supplementary_failed?' · 副图补算 '+m.supplementary+'，失败 '+m.supplementary_failed:'')));
      tools.append(timing);
    }
    const gallery=div('libGroups');main.append(tools,note('按外观分组，仅供核对。点图片看详情，逐张勾选确认是同一物品的图。'),gallery);
    const picks=new Set(),name=input('填写统一名称','','libGroupName'),count=note('');
    name.oninput=totals;
    if(snapshot.items.length&&work.results.some(pendingScan)){
      const box=div('libFocus'),actions=row();
      box.append(title('按需补库'),note('按整批未关联待核项的类别、编号和尺寸筛选。先补其他截图的标题，再看还缺哪些样图。'),actions);
      button(actions,'筛选原图标题',()=>focusedIntake('read_titles'),'','libFocusTitles');
      const photos=button(actions,'筛选同名 PNG',()=>focusedIntake('folder'),'','libFocusPhotos');
      photos.disabled=!snapshot.items.some(item=>item.title_sample);
      if(photos.disabled)photos.title='请先核准标题样本';
      aside.append(box);
    }
    aside.append(title('给所选图片命名'),count,name);
    const mass=button(aside,'应用到勾选项',()=>{
      const text=name.value.trim();
      if(!text||!picks.size)return;
      return decide('name',Array.from(picks,id=>lookup.get(id)),{name:text},
        '将勾选的 '+picks.size+' 项统一改为“'+text+'”？只改本批名称，修改后需要重新校对。');
    },'primary','libMassName');
    aside.append(note('不会自动绑定、合并或入库。重新筛选会清空勾选。'));
    button(aside,'清空勾选',()=>{picks.clear();draw()});
    button(aside,'撤销上次素材库命名',()=>{if(canDiscard())return decide('undo_name',[],{},'撤销最近一次素材库命名？之后有改动的记录不会被覆盖。')},'','libUndoName');
    function totals(){
      dirty=!!(picks.size||name.value);
      count.textContent='已勾选 '+picks.size+' 项';
      mass.disabled=!picks.size||!name.value.trim();
    }
    function draw(){
      gallery.replaceChildren();
      const view={filter:filter.value,ids:[],lookup,data};
      let focus;
      blocks.forEach((group,index)=>{
        const shown=group.filter(id=>match(id,filter.value));
        if(!shown.length)return;
        gallery.append(title((group===singles?'其他图片':'相似组 '+(index+1))+' · '+shown.length));
        const grid=div('libTiles');
        for(const id of shown){
          const tile=div('libChoice'),r=lookup.get(id),result=data.get(id);
          view.ids.push(id);
          const btn=button(tile,'',()=>{if(canDiscard())compare(r,result,view)},'libTile');
          if(id===focusId)focus=btn;
          btn.append(image(ctx.iconURL(r),ctx.title(r)),make('b',ctx.title(r)),make('small',labelFor(result)));
          if(result.status!=='candidate'){
            const why=make('small',result.reason,'libReason');why.title=result.reason;btn.append(why);
          }
          tile.append(checkbox('选择 '+ctx.title(r),checked=>{if(checked)picks.add(id);else picks.delete(id);totals()}));
          grid.append(tile);
        }
        gallery.append(grid);
      });
      totals();
      if(focus){focus.focus({preventScroll:true});focus.scrollIntoView({block:'nearest'});focusId=null}
      if(!gallery.children.length)gallery.append(note('当前筛选下没有图片。'));
    }
    filter.onchange=()=>{picks.clear();draw()};draw();
  }
  function exportView(){
    screen('delivery');
    const rows=ctx.items(),confirmed=rows.filter(accepted);
    byId('libCount').textContent='本批 '+rows.length+' 项 · 本机已确认 '+confirmed.length+' 项';
    const top=row(),kind=select([['icons','纯图标包'],['wiki','Wiki 交付包'],['work','工作包']],'导出内容','deliveryKind');
    const naming=select([['name','以已核名称命名'],['sequence','以序号命名']],'图标命名','deliveryNaming');
    const why=note(''),info=note(''),list=div('libDeliveryList'),count=make('span','','libSummary','deliveryCount');
    let checkToken='',serial=0;
    const all=button(top,'全选可交付项',()=>{for(const x of each)if(!x.box.disabled)x.box.checked=true;totals()});
    const clear=button(top,'清空选择',()=>{for(const x of each)x.box.checked=false;totals()});
    top.prepend(kind,naming);body.append(top,why,info,list);
    const each=confirmed.map(r=>{
      const tile=make('label','','libDeliveryRow');
      const box=checkbox('导出 '+ctx.title(r),totals);
      const reason=note('');
      tile.append(box,image(ctx.iconURL(r),ctx.title(r)),make('b',ctx.title(r)),reason);
      list.append(tile);
      return {r,box,reason,tile};
    });
    foot(count);
    const submit=button(footer,'导出所选',async()=>{
      const chosen=selected(),workMode=kind.value==='work';
      if(workMode){
        if(!confirm('将导出整批 '+rows.length+' 条，包含未确认记录及可能的本地路径。继续吗？'))return;
      }else if(!chosen.length||!confirm('导出所选的 '+chosen.length+' 个已确认条目？'))return;
      const result=workMode?await api('/api/bundle/export',{save:true}):
        await api('/api/delivery',{kind:kind.value,naming:naming.value,rows:chosen.map(x=>identify(x.r)),token:checkToken});
      if(result.warning)alertMessage(result.warning,true);
      const previous=body.querySelector('.libSaved');previous?.remove();
      const saved=row();saved.classList.add('libSaved');saved.append(note('已保存 '+(workMode?rows.length:result.count)+' 项　'+result.path));
      button(saved,'定位文件',()=>api('/api/reveal',{path:result.path}));
      body.insertBefore(saved,top);body.scrollTop=0;
    },'primary','deliverySubmit');
    function selected(){return each.filter(x=>x.box.checked&&!x.box.disabled)}
    function totals(){
      const workMode=kind.value==='work';
      const n=workMode?rows.length:selected().length;
      const names=selected().map(x=>ctx.title(x.r).trim().toLowerCase());
      const repeated=names.length-new Set(names).size;
      count.textContent=workMode?'导出本批所有记录':'已选 '+n+' 项'+
        (naming.value==='name'?' · '+(repeated?repeated+' 项重名，将自动编号':'同名文件会自动编号'):' · 使用中性序号');
      submit.textContent=workMode?'导出工作包':'导出所选 · '+n;
      submit.disabled=n===0;clear.disabled=n===0;
    }
    async function draw(){
      const stamp=++serial;
      const workMode=kind.value==='work',wiki=kind.value==='wiki';
      naming.hidden=kind.value!=='icons';
      if(wiki)naming.value='name';
      all.hidden=clear.hidden=list.hidden=workMode;
      why.textContent=workMode?'整批校对进度，含未确认条目和引用的图标。请另行保存原图和素材库，分享前检查本地路径。':
        wiki?'已核准的 PNG、Excel 资料表和 JSON 清单。缺失的必填字段请先在校对页补齐。':
        '导出透明 PNG 和 JSON 清单。名称尚未核实的图标可改用序号。';
      all.disabled=true;
      for(const {box,tile,reason} of each){
        box.checked=false;box.disabled=true;reason.textContent='正在复核成品…';tile.classList.add('libBlocked');
      }
      totals();
      if(!workMode&&each.length){
        info.textContent='正在核对确认修订、图片和字段…';
        try{
          const report=await api('/api/delivery',{preview:true,kind:kind.value,naming:naming.value,rows:each.map(x=>identify(x.r))});
          if(serial!==stamp||!list.isConnected)return;
          checkToken=report.token;
          const by=new Map(report.items.map(r=>[r.id,r]));
          for(const {r,box,tile,reason} of each){
            const result=by.get(r.id);
            box.disabled=!result?.ready;
            reason.textContent=result?.note||'未核实';
            tile.classList.toggle('libBlocked',box.disabled);
          }
          if(wiki)why.textContent+=' 参考模板 '+report.template+'，请按网页核实选项。';
        }catch(e){if(serial===stamp&&list.isConnected)info.textContent=e.message;return}
      }
      const ready=each.filter(x=>!x.box.disabled).length;
      all.disabled=!ready;
      info.textContent=workMode?'':!confirmed.length?'没有本机已确认的条目。请先确认成品。':'可选 '+ready+' 项 · 待补全 '+(each.length-ready)+' 项。切换格式或命名方式会清空选择。';
      totals();
    }
    naming.onchange=kind.onchange=draw;draw();
  }
  window.cutoutLibrary={open};
  if(!document.body.classList.contains('proof'))byId('libraryBtn').onclick=()=>open('catalog');
})();
