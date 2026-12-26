// Read-only version views. Only a successful local transaction can switch the active view.
function versionPanel({current,load,header,main,api,say,button,el,line,select,input,note,png,close,run}){
  const {batches,snapshots,head}=current.body;
  header.replaceChildren(el('b','游戏版本对照'));
  main.replaceChildren();main.scrollTop=0;
  button(header,'返回项目',()=>load(),'versionBack');
  const box=el('details','','versionForm');box.open=!head;
  box.append(el('summary','冻结所选批次'));
  const form=line(),version=input(form,'已核实的游戏版本');
  const label=el('label'),complete=el('input');complete.type='checkbox';
  label.append(complete,document.createTextNode('所选类别采集完整'));form.append(label);
  const options=line(),picks=[];
  for(const [k,b] of Object.entries(batches)){
    const l=el('label'),c=el('input');c.type='checkbox';c.value=k;
    l.append(c,document.createTextNode(b.name+' · '+(b.version||'版本待核')+' · '+k.slice(0,6)));
    options.append(l);picks.push(c);
  }
  box.append(form,options,note('版本留空只保存待核记录。重复冻结不会改写原快照。仅对已核准的物品和变体进行对齐。'));
  button(form,'冻结版本',async()=>{
    const selected=picks.filter(c=>c.checked).map(c=>c.value);
    if(!selected.length)throw Error('请先选择批次');
    if(!confirm('冻结 '+selected.length+' 批为独立快照并切换当前版本？工作区保持原样。'))return;
    const result=await api('freeze',{batches:selected,version:version.value,complete:complete.checked});
    await load();say(result.repeated?'已是此版本':'已冻结版本 '+result.head.slice(0,8));
  },'versionFreeze','primary');
  main.append(box);
  const optionsList=Object.entries(snapshots).map(([key,v])=>[key,(v.version||'版本待核')+' · '+key.slice(0,8)+
    ' · '+Object.keys(v.items).length+' 项'+(key===head?' · 当前':'')]);
  const area=line(),summary=el('section','','versionSummary'),choices=line(),results=el('section','','versionResults');
  main.append(area,summary,choices,results);
  const empty=[['','请选择快照'],...optionsList];
  area.append(el('b','起点'));
  const from=select(area,'版本起点',empty,optionsList.find(([k])=>k!==head)?.[0]||'');
  area.append(el('b','终点'));
  const to=select(area,'版本终点',empty,head);
  let delta=[],chosen=new Set(),kind='',category='',loadId=0;
  const itemTitle=(v,k)=>v.items[k]?.fields['名称']||'未命名';
  function info(){
    const s=snapshots[to.value];
    summary.replaceChildren();
    if(!s){summary.append(note('可从上方批次冻结，或选择本机版本包。'));return}
    const targets=Object.values(s.items);
    const short=targets.filter(r=>!r.official).length;
    summary.append(note('终点 '+(s.complete?'覆盖已核实':'覆盖不全')+' · '+s.categories.join('、')+
      ' · 已核变体 '+targets.length+' · 未指定正式图 '+short+' · 待核来源 '+s.pending.length));
    const menu=el('details');menu.append(el('summary','查看终点清单和待核记录'));
    for(const [key,item] of Object.entries(s.items)){
      const one=line();one.append(png(item.icon,itemTitle(s,key)),el('b',itemTitle(s,key)),
        note(item.category+' · '+(item.variant||'标准')+' · '+item.sources.length+' 个来源 · '+(item.official?'正式图':'工作图')));
      menu.append(one);
    }
    for(const p of s.pending)menu.append(note((p.name||'未命名')+' · '+p.reason));
    summary.append(menu);
  }
  function reset(){
    ++loadId;delta=[];chosen.clear();kind=category='';
    results.replaceChildren();choices.replaceChildren();info();
  }
  from.onchange=to.onchange=reset;
  const explain=(a,b)=>{
    const left=Array.from(a||''),right=Array.from(b||'');
    let i=0,j=0;
    while(i<Math.min(left.length,right.length)&&left[i]===right[i])i++;
    while(j<Math.min(left.length,right.length)-i&&left.at(-j-1)===right.at(-j-1))j++;
    const span=el('span',left.slice(0,i).join(''));
    span.append(el('mark',left.slice(i,left.length-j).join('')||'∅'),document.createTextNode(left.slice(left.length-j).join('')));
    return span;
  };
  function compareField(key,value,other){
    if(!['地区','出没地','活跃天气','活跃季节','出没时间','标签','获得途径'].includes(key))
      return explain(value,other);
    const tokens=t=>(t||'').split(/([、,，；;])/);
    const left=tokens(value),right=tokens(other),span=el('span');
    left.forEach((part,i)=>span.append(el(part===right[i]?'span':'mark',part||'∅')));
    if(left.length<right.length)span.append(el('mark','∅'));
    return span;
  }
  function draw(){
    const old=snapshots[from.value],next=snapshots[to.value];
    results.replaceChildren();
    const hits=delta.filter(d=>(!kind||d.kinds.includes(kind))&&(!category||category===d.category));
    results.append(note('筛选结果 '+hits.length+' / '+delta.length+' · 已选更新 '+chosen.size+' 项。未拍到的条目只提示复查，旧快照永远保留。'));
    for(const d of hits){
      const card=el('article'),bar=line();
      const before=old.items[d.key],after=next.items[d.key];
      if(after){
        const c=el('input');c.type='checkbox';c.checked=chosen.has(d.key);
        c.setAttribute('aria-label','选择更新 '+d.name);
        c.onchange=()=>{if(c.checked)chosen.add(d.key);else chosen.delete(d.key);draw()};
        bar.append(c);
      }
      bar.append(el('b',d.name+' · '+(d.variant||'标准')),note(d.category+' · '+d.kinds.join('、')));
      const compare=el('div','','versionColumns');card.append(bar,compare);
      for(const [r,other,label] of [[before,after,'旧'],[after,before,'新']]){
        const side=el('section');compare.append(side);
        side.append(el('b',label+' · '+(r?r.fields['名称']:'无记录')));
        if(!r)continue;
        side.append(note((r.official?'正式图':'工作图')+' · 手工修订 '+(r.manual.join('、')||'无')));
        const meta=el('details');
        meta.append(el('summary','字段来源'));
        for(const src of r.sources)for(const page of src.pages){
          meta.append(note((page.tab||'来源页')+' · '+page.id.slice(0,8)+' · '+(page.fields.join('、')||'无字段定位')));
        }
        side.append(meta);
        side.append(png(r.icon,d.name),note(r.sources.map(s=>'批次 '+s.batch.slice(0,8)+' · '+s.pages.length+' 页').join(' / ')));
        for(const key of d.fields){
          const field=el('p');field.append(el('b',key+'　'),compareField(key,r.fields[key],other?.fields[key]));side.append(field);
        }
      }
      results.append(card);
    }
  }
  button(area,'比较',async()=>{
    reset();const stamp=loadId;
    if(!from.value||!to.value||from.value===to.value)throw Error('请选择两个不同的版本');
    const result=await api('difference',{base:from.value,target:to.value});
    if(stamp!==loadId)return;
    delta=result.changes;chosen=new Set(delta.filter(d=>snapshots[to.value].items[d.key]).map(d=>d.key));
    const filters=(name,entries)=>select(choices,name,[['','全部'+name],...new Set(entries)].map(s=>typeof s==='string'?[s,s]:s));
    const one=filters('变化',delta.flatMap(d=>d.kinds)),two=filters('类别',delta.map(d=>d.category));
    one.onchange=two.onchange=()=>{kind=one.value;category=two.value;draw()};
    button(choices,'导出所选更新',()=>ship(true,true));
    draw();
  },'versionCompare');
  async function ship(partial,subset=false){
    if(!to.value||partial&&!from.value)throw Error('请先选择要导出的版本');
    if(!confirm('版本包包含已核字段、图标和待核名称，请先检查涉及的文字。只在本机保存。'+
        (subset?'部分选择会保留旧版未选项，生成新的不完整快照。':'')))return;
    const result=await api('package',{base:partial?from.value:'',target:to.value,selection:subset?[...chosen]:undefined});
    say('已保存 '+result.items+' 项，包含 '+result.files+' 个图标，复用 '+result.dependencies+' 个依赖。'+result.path);
  }
  button(area,'切换至终点',async()=>{
    if(!to.value||to.value===head)return;
    if(confirm('只切换当前快照，保留后续版本和所有工作记录。继续吗？')){
      await api('switch',{key:to.value});await load();say('已切换当前版本。');
    }
  },'versionSwitch');
  button(header,'导出全量',()=>ship(false),'versionFull');
  button(header,'导出完整增量',()=>ship(true),'versionDelta');
  button(header,'导入版本包',async()=>{
    const data=await api('preview_update');
    if(data.cancelled)return;
    if(!confirm('目标 '+(data.version||'待核')+' · 新增 '+data.added+' · 更新 '+data.updated+
      ' · 跳过 '+data.skipped+' · 未覆盖 '+data.absent+' · 待核 '+data.pending+'。\n只切换版本视图，保留当前工作记录。继续吗？'))return;
    const result=await api('apply_update',{ticket:data.ticket});
    await load();say(result.repeated?'已应用该版本，无需重复更新':'版本包已校验并切换。');
  },'versionImport');
  close();info();
}
