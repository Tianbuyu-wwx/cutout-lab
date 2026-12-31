// One workspace owns both layouts. Only accepted, current revisions may be copied.
(() => {
  'use strict';
  const ACCEPTED='已确认';
  const pick=new Map(), copied=new Set(), scroll={desk:0,grid:0};
  const board=$('copyDesk'), records=$('records'), fields=$('fields');
  let items=[], current=null, visible=[], layout='desk', kind='icon', page=0, base=0;
  let draft={}, busy=false, latest='', timer, advanced=false, lastAction=0;
  function readProgress(){
    try {
      const cache=JSON.parse(localStorage.getItem('localCopiedFields')||'[]');
      if(Array.isArray(cache))cache.slice(-3000).forEach(x=>{if(typeof x==='string')copied.add(x)});
    }catch{}
  }
  readProgress();
  const node=(tag,text='',cls='')=>{
    const e=document.createElement(tag);e.textContent=text;e.className=cls;return e;
  };
  function button(parent,label,fn,cls=''){
    const b=node('button',label,cls);
    b.type='button';
    b.onclick=()=>perform(()=>fn(b));
    parent.append(b);
    return b;
  }
  function message(text,problem=false){
    const host=board.open?$('copyMessage'):$('feedback');
    if(!host)return;
    host.hidden=!text;
    host.querySelector('span').textContent=text;
    host.classList.toggle('problem',problem);
    clearTimeout(timer);
    if(!problem)timer=setTimeout(()=>host.hidden=true,3200);
  }
  $('feedback').querySelector('button').onclick=()=>$('feedback').hidden=true;
  new MutationObserver(()=>{
    if(!advanced && $('status').textContent && !$('status').textContent.startsWith('加载'))
      message($('status').textContent,$('status').classList.contains('bad'));
  }).observe($('status'),{childList:true});
  const clock=reviewClock();
  window.beginReviewWait=clock.pending;
  observeReview(clock);
  async function call(path,body){
    const finish=clock.pending();
    const saving=body&&['/api/review/item','/api/review/workspace','/api/review/confirm','/api/review/name-check'].includes(path);
    const controller=saving?new AbortController():null;
    const deadline=saving?setTimeout(()=>controller.abort(),15000):null;
    try{
      return await request(path,body,controller?.signal);
    }catch(error){
      if(controller?.signal.aborted)throw Error('本地服务响应超时，操作结果待核实。请保留当前输入，重试或重新打开核对。');
      throw error;
    }finally{clearTimeout(deadline);finish()}
  }
  async function request(path,body,signal){
    const resp=await fetch(path,body?{signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{cache:'no-store'});
    let data;
    try{data=await resp.json()}catch{throw Error('本地服务未返回有效结果，请检查磁盘空间或重试。')}
    if(!resp.ok || data.error && !data.rev) throw Error(data.error||'请求失败，请重试');
    return data;
  }
  async function perform(fn){
    if(busy)return;
    busy=true;
    $('feedback').hidden=true;
    $('bench').setAttribute('aria-busy','true');
    try{await fn()}catch(error){message(error.message||'操作失败，请重试',true)}
    finally{busy=false;$('bench').removeAttribute('aria-busy')}
  }
  const title=r=>r.fields[0][1]||'待命名';
  const iconURL=r=>'/api/proof/icon/'+encodeURIComponent(r.id)+'?v='+r.rev;
  const rawURL=(r,i)=>'/api/review/'+encodeURIComponent(r.id)+'/page/'+i;
  const identity=r=>({id:r.id,rev:r.rev,batch:r.batch});
  const tools=ReviewTools({clock,call,identity,message,current:()=>current,changes:()=>draft,
    items:()=>items,refresh,updateName:r=>{replace(r);paint(false,true)},apply:(k,v)=>{
      const input=fields.querySelector('[data-field="'+CSS.escape(k)+'"]');
      if(!input)throw Error('当前页没有此字段');
      input.value=v;input.dispatchEvent(new Event('input'));
      if(current.conflicts.includes(k)&&v.trim()){
        draft[k]=v;tools.schedule(current);updateDraft();
      }
      input.focus();
    }});
  const dirty=()=>Object.keys(draft).length>0;
  const issues=r=>r.flags.length>0||r.missing.length>0||r.status==='需重核'||!!r.binding?.stale||
      r.conflicts.length>0||r.has_draft||r.held;
  const chosen=r=>pick.get(r.id)===r.rev;
  const completed=()=>items.filter(x=>x.status===ACCEPTED);
  const textFields=r=>r.fields.filter(x=>x[0]!=='图片');
  const hasIcon=r=>!r.flags.some(f=>['无图标','图标不可读'].includes(f));
  function photo(r){
    if(!hasIcon(r))return node('span','待补图','noImage');
    const image=node('img');image.loading='lazy';image.alt=title(r);image.src=iconURL(r);return image;
  }
  const matches={
    all:()=>true,
    issues:r=>issues(r)&&r.status!==ACCEPTED,
    pending:r=>r.status!==ACCEPTED,
    confirmed:r=>r.status===ACCEPTED,
    missing:r=>r.missing.length>0
  };
  const shortcuts=[...$('quickFilters').children];
  let filterMode='all';
  let guide=null,bookmark=Promise.resolve(),lastBookmark='',lastGuideMark=0;
  function guideRows(){
    return ReviewGuide.plan(items).rows[guide.group].filter(r=>!guide.skipped.has(r.id));
  }
  function remember(r){
    const ref={...identity(r),op:'guide',group:guide.group};
    const key=JSON.stringify(ref);
    if(key===lastBookmark)return;
    lastBookmark=key;
    // Coalesce fast arrow-key navigation. A bookmark never grants permission
    // to save, restore a draft or confirm a row.
    bookmark=bookmark.then(async()=>{
      if(lastBookmark!==key)return;
      try{await call('/api/review/workspace',ref)}
      catch(e){
        if(lastBookmark!==key)return;
        lastBookmark='';
        message('未能记住审核位置 · '+e.message,true);
      }
    });
  }
  function leaveGuide(){
    if(!guide)return;
    layout=guide.layout;kind=guide.kind;guide=null;
    $('bench').classList.remove('guiding');
    $('guideBar').hidden=true;
    page=0;
  }
  function startGuide(group,resume){
    const first=resume||ReviewGuide.plan(items).rows[group][0];
    if(!first)throw Error('本组已变化，请重新打开审核中心。');
    leaveGuide();
    guide={group,skipped:new Set(),layout,kind,batch:first.batch};
    $('bench').classList.add('guiding');
    $('guideBar').hidden=false;
    layout='desk';kind=group==='photo'?'pair':'icon';
    current=first;page=0;records.scrollTop=0;
    paint(true);
  }
  function showGuide(feedback){
    if(!items.length||document.querySelector('.guidePanel[open]'))return;
    ReviewGuide.panel(items,{start:startGuide,feedback,names:rows=>{
      leaveGuide();paint(true);
      tools.checkNames(rows.slice(),()=>perform(async()=>{await refresh();showGuide()}));
    }});
  }
  function guideStep(){
    $('guideOpen').disabled=!items.length;
    $('guideOpen').textContent='审核中心'+(!guide&&items.some(r=>r.guide_group)&&ReviewGuide.plan(items).resume?' · 继续':'');
    if(!guide||!current)return;
    remember(current);
    const reason=guide.group==='priority'?ReviewGuide.reasons(current)[0]:guide.group;
    const info=ReviewGuide.meta[reason]||ReviewGuide.meta[guide.group];
    $('guideStep').textContent=info.label+' · '+(visible.indexOf(current)+1)+' / '+visible.length;
    $('guideHint').textContent=info.hint;
    const key=reason==='evidence'?'名称':['article','tail'].includes(reason)?'科普':current.conflicts[0]||current.row_warnings?.[0]||
      (['names','identity'].includes(reason)?'名称':'');
    const action=$('guideAction');
    action.onkeydown=e=>{if(e.repeat&&['Enter',' '].includes(e.key))e.preventDefault()};
    const label=reason==='sample'?'已抽查并继续':reason==='draft'?'查看草稿':
      reason==='held'?'取消暂存':reason==='photo'?'放大检查':key&&rowHasField(current,key)?'对照'+key:'';
    action.hidden=!label;action.textContent=label;
    const row=current;
    action.onclick=event=>perform(async()=>{
      if(event.detail>1||Date.now()-lastGuideMark<420)return;
      if(row!==current||!guide)return;
      if(reason==='photo')return preview();
      if(dirty())throw Error('请先保存本条修改，再继续。');
      if(reason==='draft')return tools.recover(row);
      if(reason==='held'||reason==='sample'){
        lastGuideMark=Date.now();
        if(reason==='sample'&&guide.group==='priority'){
          const next=visible[visible.indexOf(row)+1];
          if(next)current=next;
          try{await tools.mark(row,'sampled')}catch(e){current=row;throw e}
        }else await tools.mark(row,reason==='held'?'held':'sampled');
        return;
      }
      if(key&&$('edit-'+key))tools.inspect(row,key,$('edit-'+key));
    });
  }
  function rowHasField(r,key){
    return r.fields.some(pair=>pair[0]===key)||(r.museum&&['编号','尺寸'].includes(key));
  }
  function filtered(){
    if(guide)return guideRows();
    const term=$('search').value.trim().toLowerCase();
    const mode=filterMode;
    const subset=tools.filter(term?items.filter(r=>[title(r),...r.pages].some(s=>String(s).toLowerCase().includes(term))):items);
    for(const button of shortcuts){
      const key=button.dataset.filter;
      button.setAttribute('aria-pressed',String(key===mode));
      button.querySelector('span').textContent=subset.filter(matches[key]).length;
    }
    return subset.filter(matches[mode]);
  }
  function syncCounts(){
    guideStep();
    const n=completed().length;
    const legacy=items.filter(x=>x.legacy).length;
    const checking=$('riskFilter').value==='旧版疑似误填';
    $('legacyFilter').hidden=!legacy&&!checking;
    $('legacyFilter').textContent=checking?'返回全部 · 仍有 '+legacy+' 条疑似误填':'查看旧版疑似误填 · '+legacy+' 条';
    $('legacyFilter').setAttribute('aria-pressed',String(checking));
    $('reviewProgress').textContent='已确认 '+n+' / '+items.length;
    $('reviewMeter').max=items.length||1;
    $('reviewMeter').value=n;
    records.setAttribute('aria-label','条目队列，共 '+visible.length+' 条');
    const hidden=pick.size-visible.filter(chosen).length;
    $('gridHelp').textContent=pick.size?'已选 '+pick.size+' 条'+(hidden?' · 筛选外 '+hidden+' 条':''):'方向键切换　空格预览';
    $('readyCount').textContent=n;
    $('reviewBtn').disabled=!n;
    $('batchConfirm').disabled=hidden===pick.size;
    $('batchConfirm').textContent='确认可见已选 · '+(pick.size-hidden);
    $('clearPick').disabled=!pick.size;
    $('selectSafe').disabled=!visible.some(x=>!issues(x)&&x.status==='待校对');
  }
  let rendered=[];
  function drawQueue(focus=false){
    // Preserve the gallery's decoded images and focus during ordinary navigation.
    const inPlace=visible.length>0&&visible.length===rendered.length&&visible.every((r,i)=>r.id===rendered[i].row.id);
    const top=records.scrollTop;
    const frag=document.createDocumentFragment();
    if(!inPlace)rendered=[];
    let active;
    for(const [index,r] of visible.entries()){
      const old=rendered[index];
      if(old&&old.row===r&&old.status===r.status){
        const selected=r===current;
        if(selected)active=old.el;
        if(selected!==old.el.classList.contains('current')){
          old.el.classList.toggle('current',selected);
          old.btn.setAttribute('aria-pressed',String(selected));
        }
        if(old.box&&old.box.checked!==chosen(r))old.box.checked=chosen(r);
        continue;
      }
      const row=node('div','','record');row.dataset.id=r.id;
      if(current===r){row.classList.add('current');active=row}
      const btn=button(row,'',()=>select(r),'openRecord');
      btn.setAttribute('aria-pressed',String(current===r));
      const meta=node('span','','recordMeta');
      const ok=r.status===ACCEPTED;
      const status=r.has_draft?'草稿待恢复':r.held?'已暂存':ok?'✓ 已确认':r.status==='需重核'?'需重核':r.error?'抠图失败':r.flags[0]||r.missing[0]||'待校对';
      meta.append(node('b',title(r)),node('small',status,ok?'good':issues(r)?'attention':''));
      btn.title=title(r)+' · '+status;
      btn.append(photo(r),meta);
      if(!ok){
        const box=node('input');box.type='checkbox';box.checked=chosen(r);
        box.setAttribute('aria-label','选择 '+title(r));
        box.onchange=()=>{
          if(busy){box.checked=chosen(r);return}
          if(box.checked)pick.set(r.id,r.rev);else pick.delete(r.id);
          syncCounts();
        };
        row.append(box);
      }
      row.dataset.state=ok?'done':issues(r)?'issue':'pending';
      btn.ondblclick=()=>{if(layout==='grid'&&current===r&&!busy)preview()};
      rendered[index]={row:r,status:r.status,el:row,btn,box:row.querySelector('input')};
      if(old)old.el.replaceWith(row);else frag.append(row);
    }
    if(!visible.length){
      const empty=node('div',items.length?'没有匹配的条目':'还没有校对记录','emptyList');
      if(items.length)button(empty,'显示全部',()=>{resetFilter();paint(true)});
      frag.append(empty);
    }
    if(!inPlace)records.replaceChildren(frag);
    records.scrollTop=top;
    if(focus && active) active.scrollIntoView({block:'nearest'});
    syncCounts();
  }
  function resetFilter(){
    leaveGuide();
    filterMode='all';$('riskFilter').value='全部风险';$('search').value='';visible=filtered();
    if(!visible.includes(current))current=visible[0]||null;
  }
  function updateDraft(){
    $('saveItem').disabled=!dirty();
    $('draft').textContent=dirty()?'有未保存修改':'';
    $('entryState').textContent=dirty()?'待保存':current?.status||'';
    $('entryState').classList.toggle('good',!dirty()&&current?.status===ACCEPTED);
    const done=current?.status===ACCEPTED&&!dirty();
    $('accept').lastChild.textContent=done?'撤回本条确认':'核对并到下一条';
    $('accept').classList.toggle('primary',!done);
    $('accept').toggleAttribute('data-revoke',done);
  }
  function editField(key,value){
    const label=node('div','','fieldLine');
    const flagged=current.legacy?.fields.includes(key);
    if(flagged)label.classList.add('legacyValue');
    const caption=node('label',flagged?key+' · 疑似误填':key);
    const header=node('div','','fieldHeading');header.append(caption);label.append(header);
    caption.htmlFor='edit-'+key;
    if(key!=='类别'){
      const r=current;
      const sourceLabel=key==='科普'&&r.row_warnings?.includes(key)?'核对末行':key==='科普'&&r.body_reviewed?'核对拼接':key==='科普'&&r.museum?'原文与补页':r.conflicts.includes(key)?'对照冲突':
        r.row_warnings?.includes(key)?'核对整行':'看原文';
      const check=button(header,sourceLabel,()=>tools.inspect(r,key,el),'fieldSource');
      check.dataset.source=key;check.setAttribute('aria-label','查看'+key+'原文');
    }
    const long=['描述','科普','简介','效果','首次获得文案','获得途径'].includes(key);
    const el=node(key==='类别'?'select':long?'textarea':'input');
    if(key==='类别'){
      for(const k of ['','鱼','昆虫','海岸生物'])el.add(new Option(k||'请选择类别',k));
    }else if(long)el.rows=key==='科普'?5:3;
    else el.type='text';
    el.id=caption.htmlFor;el.value=draft[key]??value;el.dataset.field=key;
    el.placeholder='未填写';el.autocomplete='off';
    el.oninput=()=>{
      if(el.value===value)delete draft[key];else draft[key]=el.value;
      tools.schedule(current);
      updateDraft();
    };
    label.append(el);fields.append(label);
  }
  function legacyNote(r){
    const note=node('div','请先看原图，再用基础信息页补齐。疑似误填的值已暂停复制和 Wiki 交付。','legacyNote');
    const actions=node('div','','entryActions');
    for(const p of r.legacy.pages){
      const title='第 '+(p.page+1)+' 页 · '+p.kind;
      if(!p.digest){actions.append(node('small',title+'（缺原图摘要）'));continue}
      const query=new URLSearchParams({legacy:'1',batch:r.batch,digest:p.digest});
      button(actions,title,()=>openImg(rawURL(r,p.page)+'?'+query),'legacyPage');
    }
    if(r.legacy.clearable.length&&!r.has_draft){
      button(actions,'清空疑似误填…',()=>{
        const keys=r.legacy.clearable.filter(k=>!Object.hasOwn(draft,k));
        if(!keys.length)throw Error('这些字段已有修改，请逐项核对。');
        const inputs=keys.map(k=>document.getElementById('edit-'+k));
        const preview=inputs.map(el=>el.dataset.field+'　'+el.value).join('\n');
        if(!confirm('仅清空下列字段？\n'+preview+'\n\n先放入草稿。切换条目会保存修改，保存前可用“重新载入”放弃。'))return;
        for(const input of inputs){
          input.value='';
          input.dispatchEvent(new Event('input'));
        }
        message('已清空 '+keys.length+' 项，请对照基础信息补齐。');
      }).id='clearLegacy';
    }
    note.append(actions);fields.append(note);
  }
  function drawFields(preserve){
    const top=fields.scrollTop;
    fields.replaceChildren();
    const r=current;
    if(!r)return;
    $('entryName').textContent=title(r);$('entryName').title=title(r);
    const hints=[...r.flags,...r.missing,r.error,r.source_reviewed&&r.status!==ACCEPTED?'来源已核，请在本机复核':''].filter(Boolean).join(' · ');
    $('issueText').hidden=!hints;
    $('issueText').textContent=hints;$('issueText').title=hints;
    const data=textFields(r);
    if(r.legacy)legacyNote(r);
    if(r.collection){
      const privateNote=node('div','','entryActions');
      privateNote.append(node('small','仅供本机核对。个人纪录未填入通用资料，请另选基础或科普页。','attention'));
      button(privateNote,'查看收藏栏原图',()=>openImg(rawURL(r,0)+'?collection=1')).id='viewCollection';
      fields.append(privateNote);
    }
    if(r.has_draft&&!dirty())button(fields,'查看未保存草稿',()=>tools.recover(r),'recoverDraft');
    editField(...data[0]);
    const lookup=node('div','','libraryActions');
    const match=button(lookup,'查相似图',()=>openLibrary('match'));
    match.id='libraryMatch';
    match.disabled=!!r.legacy||r.collection||(!hasIcon(r)&&!r.binding);
    const add=button(lookup,'加入素材库',()=>openLibrary('add'));
    add.id='libraryAdd';
    add.disabled=!!r.legacy||r.collection||r.status!==ACCEPTED||!hasIcon(r);
    add.title=add.disabled?'请先核对并确认当前条目':'选择当前成品作为参考图';
    if(r.binding)lookup.append(node('small',(r.binding.stale?'关联需复核 · ':'已关联 · ')+(r.binding.name||'物品已更改'),r.binding.stale?'attention':'good'));
    fields.append(lookup);
    if(r.museum){
      editField('类别',r.kind);
      editField('编号',r.number);
      editField('尺寸',r.range);
    }
    for(const pair of data.slice(1))editField(...pair);
    const other=node('div','','entryActions');
    button(other,r.held?'取消暂存':'暂存本条',()=>afterSave(()=>tools.mark(current,'held')));
    button(other,r.sampled?'撤销抽查标记':'标为已抽查',()=>afterSave(()=>tools.mark(current,'sampled')));
    if(layout==='grid'){
      $('entryPreview').replaceChildren(photo(r));
      $('entryPreview').disabled=!hasIcon(r);
      $('gridRaw').disabled=!r.pages.length;
    }else $('entryPreview').replaceChildren();
    button(other,'重跑此图',()=>afterSave(()=>openPick(r.id)));
    if(layout==='grid')button(other,'蒙版笔',()=>afterSave(()=>editMask(current)));
    if(r.pages.length>1&&r.museum)button(other,'拆开错配页',async()=>{
      if(!confirm('按原始截图拆分，已修改的内容保留在主条目。继续吗？'))return;
      await save();await call('/api/review/split',identity(current));await refresh();
    });
    button(other,'从列表移除',async()=>{
      if(!confirm('将当前记录从本批列表移除？源图会保留。'))return;
      await save();await call('/api/proof/delete',{id:r.id});await refresh();
    },'danger');
    fields.append(other);
    fields.scrollTop=preserve?top:0;
    updateDraft();
  }
  async function locateOriginals(){
    const status=(text,problem=false)=>{
      if(!advanced)return message(text,problem);
      $('status').textContent=text;
      $('status').className='status '+(problem?'bad':'ok');
    };
    try{
      if(advanced){
        await Promise.all(window.saveQueue);
        if([...window.unsavedReview].some(e=>e.isConnected))throw Error('请先保存逐行校对的修改，再找回原图。');
      }
      const {path}=await call('/api/pickfolder',{});
      if(!path)return;
      status('正在核对文件内容…');
      const {matched}=await call('/api/proof/locate',{folder:path});
      if(!matched)return status('没有找到内容一致的原图。请选择原始截图所在的文件夹。',true);
      if(advanced){
        const previous=OFF;
        OFF=0;await load(false);
        while(OFF<previous&&OFF<TOTAL){
          const n=OFF;await load(true);if(OFF===n)break;
        }
      }else switchImage();
      status('已匹配 '+matched+' 张原图，仅本次运行有效。');
    }catch(e){status(e.message||'查找原图失败，请重试。',true)}
  }
  $('locateOriginals').onclick=()=>perform(locateOriginals);
  function switchImage(){
    const r=current, host=$('canvasArea');
    host.replaceChildren();$('imageMeta').textContent='';
    if(!r||layout==='grid')return;
    host.dataset.base=base;
    host.classList.toggle('pairView',kind==='pair');
    $('pages').replaceChildren(...r.pages.map((_,i)=>new Option('原图 '+(i+1),i)));
    $('pages').value=String(page);
    $('pages').hidden=r.pages.length<2;
    $('enlarge').disabled=false;
    for(const b of $('imageMode').children)b.setAttribute('aria-pressed',String(kind===b.dataset.kind));
    if(kind!=='raw'&&!hasIcon(r)){
      const empty=node('div',r.error||'尚无可用成品，可查看原图或重新抠图。','emptyList');
      button(empty,'单独重跑此图',()=>afterSave(()=>openPick(r.id)));
      host.append(empty);$('enlarge').disabled=true;return;
    }
    for(const mode of kind==='pair'?['icon','mask']:[kind]){
      const label={raw:'原图',icon:'透明成品',mask:'蒙版'}[mode];
      const holder=node('button','','picture');
      const im=node('img');im.alt=label;im.draggable=false;
      holder.setAttribute('aria-label','放大'+label);
      im.onload=()=>{
        if(!host.contains(holder))return;
        if(mode!=='mask'||kind!=='pair')$('imageMeta').textContent=im.naturalWidth+' × '+im.naturalHeight;
      };
      im.onerror=()=>{
        if(!host.contains(holder))return;
        const msg=node('div',mode==='raw'?'原图已移动、内容有变或无法读取。':'图片无法读取，请重跑此图。','emptyList');
        if(mode==='raw'){
          msg.classList.add('missingOriginal');
          msg.append(node('small','只匹配内容相同的截图。没有摘要的旧记录请恢复原路径。'));
          button(msg,'从文件夹找回原图',locateOriginals,'primary');
        }else button(msg,'重新抠图',()=>afterSave(()=>openPick(r.id)));
        holder.replaceWith(msg);$('enlarge').disabled=true;
      };
      im.src=mode==='raw'?rawURL(r,page)+'?full=1':iconURL(r)+(mode==='mask'?'&alpha=1':'');
      holder.onclick=()=>mode==='raw'?openImg(im.src):openProofImg(r.id,mode==='mask');
      holder.append(im);
      if(kind==='pair'){
        holder.append(node('span',label));
        holder.onpointermove=e=>{
          const rect=holder.getBoundingClientRect();
          for(const target of host.querySelectorAll('img')){
            target.style.transformOrigin=((e.clientX-rect.left)*100/rect.width)+'% '+((e.clientY-rect.top)*100/rect.height)+'%';
            target.style.transform='scale(3)';
          }
        };
        holder.onpointerleave=()=>host.querySelectorAll('img').forEach(x=>x.style.transform='');
      }
      host.append(holder);
    }
  }
  function paint(focus=false,preserve=false){
    if(guide&&guide.batch!==items[0]?.batch)leaveGuide();
    visible=filtered();
    if(guide&&!visible.length){
      const skipped=guide.skipped.size;
      leaveGuide();
      visible=filtered();
      showGuide(skipped?'本轮跳过 '+skipped+' 条，仍保留在原组。':'本组已处理完，可以选择下一组。');
    }
    if(!visible.includes(current)){current=visible[0]||null;page=0}
    $('bench').dataset.layout=layout;
    $('bench').classList.toggle('unavailable',!current);
    $('deskView').setAttribute('aria-pressed',String(layout==='desk'));
    $('gridView').setAttribute('aria-pressed',String(layout==='grid'));
    for(const key of ['detail','maxBtn','exportBtn','deliveryBtn'])$(key).disabled=!items.length;
    const i=visible.indexOf(current);
    $('counter').textContent=(i+1)+' / '+visible.length;
    $('previous').disabled=i<=0;$('next').disabled=i<0||i>=visible.length-1;
    $('accept').disabled=!current;
    drawQueue(focus);drawFields(preserve);switchImage();
  }
  function replace(r){
    const pos=items.findIndex(old=>old.id===r.id);
    if(pos<0)throw Error('批次已变化，请重新打开。');
    if(!chosen(r)||r.status===ACCEPTED)pick.delete(r.id);
    items[pos]=r;
    if(current?.id===r.id)current=r;
  }
  async function save(){
    if(!dirty())return;
    const changes={...draft};
    fields.inert=true;
    try{
      await tools.flush(current);
      const updated=await call('/api/review/item',{...identity(current),fields:changes});
      await tools.clean(updated);
      if(updated.rev===current.rev)updated.audit_selected=current.audit_selected;
      replace(updated);draft={};
      updateDraft();syncCounts();
    }catch(error){
      fields.inert=false;
      const target=Array.from(fields.querySelectorAll('[data-field]')).find(el=>Object.hasOwn(changes,el.dataset.field));
      target?.focus();
      throw error;
    }finally{fields.inert=false}
  }
  async function afterSave(fn){
    const changed=dirty();await save();
    if(changed)paint(false,true);
    return fn();
  }
  async function select(r){
    if(!r||r===current)return;
    await save();
    current=r;page=0;paint(true);
  }
  function setLayout(mode){
    if(layout===mode)return;
    scroll[layout]=records.scrollTop;
    layout=mode;
    paint(false,true);records.scrollTop=scroll[layout];
    records.querySelector('.current')?.scrollIntoView({block:'nearest'});
  }
  async function refresh(){
    await save();
    const data=await call('/api/review');
    const prev=current?.id;
    items=data;
    const map=new Map(items.map(r=>[r.id,r]));
    for(const [id,revision] of pick)if(map.get(id)?.rev!==revision||map.get(id).status===ACCEPTED)pick.delete(id);
    current=map.get(prev)||null;
    if(!current||page>=current.pages.length)page=0;
    paint(true,true);
  }
  async function confirmRows(rows,bulk=false){
    const versions=Object.fromEntries(rows.map(r=>[r.id,r.rev]));
    const res=await call('/api/review/confirm',{versions,batch:rows[0].batch,bulk});
    if(res.undo)tools.canUndo(res.undo,rows[0].batch);
    if(res.accepted!==rows.length)throw Error('确认条数有变化，请刷新后核对。');
    for(const r of rows){r.status=ACCEPTED;pick.delete(r.id)}
    latest=rows[0].id;
  }
  async function revoke(r){
    await call('/api/review/unconfirm',identity(r));
    r.status='待校对';if(latest===r.id)latest='';
    if(board.open)board.close();
    paint(true,true);message('已撤回 '+title(r)+' 的确认');
  }
  async function accept(){
    if(!current||Date.now()-lastAction<430)return;
    lastAction=Date.now();
    if(current.status===ACCEPTED&&!dirty())return revoke(current);
    const i=visible.indexOf(current);
    const after=visible[i+1];
    await save();
    const record=current;
    fields.inert=true;
    try{await confirmRows([record])}
    catch(error){paint(false,true);throw error}
    finally{fields.inert=false}
    if(after){current=after;page=0}
    else if(!filtered().includes(record)){current=filtered().at(-1)||null;page=0}
    paint(true);
    message('已确认 '+title(record)+' · '+(after?'可从复制面板取用':'已到末条，已确认 '+completed().length+' / '+items.length));
  }

  async function copy(value){
    if(navigator.clipboard?.writeText){
      try{await navigator.clipboard.writeText(value);return}catch{}
    }
    const box=node('textarea');box.value=value;board.append(box);box.select();
    let ok=false;
    try{ok=document.execCommand('copy')}finally{box.remove()}
    if(!ok)throw Error('复制失败，请选中文字后按 Ctrl+C。');
  }
  async function ensureCurrent(r){
    const live=await call('/api/review/item',identity(r));
    if(live.status!==ACCEPTED || live.batch!==r.batch || live.id!==r.id || live.rev!==r.rev)
      throw Error('确认已撤回或当前批次已变化，请重新核对。');
    return live;
  }
  let releasePreview=()=>{}, textOnly=false;
  board.addEventListener('close',()=>{if(!board.open)releasePreview()});
  const orderStore={
    getItem:k=>localStorage.getItem(k),
    setItem:(k,v)=>localStorage.setItem(k,v)
  };
  async function copyImage(r){
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),15000);
    try{
      const reply=await fetch('/api/review/copy-image',{method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(identity(r)),cache:'no-store'});
      if(!reply.ok)throw Error((await reply.json()).error||'成品不可用，请重新核对');
      const blob=await reply.blob();
      if(blob.type!=='image/png')throw Error('成品格式错误');
      return blob;
    }catch(error){
      if(controller.signal.aborted)throw Error('成品核验超时，请稍后重试');
      throw error;
    }finally{clearTimeout(timer)}
  }
  function panel(r){
    const ready=completed(), i=ready.indexOf(r);
    if(i<0)throw Error('请先确认一条记录');
    releasePreview();
    board.replaceChildren();
    const bar=node('div','','copyBar'), picker=node('select');
    picker.setAttribute('aria-label','切换已确认条目');
    ready.forEach((entry,n)=>picker.add(new Option((n+1)+' · '+title(entry),n)));
    picker.value=String(i);
    picker.onchange=()=>{
      if(busy){picker.value=String(i);return}
      panel(ready[Number(picker.value)]);
    };
    bar.append(node('strong','复制面板'),picker,node('span',(i+1)+' / '+ready.length));
    button(bar,'上一条',()=>panel(ready[i-1])).disabled=i===0;
    button(bar,'下一条',()=>panel(ready[i+1])).disabled=i===ready.length-1;
    button(bar,'返回校对',()=>board.close(),'primary');
    const warning=node('div','','notice');warning.id='copyMessage';warning.hidden=true;
    warning.append(node('span'));
    const section=node('section'),left=node('div','','copyAside'),right=node('div','','copyFields');
    section.append(left,right);board.append(bar,warning,section);
    const original=node('img');
    original.alt='正在核验成品…';
    const open=()=>board.open&&left.isConnected;
    let imageURL='',disposed=false;
    const sizeObserver=new ResizeObserver(()=>requestAnimationFrame(revealNext));
    sizeObserver.observe(board);
    releasePreview=()=>{
      disposed=true;
      sizeObserver.disconnect();
      if(imageURL)URL.revokeObjectURL(imageURL);
    };
    copyImage(r).then(blob=>{
      if(!open()||disposed)return;
      original.alt=title(r);
      imageURL=URL.createObjectURL(blob);
      original.src=imageURL;
    }).catch(error=>{
      if(open()&&!disposed){original.alt='成品不可用';message(error.message,true)}
    });
    left.append(original,node('h2',title(r)),node('p','复制记录只保存在本机。'));
    left.append(node('p',[...r.flags,...r.missing].join(' · '),'attention'));
    const actions=node('div','','entryActions');
    r.pages.forEach((_,k)=>button(actions,'原图 '+(k+1),()=>{
      const img=node('img');img.src=rawURL(r,k);img.alt='原图不可用';
      img.onerror=()=>message('原图不可用，请检查源文件路径。',true);
      img.onclick=()=>img.replaceWith(original);
      left.querySelector('img')?.replaceWith(img);
    }));
    left.append(actions);
    button(left,'撤回本条确认',()=>revoke(r),'danger').setAttribute('data-revoke','');
    if(r.museum)right.append(node('p','手选项提供参考值，请按实际表单核对。'));
    if(!board.open)board.showModal();
    board.scrollTop=0;
    const currentOrder=CopyFlow.profile(r,orderStore);
    const blocked=new Set(r.legacy?.fields);
    if(blocked.size)right.append(node('p','旧版疑似误填的字段已跳过，请回到校对页修正。','attention'));
    const byName=new Map(r.fields.map(([k,v,t])=>[k,[k,blocked.has(k)?'':v,t]]));
    const pairs=currentOrder.order.map(name=>byName.get(name));
    const head=node('div','','copyOrderBar');
    right.append(head);
    head.append(node('strong',r.museum?r.kind+' · 字段顺序':'字段顺序'));
    button(head,'调整本类顺序',()=>CopyFlow.editor({r,current:currentOrder,store:orderStore,
      saved:()=>{if(open()){panel(r);message('顺序已保存，已复制记录保留')}}}));
    if(currentOrder.warning)message(currentOrder.warning,true);
    readProgress();
    const keyOf=field=>JSON.stringify([r.batch,r.id,r.rev,CopyFlow.version,r.kind,field]);
    const done=field=>copied.has(keyOf(field));
    let queue=CopyFlow.queue(pairs,done,textOnly);
    const progress=node('div','','wikiProgress'),next=node('strong'),history=node('p');
    const receiptBar=node('div','','wikiProgress');
    const status=node('span');
    next.setAttribute('aria-live','polite');
    const mode=node('label'), only=node('input');
    only.type='checkbox';only.checked=textOnly;
    mode.append(only,'仅连续复制文字');
    only.onchange=()=>{
      if(busy){only.checked=textOnly;return}
      textOnly=only.checked;
      queue=CopyFlow.queue(pairs,done,textOnly);
      position();
    };
    left.append(node('p','参考模板 local-1 · 尚未核验线上表单。图片需手动上传。'),history,receiptBar);
    const lines=new Map();
    const dock=node('div','','copyDock');
    const summary=node('div','','copySummary');
    summary.append(next,status);
    dock.append(summary,mode,progress);
    board.append(dock);
    function revealNext(){
      const line=lines.get(queue.current?.[0]);
      if(!open()||!line)return;
      const rect=line.getBoundingClientRect();
      const top=bar.getBoundingClientRect().bottom+warning.offsetHeight+6;
      const bottom=dock.getBoundingClientRect().top-6;
      if(rect.top<top || rect.height>bottom-top)board.scrollTop+=rect.top-top;
      else if(rect.bottom>bottom)board.scrollTop+=rect.bottom-bottom;
    }
    function position(){
      const entry=queue.current;
      for(const [name,line] of lines){
        line.toggleAttribute('data-next',name===entry?.[0]);
        line.toggleAttribute('data-copied',done(name));
      }
      next.textContent=entry?'下一项 · '+entry[0]+(entry[2]==='手选'?'（参考值）':''):
        queue.left?'已到末尾，还有未复制项':'本组已复制完';
      const picks=pairs.filter(([,v,t])=>v&&t==='手选').length;
      status.textContent=(queue.total-queue.left)+' / '+queue.total+' 已复制'+(picks?' · '+picks+' 项需手选':'')+' · 图片另存';
      forward.textContent=entry?'复制下一项':queue.left?'回到未复制':'已复制完';
      forward.disabled=!entry&&!queue.left;
      previous.disabled=!queue.hasBack;
      skip.disabled=!entry;
      requestAnimationFrame(revealNext);
    }
    async function performCopy(field,value){
      const live=await ensureCurrent(r);
      if(!open())throw Error('已切换条目，请重新选择');
      if(live.legacy?.fields.includes(field))throw Error('旧版疑似误填，请先核对该字段。');
      if(!live.fields.some(([k,v,t])=>k===field&&v===value&&t!=='上传'))
        throw Error('字段已变化，请重新核对');
      await copy(value);
      readProgress();
      copied.add(keyOf(field));
      let stored=true;
      try{localStorage.setItem('localCopiedFields',JSON.stringify([...copied].slice(-3000)))}catch(_){stored=false}
      if(!open())return;
      lines.get(field).querySelector('button').textContent='重复制';
      queue.success(field);
      position();message('已复制'+field+(stored?'':'，本次进度仅在当前窗口有效'),!stored);
    }
    const previous=button(progress,'上一项',()=>{queue.back();position()});
    const skip=button(progress,'跳过',()=>{queue.skip();position();message('已跳过，未记为已复制')});
    const forward=button(progress,'复制下一项',async()=>{
      if(!queue.current){queue.resume();position();return}
      await performCopy(...queue.current);
    },'primary');
    let receiptToken;
    const receipt=async(action,extra={})=>{
      if(action!=='receipt'&&receiptToken===undefined)throw Error('请等待读取本机记录');
      const res=await call('/api/assets',{action,...identity(r),event_token:receiptToken,...extra});
      receiptToken=res.token;return res;
    };
    const show=res=>{history.textContent='本机记录　'+res.status+(res.no_edu?' · 已核无科普入口':'')};
    receipt('receipt').then(show).catch(e=>{history.textContent=e.message});
    button(receiptBar,'我已录入',async()=>{if(confirm('仅在本机标记已录入，不会向网站提交。继续吗？'))show(await receipt('mark',{status:'已录入'}))});
    button(receiptBar,'撤回标记',async()=>show(await receipt('mark',{status:'待录入'})));
    if(r.museum&&!pairs.some(([k,v])=>['科普','学名'].includes(k)&&v)){
      button(receiptBar,'核对科普入口',async()=>{
        const old=await receipt('receipt');
        if(confirm(old.no_edu?'恢复为入口待核？':'已对照此版本原图，确认没有科普入口？此选择允许本修订免填学名和科普。'))
          show(await receipt('no_edu',{value:!old.no_edu}));
      });
    }
    for(const [field,value,type] of pairs){
      const line=node('div','','pair'),key=keyOf(field);lines.set(field,line);
      line.dataset.field=field;line.dataset.type=type;
      line.append(node('b',field),node('span',blocked.has(field)?'疑似误填，暂停复制':value||'未提供，需核对'));
      if(type==='上传'&&value){
        const group=node('div','','entryActions');
        button(group,'保存 PNG',async()=>{
          const blob=await copyImage(r);
          if(!open())return;
          const a=node('a');
          a.download=value;
          const url=URL.createObjectURL(blob);
          a.href=url;
          a.click();
          setTimeout(()=>URL.revokeObjectURL(url),30000);
        });
        button(group,'定位文件',()=>call('/api/review/show-image',identity(r)));
        line.append(group);
      }else if(value){
        button(line,copied.has(key)?'重复制':type==='手选'?'复制参考值':'复制',async btn=>{
          await performCopy(field,value);
        });
      }
      right.append(line);
    }
    position();
  }
  function click(id,fn){$(id).onclick=()=>perform(fn)}
  function openLibrary(mode){
    const id=current?.id;
    return afterSave(()=>{
      if((mode==='add'||mode==='match')&&id!==current?.id)throw Error('当前条目已变化，请重新选择。');
      return window.cutoutLibrary.open(mode,{items:()=>items,current:()=>current,refresh,iconURL,title,hasIcon});
    });
  }
  click('libraryBtn',()=>openLibrary('catalog'));
  click('deliveryBtn',()=>openLibrary('delivery'));
  function preview(){
    if(!current)return;
    if(hasIcon(current))openProofImg(current.id,false);
    else if(current.pages.length)openImg(rawURL(current,page));
  }
  click('entryPreview',preview);
  click('gridRaw',()=>openImg(rawURL(current,page)));
  click('gridCompare',()=>{kind='pair';setLayout('desk')});
  $('gridFix').onclick=()=>$('refine').click();
  for(const btn of shortcuts)btn.onclick=()=>{
    if(busy||filterMode===btn.dataset.filter)return;
    perform(async()=>{
      await save();filterMode=btn.dataset.filter;
      records.scrollTop=0;page=0;paint(true);
    });
  };
  const scale=$('tileSize');
  try{scale.value=localStorage.getItem('cutoutGallerySize')??'2'}catch{}
  function resizeGallery(){
    records.style.setProperty('--tile-min',[128,148,180,218,258][scale.valueAsNumber]+'px');
    records.style.setProperty('--tile-height',[92,116,142,168,200][scale.valueAsNumber]+'px');
    if(layout==='grid')records.querySelector('.current')?.scrollIntoView({block:'nearest'});
  }
  scale.oninput=resizeGallery;
  scale.onchange=()=>{try{localStorage.setItem('cutoutGallerySize',scale.value)}catch{}};
  resizeGallery();
  click('deskView',()=>setLayout('desk'));
  click('gridView',()=>setLayout('grid'));
  click('legacyFilter',()=>afterSave(()=>{
    const checking=$('riskFilter').value==='旧版疑似误填';
    resetFilter();
    if(!checking)$('riskFilter').value='旧版疑似误填';
    records.scrollTop=0;page=0;paint(true);
  }));
  click('reviewTools',()=>tools.menu());
  click('guideOpen',async()=>{
    if(dirty())throw Error('请先保存当前修改，再打开审核中心。');
    fields.inert=true;
    try{
      await bookmark;
      await refresh();
      showGuide();
    }finally{fields.inert=false}
  });
  click('guideExit',async()=>{await save();leaveGuide();paint(true)});
  click('guideLater',async()=>{
    if(!guide||!current)return;
    if(dirty())throw Error('本条有修改，请先保存后再跳过。');
    const next=visible[visible.indexOf(current)+1];
    guide.skipped.add(current.id);
    current=next||null;page=0;paint(true);
  });
  click('undoBulk',()=>afterSave(()=>tools.undo()));
  $('riskFilter').onchange=()=>perform(async()=>{await save();records.scrollTop=0;page=0;paint(true)});
  $('search').oninput=()=>{
    if(busy)return;
    perform(async()=>{
      await save();
      records.scrollTop=0;page=0;paint(true);
    });
  };
  click('previous',()=>select(visible[visible.indexOf(current)-1]));
  click('next',()=>select(visible[visible.indexOf(current)+1]));
  click('saveItem',async()=>{await save();paint(false,true);message('修改已保存')});
  click('reloadItem',async()=>{
    if(dirty()&&!confirm('放弃当前未保存的修改，读取最新结果？'))return;
    await tools.cancel(current);
    const live=await call('/api/review/item',{id:current.id});
    draft={};replace(live);paint(false,true);message('已重新载入');
  });
  click('accept',accept);
  click('selectSafe',()=>afterSave(()=>{
    for(const r of visible)if(!issues(r)&&r.status==='待校对')pick.set(r.id,r.rev);
    drawQueue();
  }));
  click('clearPick',()=>{pick.clear();drawQueue()});
  click('batchConfirm',()=>afterSave(async()=>{
    const rows=visible.filter(chosen);
    if(!rows.length)return;
    const safe=rows.filter(r=>!r.risks.includes('身份冲突')&&!r.legacy&&!r.has_draft&&!r.held&&r.status!==ACCEPTED);
    const skipped=rows.length-safe.length;
    if(!safe.length)throw Error('选中项含疑似误填、冲突、暂存、草稿或已确认，请逐条核对。');
    const names=safe.map(title).join('、');
    if(!confirm('本次确认 '+safe.length+' 条，排除疑似误填、冲突、暂存或草稿 '+skipped+' 条，筛选外 '+(pick.size-rows.length)+' 条保持不变。\n需重核 '+safe.filter(r=>r.status==='需重核').length+' 条\n'+names+'\n已逐项核对并确认吗？'))return;
    await confirmRows(safe,true);paint(true,true);message('已确认 '+safe.length+' 条，可以撤销本次确认。');
  }));
  click('reviewBtn',()=>afterSave(async()=>{
    const list=completed();
    const r=list.find(r=>r.id===latest)||list.find(r=>r===current)||list[0];
    if(!r)throw Error('内容已经修改，请重新确认。');
    await ensureCurrent(r);panel(r);
  }));
  const editMask=r=>openMaskEditor({...identity(r),name:title(r)},call,refresh,message);
  click('maskEdit',()=>current&&afterSave(()=>editMask(current)));
  click('refine',()=>{
    const target=current;
    if(target)return afterSave(()=>openFix(target.id,title(items.find(r=>r.id===target.id)||target)));
  });
  click('detail',async()=>{
    const id=current?.id;
    await save();
    await call('/api/proof/reload',{});
    advanced=true;document.body.classList.add('lines');
    OFF=0;await load(false);
    while(id&&!proofCard(id)&&OFF<TOTAL){
      const before=OFF;await load(true);if(OFF===before)break;
    }
    proofCard(id)?.scrollIntoView({block:'center'});
  });
  click('returnStudio',async()=>{
    await Promise.all(window.saveQueue);
    if([...window.unsavedReview].some(e=>e.isConnected))throw Error('尚有修改未保存，请双击高亮文字后重试。');
    advanced=false;document.body.classList.remove('lines');await refresh();
  });
  for(const id of ['exportBtn','back','maxBtn']){
    const handler=$(id).onclick;
    click(id,()=>afterSave(async()=>{
      if(id==='exportBtn'&&!confirm('导出整批 '+items.length+' 条成果？已确认 '+completed().length+' 条，未确认 '+(items.length-completed().length)+' 条。'))return;
      await handler();
    }));
  }
  for(const b of $('imageMode').children)b.onclick=()=>{kind=b.dataset.kind;switchImage()};
  $('base').onclick=()=>{base=(base+1)%3;$('canvasArea').dataset.base=base};
  $('pages').onchange=()=>{page=Number($('pages').value);kind='raw';switchImage()};
  $('enlarge').onclick=()=>$('canvasArea').querySelector('.picture')?.click();
  document.addEventListener('keydown',e=>{
    if(e.isComposing||document.querySelector('dialog[open]'))return;
    if(e.key==='Escape'){
      if($('modal').classList.contains('on'))$('modal').classList.remove('on');
      else if($('setModal').style.display==='flex')$('pSetClose').click();
      else if($('pickModal').classList.contains('on'))$('pickCancel').click();
      else if($('fixModal').classList.contains('on'))$('fxClose').click();
      else if(advanced)$('returnStudio').click();
      else $('feedback').hidden=true;
      return;
    }
    if(advanced||document.querySelector('.modal.on')||$('setModal').style.display==='flex')return;
    if(layout==='grid'&&current&&!e.altKey&&!e.ctrlKey&&!e.metaKey&&!e.shiftKey&&!e.target.closest('input,select,textarea,[contenteditable="true"]')){
      const step={ArrowLeft:-1,ArrowRight:1,ArrowDown:1,ArrowUp:-1}[e.key];
      if(step){
        e.preventDefault();
        const stride=['ArrowUp','ArrowDown'].includes(e.key)?getComputedStyle(records).gridTemplateColumns.split(' ').length:1;
        const target=visible[visible.indexOf(current)+step*stride];
        if(target)perform(async()=>{
          await select(target);
          records.querySelector('.current .openRecord')?.focus({preventScroll:true});
        });
        return;
      }
      if(e.key===' '&&(!e.target.closest('button')||e.target.closest('.openRecord'))){
        e.preventDefault();if(!e.repeat)perform(preview);return;
      }
    }
    if(e.altKey && ['ArrowLeft','ArrowRight'].includes(e.key)){
      e.preventDefault();$(e.key==='ArrowLeft'?'previous':'next').click();
    }
    if(e.ctrlKey&&e.key.toLowerCase()==='s'){e.preventDefault();$('saveItem').click()}
    if(e.ctrlKey&&e.key==='Enter'&&!e.repeat&&(dirty()||current?.status!==ACCEPTED)){
      e.preventDefault();$('accept').click()
    }
  });
  window.addEventListener('beforeunload',e=>{
    if(dirty()||window.saveQueue.size||[...window.unsavedReview].some(x=>x.isConnected)){e.preventDefault();e.returnValue=''}
  });
  window.reviewWorkspace={
    dirty:()=>busy||dirty()||window.saveQueue.size>0||[...window.unsavedReview].some(x=>x.isConnected),
    current:()=>current,items:()=>items.slice(),page:()=>page,iconURL,rawURL,title,
    evidence:()=>perform(()=>afterSave(()=>startGuide('evidence'))),
    compare:()=>[current,...visible.filter(x=>x!==current)].filter(Boolean),
    save:()=>perform(()=>afterSave(()=>message('修改已保存，确认状态请另行核对。'))),
  };
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden&&current&&dirty()&&!busy)tools.flush(current).catch(e=>message('草稿写入失败 · '+e.message,true));
  });
  window.reviewStudio={outputSize:id=>items.find(r=>r.id===id)?.size,assisted:id=>items.find(r=>r.id===id)?.assisted,refresh:()=>perform(refresh)};
  async function init(){
    $('loading').classList.add('on');
    $('blank').hidden=true;
    try{layout=await window.loadViewPreference();await refresh()}
    catch(e){
      $('blank').replaceChildren(node('span',e.message));$('blank').hidden=false;
      button($('blank'),'重试',init);button($('blank'),'返回导入',()=>location.href='/');
    }finally{$('loading').classList.remove('on')}
  }
  perform(init);
})();
