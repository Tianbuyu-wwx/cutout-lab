'use strict';
// A gap is relative to a range declared by the user. Number, title and
// thumbnail are display keys only. Never join records by any of them.
const CatalogMap=(()=>{
  const status=['可补齐','来源分歧','可补充','冲突','缺正式图','缺文字','入口待核','待核身份','已齐'];
  const identity=r=>JSON.stringify([r.category,r.entity,r.variant||'']);
  function project(body,query={}){
    const {category,region,version,term='',kind,from,to}=query;
    const requested=(from!==undefined||to!==undefined);
    if(requested&&(!Number.isInteger(from)||!Number.isInteger(to)||from<0||to<from||to>999999||to-from>=1000))
      throw Error('请输入有效的起止编号，一次最多查看 1000 个编号。');
    const byId=new Map(),visible=[],numbers=new Set();
    const base=query.base&&Object.hasOwn(body.snapshots,query.base)?body.snapshots[query.base]:null;
    if(base)for(const r of Object.values(base.items))byId.set(identity(r),r);
    for(const [id,r]of Object.entries(body.records)){
      const raw=r.fields['编号']||'',num=/^\d{1,6}$/.test(raw)?Number(raw):null;
      if(category&&r.category!==category||version&&r.version!==version||region&&r.fields['地区']!==region)continue;
      if(requested&&(num===null||num<from||num>to))continue;
      if(num!==null)numbers.add(num);
      const f=r.progress,labels=[];
      if(r.fills?.length)labels.push('可补齐');
      if(r.disputed?.length)labels.push('来源分歧');
      if(r.supplements?.length)labels.push('可补充');
      if(r.conflicts.length)labels.push('冲突');
      if(f.missing.includes('图片'))labels.push('缺正式图');
      if(f.missing.some(x=>x!=='图片'))labels.push('缺文字');
      if(f.unknown)labels.push('入口待核');
      if(!r.entity||!r.verified||!r.version)labels.push('待核身份');
      if(f.complete)labels.push('已齐');
      let changed=[];
      if(base&&r.entity&&r.verified&&r.version&&!r.conflicts.length){
        const prior=byId.get(identity(r));
        if(prior){
          const keys=new Set([...Object.keys(prior.fields),...Object.keys(r.fields)]);
          changed=[...keys].filter(k=>(prior.fields[k]||'')!==(r.fields[k]||''));
          if(changed.length)labels.push('文字有变化');
        }else labels.push(base.complete&&base.categories?.includes(r.category)?'新增':'此前未覆盖');
      }
      if(term&&!raw.includes(term)&&!r.fields['名称']?.includes(term))continue;
      visible.push({id,r,raw,num,labels,changed});
    }
    const missing=[];
    if(requested)for(let n=from;n<=to;n++)if(!numbers.has(n))missing.push(n);
    visible.sort((a,b)=>(a.num??Infinity)-(b.num??Infinity)||a.r.order-b.r.order);
    return {items:visible.filter(x=>!kind||x.labels.includes(kind)),total:visible.length,
      complete:visible.filter(x=>x.r.progress.complete).length,missing};
  }
  function show({current,load,header,main,button,el,line,select,input,note,png,open,mapView,close}){
    const body=current.body,records=Object.values(body.records);
    header.replaceChildren(el('b','图鉴完整度'));
    button(header,'返回项目',()=>load(),'catalogBack');
    close();
    main.replaceChildren();main.scrollTop=0;
    const filters=line(),bounds=line(),summary=el('div','','catalogSummary'),missing=el('div','','catalogMissing'),
      grid=el('section','','catalogGrid');
    const choose=(label,values)=>select(filters,label,[['','全部'+label],...[...new Set(values.filter(Boolean))].sort().map(x=>[x,x])],'');
    const category=choose('类别',records.map(x=>x.category)),region=choose('地区',records.map(x=>x.fields['地区'])),
      version=choose('版本',records.map(x=>x.version));
    const kind=select(filters,'待办',[['','全部待办'],...[...status,'新增','此前未覆盖','文字有变化'].map(x=>[x,x])],'');
    const base=select(bounds,'历史参照',[['','选择参照快照'],...Object.entries(body.snapshots).map(([k,x])=>[k,(x.version||'版本待核')+' · '+k.slice(0,6)])],'');
    const term=input(filters,'名称或编号'),start=input(bounds,'起始编号'),end=input(bounds,'结束编号');
    start.size=end.size=8;
    const state={category,region,version,kind,base,term,start,end};
    for(const [key,node]of Object.entries(state)){
      if(!mapView[key])continue;
      if(!node.options||[...node.options].some(o=>o.value===mapView[key]))node.value=mapView[key];
    }
    function draw(){
      for(const [key,node]of Object.entries(state))mapView[key]=node.value;
      grid.replaceChildren();missing.replaceChildren();summary.replaceChildren();
      let table;
      const from=start.value.trim(),to=end.value.trim();
      try{
        const read=n=>/^\d{1,6}$/.test(n)?Number(n):undefined;
        if((from||to)&&(!from||!to||read(from)===undefined||read(to)===undefined))throw Error('请填写完整的数字编号范围。');
        table=project(body,{category:category.value,region:region.value,version:version.value,term:term.value.trim(),
          kind:kind.value,from:read(from),to:read(to),base:base.value});
      }catch(e){summary.append(note(e.message));return}
      summary.append(el('b','当前 '+table.items.length+' 条'),note('筛选内已齐 '+table.complete+' / '+table.total+' 条 · 同编号的不同记录分别显示'));
      if(from){
        const list=el('details');
        list.append(el('summary','当前范围未见 '+table.missing.length+' 个编号'));
        list.append(note(table.missing.map(x=>String(x).padStart(from.length,'0')).join('、')||'每个编号均有记录'));
        missing.append(list,note('按类别、地区和版本查找。未见编号可能是空号或资料未标地区，不能推定实物存在。'));
      }else missing.append(note('未指定起止编号，全部图鉴的覆盖范围未知。'));
      for(const row of table.items){
        const r=row.r;
        const card=button(grid,'',()=>open(row.id),'','catalogCard');
        card.append(png(r.official||r.icon,'图标'),el('b',(row.raw||'编号待核')+'　'+(r.fields['名称']||'未命名')),
          note([r.category,r.fields['地区'],r.variant,r.version].filter(Boolean).join(' · ')));
        for(const label of row.labels)card.append(el('span',label,label==='已齐'?'done':''));
        if(r.fills?.length)card.append(note('可核对空项 · '+r.fills.flatMap(x=>x.fields).join('、')));
        if(r.disputed?.length)card.append(note('不同来源有分歧 · '+r.disputed.join('、')));
        if(r.progress.missing.length)card.append(note('缺少 · '+r.progress.missing.join('、')));
        if(row.changed.length)card.append(note('变化字段 · '+row.changed.join('、')));
        if(r.supplements?.length)card.append(note('核对 '+r.supplements.length+' 条补充来源'));
      }
      if(!table.items.length)grid.append(note('没有匹配的记录。'));
    }
    for(const parent of [bounds,filters])parent.oninput=draw;
    main.append(filters,bounds,summary,missing,grid);draw();
  }
  return {project,show};
})();
if(typeof module==='object'&&module.exports)module.exports=CatalogMap;
