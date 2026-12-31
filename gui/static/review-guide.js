// A guided list only projects review cards. It never decides identity or confirms a row.
'use strict';
const ReviewGuide=(()=>{
  const groups=[
    ['draft','恢复草稿','对比草稿、现值和原文，保留未完成的手改'],
    ['legacy','旧版疑似误填','先检查个人纪录和旧批次的字段来源'],
    ['names','集中核名','对照标题原图，逐条选择或改字'],
    ['evidence','核对名称来源','字形复读、补字、模板或格图名称需要对照原图，不能单凭预填认定身份'],
    ['identity','核实身份','检查近名、错配、版本或字段冲突'],
    ['tail','核对科普末行','查看末行原文，判断是否需要补拍'],
    ['article','检查科普接缝','逐页核对重复、错位和缺段'],
    ['photo','检查图标','对比图标与蒙版，按需补图或精修'],
    ['missing','检查缺页','核对来源页，决定是否补拍'],
    ['fields','核对资料','检查疑点与修改后待重核的内容'],
    ['sample','快速抽查','查看抽中的无疑点条目，标记与确认分开'],
    ['remaining','其余待核','浏览未确认的其余记录，按需确认'],
    ['held','已暂存','留到最后，取消暂存后继续处理']
  ];
  const meta=Object.fromEntries([...groups,['priority','引导审核','按处理顺序逐条核对']].map(
    ([id,label,hint])=>[id,{id,label,hint}]));
  function reasons(r){
    if(r.has_draft)return ['draft'];
    if(r.held)return ['held'];
    if(r.legacy)return ['legacy'];
    if(r.status==='已确认')return [];
    const list=[];
    if(r.title_issue&&!r.binding&&r.status==='待校对')list.push('names');
    if(r.flags.some(s=>['标题字形复读待确认','标题经过补字','模板名称待核','格图名称待核'].includes(s)))list.push('evidence');
    if(r.conflicts.length||r.binding?.stale||r.risks.includes('身份冲突'))list.push('identity');
    if(r.flags.some(s=>s.includes('科普末行')))list.push('tail');
    if(r.seams?.length&&!r.body_reviewed||r.flags.some(s=>s.includes('科普接缝')))list.push('article');
    if(r.error||r.risks.includes('待精修'))list.push('photo');
    if(r.missing.length||r.risks.includes('待补拍')&&!list.includes('article')&&!list.includes('tail'))list.push('missing');
    if(!list.length){
      if(r.flags.length||r.status==='需重核'||r.title_issue)list.push('fields');
      else if(r.audit_selected&&!r.sampled)list.push('sample');
      else list.push('remaining');
    }
    return list;
  }
  function plan(items){
    const buckets=Object.fromEntries(groups.map(([id])=>[id,[]]));
    let pages=0,confirmed=0;
    for(const card of items){
      pages+=card.pages.length;
      if(card.status==='已确认')confirmed++;
      for(const id of reasons(card))buckets[id].push(card);
    }
    const lanes=groups.map(([id])=>({...meta[id],rows:buckets[id]})).filter(x=>x.rows.length);
    const priority=[...new Set(lanes.filter(x=>x.id!=='held').flatMap(x=>x.rows))];
    const rows={...buckets,priority};
    const resume=items.find(r=>Object.hasOwn(rows,r.guide_group)&&rows[r.guide_group].includes(r));
    return {pages,confirmed,lanes,rows,resume};
  }
  function panel(items,{start,names,feedback}){
    const {lanes,rows,pages,confirmed,resume}=plan(items);
    const el=(tag,cls,text)=>{
      const e=document.createElement(tag);e.className=cls;
      if(text!==undefined)e.textContent=text;
      return e;
    };
    const modal=el('dialog','fieldDialog guidePanel');
    modal.setAttribute('aria-labelledby','guideTitle');
    const header=el('header','fieldHeading'),heading=el('h2','','审核中心');
    heading.id='guideTitle';
    const close=el('button','','关闭');
    close.onclick=()=>modal.close();
    header.append(heading,close);
    const body=el('section','guideBody'),hero=el('div','guideHero');
    const report=el('div','guideReport');
    report.append(el('span','','本批共 '+items.length+' 条资料 · '+pages+' 个来源页'),
      el('strong','',confirmed===items.length?'本批均已确认':'还有 '+(items.length-confirmed)+' 条待核'));
    const meter=el('progress','');
    meter.max=items.length||1;meter.value=confirmed;meter.setAttribute('aria-label','已确认条目');
    report.append(meter,el('small','','已确认 '+confirmed+' / '+items.length+'　·　已抽查 '+items.filter(r=>r.sampled).length));
    hero.append(report);
    const open=(group,row)=>{
      try{
        if(group==='names')names(rows.names);
        else start(group,row);
        modal.close();
      }catch(error){note.textContent=error.message}
    };
    const main=el('button','primary',resume?'继续上次审核':'开始引导审核');
    main.id='guideStart';
    main.onclick=()=>open(resume?.guide_group||'priority',resume);
    if(resume||rows.priority.length){
      const actions=el('div','guideActions');
      if(resume)actions.append(el('span','',meta[resume.guide_group].label+' · '+(resume.fields[0][1]||'待命名')));
      actions.append(main);
      hero.append(actions);
    }
    body.append(hero);
    const note=el('div','guideNote',feedback||(lanes.length?
      '同一条可能有多个疑点。引导会按顺序逐条显示，暂存项单列。':'本批没有待办。修改资料或图标后，请重新核对。'));
    note.setAttribute('role','status');
    body.append(note);
    const grid=el('div','guideGroups');
    for(const {id,label,hint,rows:list} of lanes){
      const b=el('button','guideTile');
      b.dataset.group=id;
      const top=el('span','guideTop');
      top.append(el('b','',label),el('strong','',list.length+' 条'));
      b.append(top,el('small','',hint));
      b.onclick=()=>open(id);
      grid.append(b);
    }
    body.append(grid,el('small','guideFoot','按全批次统计，暂不应用当前筛选。跳过、抽查和核名都不会确认条目。'));
    modal.append(header,body);
    modal.onclose=()=>modal.remove();
    document.body.append(modal);
    modal.showModal();
    (main.isConnected?main:close).focus({preventScroll:true});
  }
  return {plan,meta,panel,reasons};
})();
if(typeof module==='object'&&module.exports)module.exports=ReviewGuide;
