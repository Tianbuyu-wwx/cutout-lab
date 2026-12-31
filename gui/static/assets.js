// Organizing is separate from approval. Pairing is keyed by record id and source line.
async function openAssets({items,refresh,call}) {
  const rows=items(), ids=new Map(rows.map(r=>[r.id,r]));
  if(!rows.length)throw Error('请先打开工作批次');
  const dlg=document.createElement('dialog');
  dlg.className='libraryDialog assetsBox';dlg.setAttribute('aria-label','素材整理与交付');
  const el=(name,text='',cls='')=>{const n=document.createElement(name);n.className=cls;n.textContent=text;return n};
  const line=()=>el('div','','libRow'),note=s=>el('p',s,'libNote');
  const title=r=>r.fields[0][1]||'未命名';
  const head=el('div','','libHead'),status=el('p','','libStatus'),body=el('section','','libBody');
  const spec=list=>list.map(({id,rev})=>({id,rev}));
  let token='',locked=false;
  const api=async(action,data={})=>{
    const r=await call('/api/assets',{action,token,batch:rows[0].batch,rows:spec(rows),...data});
    if(r.token!==undefined)token=r.token;
    return r;
  };
  const initial=await api('open');
  const say=(s,err=false)=>{status.textContent=s;status.classList.toggle('isError',err);status.hidden=!s};
  const run=async fn=>{
    if(locked)return;
    locked=true;dlg.setAttribute('aria-busy','true');
    try{await fn()}catch(e){say(e.message,true)}
    finally{locked=false;dlg.removeAttribute('aria-busy')}
  };
  const button=(parent,name,fn,id='',cls='')=>{
    const b=el('button',name,cls);if(id)b.id=id;
    b.onclick=()=>run(fn);parent.append(b);return b;
  };
  const check=(parent,label,checked=false)=>{
    const wrap=el('label'),c=el('input');c.type='checkbox';c.checked=checked;
    wrap.append(c,document.createTextNode(label));parent.append(wrap);return c;
  };
  const img=id=>{
    const im=el('img');im.alt=title(ids.get(id));im.loading='lazy';
    im.src='/api/proof/icon/'+encodeURIComponent(id)+'?v='+ids.get(id).rev;
    im.onclick=()=>window.open('/api/review/'+encodeURIComponent(id)+'/page/0?full=1','_blank','noopener');
    im.title='查看原图';return im;
  };
  const close=()=>{dlg.close();dlg.remove()};
  const done=async()=>{close();await refresh()};
  const draft=initial.draft;
  let lines=draft.lines||[],pairs=new Map(Object.entries(draft.pairs||{}).filter(([k])=>ids.has(k))),cursor=-1;
  const mapping=()=>({lines,pairs:Object.fromEntries(pairs)});
  async function save(){await api('draft',mapping())}
  function names(){
    say('');
    const input=el('textarea');input.placeholder='粘贴名称，每行一个。空行保留。';input.value=lines.join('\n');
    input.id='assetNames';input.rows=3;
    const actions=line(),info=note(''),wrap=el('div','','assetSplit'),list=el('div'),grid=el('div','','assetGrid');
    wrap.append(list,grid);
    const preview=el('section');
    input.oninput=()=>{preview.replaceChildren();say('名单已修改，请重新载入后再预览。')};
    body.replaceChildren(input,actions,info,preview,wrap);
    button(actions,'载入名单',async()=>{
      if(pairs.size&&!confirm('替换名单并清空配对草稿？'))return;
      lines=input.value.split(/\r?\n/);pairs.clear();cursor=-1;await save();draw();
    },'assetLoad');
    const missing=check(actions,'只看未配对'),sort=check(actions,'按名称排序');
    missing.onchange=sort.onchange=()=>draw();
    button(actions,'预览改名',async()=>{
      if(input.value!==lines.join('\n'))throw Error('请先载入修改后的名单');
      const data=await api('plan',mapping());
      preview.replaceChildren();
      if(!data.changes.length)throw Error('请先选名称行，再点图片配对');
      const panel=el('div','','assetPlan');preview.append(panel);
      for(const d of data.changes)panel.append(el('p',d.line+'　'+d.before+' → '+d.target+'　'+d.error,d.error?'libWarn':''));
      const errors=data.changes.filter(d=>d.error);
      if(errors.length){say('有 '+errors.length+' 项冲突，修改配对后重试。',true);return}
      button(preview,'确认改名',async()=>{
        if(!confirm('只修改工作区名称，变更项需要重新确认。原文件保留。继续吗？'))return;
        await api('rename',{...mapping(),fingerprint:data.fingerprint});await done();
      },'assetCommit','primary');
    },'assetPlan');
    if(initial.undo)button(actions,'撤销上次改名',async()=>{
      if(confirm('恢复上次改名前的名称，相关条目需要重新确认。继续吗？')){await api('undo');await done()}
    },'assetUndo');
    async function pair(r,k){
      if(pairs.has(r.id))throw Error('此图已配对，请先解除');
      if(!lines[k]?.trim()||[...pairs.values()].includes(k))throw Error('先选择一条未使用的名称行');
      pairs.set(r.id,k);
      try{await save()}catch(e){pairs.delete(r.id);throw e}
      cursor=lines.findIndex((s,i)=>s.trim()&&![...pairs.values()].includes(i));
      draw();
    }
    function draw(){
      preview.replaceChildren();list.replaceChildren();grid.replaceChildren();
      const used=new Set(pairs.values());
      info.textContent='图片 '+rows.length+' · 名单 '+lines.length+' 行 · 已配 '+pairs.size+' · 未配图片 '+(rows.length-pairs.size)+
        ' · 剩余非空行 '+lines.filter((s,i)=>s.trim()&&!used.has(i)).length+'。先选一行，再点配对，或把名称拖到图片上。';
      lines.forEach((name,i)=>{
        const b=button(list,(i+1)+'　'+(name||'空行')+(used.has(i)?' ✓':''),()=>{cursor=i;draw()},'','assetLine');
        b.disabled=used.has(i)||!name.trim();b.draggable=!b.disabled;
        b.setAttribute('aria-pressed',String(i===cursor));
        b.ondragstart=e=>e.dataTransfer.setData('application/x-cutout-line',String(i));
      });
      const visible=rows.filter(r=>!missing.checked||!pairs.has(r.id));
      if(sort.checked)visible.sort((a,b)=>title(a).localeCompare(title(b),'zh'));
      for(const r of visible){
        const cell=el('div','','assetCell'),k=pairs.get(r.id);
        cell.append(img(r.id),el('b',title(r)));
        if(k===undefined)button(cell,'配对',()=>pair(r,cursor),'','pairName');
        else button(cell,(k+1)+' · '+lines[k]+' ×',async()=>{
          pairs.delete(r.id);
          try{await save()}catch(e){pairs.set(r.id,k);throw e}
          draw();
        });
        cell.ondragover=e=>e.preventDefault();
        cell.ondrop=e=>{
          e.preventDefault();e.stopPropagation();
          const key=e.dataTransfer.getData('application/x-cutout-line');
          if(key)run(()=>pair(r,Number(key)));
        };
        grid.append(cell);
      }
    }
    draw();
  }
  let editedGroups=initial.groups;
  async function groups(){
    say('正在核对每组图片…');
    const result=await api('inspect_groups');
    const initialGroups=()=>result.groups.map(g=>({ids:g.ids,representative:g.ids[0],reason:''}));
    let list=editedGroups?structuredClone(editedGroups):initialGroups();
    say('');
    const store=async value=>{await api('groups',{groups:value});editedGroups=value;list=value||initialGroups();draw()};
    function draw(){
      body.replaceChildren(note('只调整整理视图。原图、校对状态和图库不变。自动分组要求组内两两相似。'));
      const actions=line(),selected=new Set();body.append(actions);
      button(actions,'还原自动分组',()=>store(null));
      button(actions,'已选另建一组',async()=>{
        const ids=[...selected];
        if(!ids.length)throw Error('请先勾选要并排比较的素材');
        const others=list.map(g=>({...g,ids:g.ids.filter(x=>!selected.has(x))})).filter(g=>g.ids.length);
        for(const g of others)if(!g.ids.includes(g.representative))g.representative=g.ids[0];
        await store([...others,{ids,representative:ids[0],reason:'人工另组'}]);
      });
      const used=new Set(list.flatMap(g=>g.ids));
      for(const g of [...list,{ids:rows.map(r=>r.id).filter(k=>!used.has(k))}]){
        const auto=result.groups.find(x=>JSON.stringify(x.ids)===JSON.stringify(g.ids));
        body.append(el('h3',!g.representative?'组外图片':auto?(auto.exact?'像素等同':'近似图片'):'人工分组'));
        const grid=el('div','','assetGrid');body.append(grid);
        for(const id of g.ids){
          if(!ids.has(id))continue;
          const slot=el('div','','assetCell'),m=result.meta[id];
          const c=check(slot,title(ids.get(id)));c.onchange=()=>c.checked?selected.add(id):selected.delete(id);
          slot.append(img(id),note(m?m.width+' × '+m.height+' '+m.issues.join('、'):'未提取特征'));
          if(g.representative){
            if(g.representative===id)slot.append(el('b','代表　'+(g.reason||'首张候选')));
            else button(slot,'指定代表',async()=>{
              const reason=prompt('可记录选择原因','细节清楚');
              if(reason!==null)await store(list.map(x=>x===g?{...g,representative:id,reason}:x));
            });
            button(slot,'移出本组',()=>store(list.map(x=>{
              if(x!==g)return x;
              const rest=x.ids.filter(k=>k!==id);
              return {...x,ids:rest,representative:x.representative===id?rest[0]:x.representative};
            }).filter(x=>x.ids.length)));
          }
          grid.append(slot);
        }
        if(auto)for(const x of auto.checks)body.append(note(title(ids.get(x.left))+' / '+title(ids.get(x.right))+' · 轮廓 '+x.shape+' · 纹理差 '+x.texture));
      }
    }
    draw();
  }
  function output(){
    say('');
    const ready=rows.filter(r=>r.status==='已确认');
    body.replaceChildren(note('只导出所选已确认图片。各档从同一工作图独立渲染。原始文件与工作区不变。'));
    const options=line(),summary=note(''),grid=el('div','','assetGrid'),preview=el('div');
    body.append(options,summary,preview,grid);
    const sizes=[256,512,1024].map(n=>[n,check(options,String(n),n===512)]);
    const categories=check(options,'分类目录',true),named=check(options,'按名称',true);
    const pct=el('input');pct.type='number';pct.value=86;pct.min=50;pct.max=98;pct.setAttribute('aria-label','主体占比');
    options.append(el('span','主体占比 %'),pct);
    const selected=new Set(ready.map(r=>r.id)),overrides={};
    let revision=0;
    function count(){
      revision++;
      summary.textContent='全批 '+rows.length+' 项，已确认 '+ready.length+' 项，本次选中 '+selected.size+' 项。';
      preview.replaceChildren();
    }
    count();
    for(const r of ready){
      const slot=el('div','','assetCell'),c=check(slot,title(r),true);
      c.onchange=()=>{if(c.checked)selected.add(r.id);else selected.delete(r.id);count()};
      const custom=el('input');custom.type='number';custom.placeholder='单独占比 %';custom.min=50;custom.max=98;
      custom.setAttribute('aria-label',title(r)+'占比');
      custom.oninput=()=>{if(custom.value)overrides[r.id]=Number(custom.value);else delete overrides[r.id];count()};
      slot.append(img(r.id),custom);grid.append(slot);
    }
    const settings=()=>({sizes:sizes.filter(([,c])=>c.checked).map(([s])=>s),percent:Number(pct.value),
      categories:categories.checked,named:named.checked});
    button(options,'本机偏好',()=>LocalPreferences.open('export',settings,p=>{
      for(const [size,checkbox]of sizes)checkbox.checked=p.sizes.includes(size);
      pct.value=p.percent;categories.checked=p.categories;named.checked=p.named;
      count();preview.replaceChildren();
    }));
    options.oninput=count;
    button(options,'预览目录',async()=>{
      const data={rows:spec(ready.filter(r=>selected.has(r.id))),options:{
        sizes:sizes.filter(([,c])=>c.checked).map(([s])=>s),percent:Number(pct.value),
        categories:categories.checked,named:named.checked,overrides:{...overrides}}};
      if(!data.rows.length)throw Error('请先确认并选中至少一项');
      const requested=++revision;
      preview.replaceChildren(note('正在从工作图生成各档预览…'));
      let result;
      try{result=await api('preview_export',data)}catch(e){if(requested===revision)preview.replaceChildren();throw e}
      if(requested!==revision)return;
      const list=el('div','','assetPlan'),examples=line();
      preview.replaceChildren(note('共 '+result.files.length+' 个 PNG 和一份 JSON 清单，前六张预览如下。'),examples,list);
      for(const f of result.files){
        if(f.thumb){const im=el('img');im.alt=f.文件;im.src='data:image/png;base64,'+f.thumb;examples.append(im)}
        const pct=(Math.max(...f.尺寸)*100/f.规格).toFixed(1);
        list.append(el('p',f.文件+' · 主体 '+f.尺寸.join(' × ')+' · 实际占比 '+pct+'%'+(f.放大?' · 已放大':'')+
          (f.微透明边缘像素?' · 已保留微透明外沿':'')));
      }
      button(preview,'生成多规格包',async()=>{
        const resultFile=await api('export',{...data,fingerprint:result.fingerprint});
        const {sizes,percent,categories,named}=data.options;
        LocalPreferences.observe('export',{sizes,percent,categories,named});
        say('已保存 '+resultFile.count+' 张　'+resultFile.path);
      },'assetExport','primary');
    },'assetPreview');
  }
  function receipts(){
    say('');body.replaceChildren(note('本机记录，网页仍由你手动录入和提交。模板为本地参考顺序，在线选项未核准。'));
    const options=line(),list=el('div');body.append(options,list);
    const filter=el('select');filter.setAttribute('aria-label','录入状态');
    for(const label of ['全部','待录入','已准备','已录入','待返工'])filter.add(new Option(label,label));
    options.append(filter);
    function draw(){
      list.replaceChildren();
      for(const r of rows){
        const state=initial.receipts[r.id];
        if(filter.value!=='全部'&&filter.value!==state)continue;
        const box=line();box.append(el('b',title(r)),note(state+' · '+r.status));
        button(box,'查看记录',async()=>{
          const res=await api('receipt',{id:r.id,rev:r.rev});
          say(res.events.map(e=>e.at+' '+e.status+' · '+e.rev.slice(0,8)).join(' / ')||'暂无记录');
        });
        list.append(box);
      }
    }
    filter.onchange=draw;draw();
    for(const d of initial.deliveries)body.append(note(d.at+' · '+d.kind+' · '+d.items.length+' 项 · '+d.sha256.slice(0,16)));
  }
  head.append(el('b','素材整理'));
  button(head,'名称配对',names,'assetPairing');
  button(head,'近似分组',groups,'assetGroups');
  button(head,'多规格交付',output,'assetOutput');
  button(head,'录入记录',receipts,'assetReceipts');
  button(head,'返回校对',close,'assetClose');
  dlg.append(head,status,body);document.body.append(dlg);
  dlg.addEventListener('cancel',e=>{if(locked)e.preventDefault();else dlg.remove()});
  names();dlg.showModal();
}
