'use strict';
async function collaborationDesk({area,el,action,call,refresh,batch}){
  const dialog=area.closest('dialog'),notice=dialog.querySelector('.fieldNotice');
  const api=(op,extra={})=>call('/api/review/collaboration',{op,batch,...extra});
  let busy=false;
  function button(host,text,fn,cls){
    return action(host,text,async()=>{
      if(busy)return;
      busy=true;
      notice.textContent='';
      try{await fn()}catch(error){
        notice.textContent=error.message;
        if(area.querySelector('.teamFeedback'))area.querySelector('.teamFeedback').textContent=error.message;
        else dialog.scrollTop=0;
      }finally{busy=false}
    },cls);
  }
  function reset(){
    area.replaceChildren();notice.textContent='';dialog.scrollTop=0;
  }
  async function home(message=''){
    const info=await api('overview'),token=info.token;
    reset();
    if(message)area.append(el('p',message,'teamStatus'));
    if(!info.base){
      area.append(el('h3','从相同的工作包开始'),
        el('p','两人在各自副本中，先建立基线再分头校对。请核对两边的基线编号，只有一致的副本才能合并。'),
        el('p','此操作只在本机记录当前 '+info.count+' 条的起点。每批一次，如需更换，先备份自己的工作，再重新导入共同工作包。'));
      button(area,'建立共同基线',async()=>{
        if(!confirm('将当前已保存内容定为本批起点？请先确认另一份副本的内容相同。'))return;
        await api('start',{token});await home('已在本机建立基线');
      },'primary');
    }else{
      area.append(el('b','基线 '+info.base+'　·　本机 '+info.source+'　·　'+info.count+' 条'),
        el('p','各自校对并保存，再交换选中的文字。文件保存在本机，核对码请通过可信渠道单独告知对方。'));
      if(info.protected)area.append(el('p',info.protected+' 条受保护，须先核查草稿、暂存、类别或图标。','teamAlert'));
    }
    const bar=el('div','','teamTop');
    area.append(bar);
    if(info.base)button(bar,'选择要分享的改动',async()=>{
      preview(await api('outgoing',{token}));
    },'primary');
    const picker=el('input');
    picker.type='file';picker.accept='.json';picker.hidden=true;picker.setAttribute('aria-label','变更文件');
    bar.append(picker);
    button(bar,info.base?'导入并对照':'只读预览文件',()=>picker.click());
    picker.onchange=async()=>{
      if(busy||!picker.files.length)return;
      const file=picker.files[0];picker.value='';busy=true;
      try{
        if(file.size>524288)throw Error('单个文件最多 512 KiB，请对方分次导出。');
        const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
        preview(await api('preview',{text}),text);
      }catch(e){notice.textContent=e.message}
      finally{busy=false}
    };
    area.append(el('p','不传图、不继承确认。图标只比对摘要。接收后请重新核对条目，再复制或交付。'));
    if(info.history.length)area.append(el('h3','本机接收记录'));
    for(const event of info.history){
      const line=el('div','','teamLog teamLabel');
      line.append(el('b','来源 '+event.source+'　·　'+event.code),el('span',event.count+' 项'));
      if(event.withdrawn)line.append(el('small','已撤回'));
      else if(event.blocked)line.append(el('small','处理受保护条目后可撤回'));
      else button(line,'撤回本次接收',async()=>{
        const keep=event.count-event.reversible;
        if(!confirm('撤回 '+event.reversible+' 项，保留 '+keep+' 项后续修改。受影响条目需重新确认。继续？'))return;
        const res=await api('withdraw',{token,id:event.id});
        await refresh();await home('已撤回 '+res.count+' 项，保留后续修改 '+keep+' 项');
      });
      area.append(line);
    }
  }
  function preview(data,text){
    const incoming=text!==undefined;
    reset();
    const head=el('div','','teamTop');
    button(head,'返回',()=>home());
    head.append(el('b',incoming?'来源 '+data.source+'　·　基线 '+data.base:'核对将要分享的内容'));
    area.append(head);
    if(!data.rows.length){
      area.append(el('p','没有可交换的改动。先保存文字，再回来查看。'));return;
    }
    area.append(el('p',incoming?(data.matched?
      '勾选要采用的建议。冲突和身份变化请逐项决定，未选的保留本机值。':
      '缺少共同基线或文件与基线不符。只能预览，不能接收。'):
      '仅导出勾选的新值、匿名来源编号和核对摘要。请检查是否包含个人信息。图标仅分享摘要，不含图片。'));
    const choices=[],foot=el('div','','teamFoot'),summary=el('strong'),code=el('input');
    const list=el('div'),feedback=el('span','','teamFeedback teamAlert');
    feedback.setAttribute('role','status');
    foot.append(summary);area.append(list);
    const rank={conflict:0,safe:1,export:1,locked:2};
    const rows=data.rows.slice().sort((a,b)=>rank[a.kind]-rank[b.kind]);
    for(const row of rows){
      const part=el('article','','teamRow'),label=el('label','','teamLabel'),cells=el('div','','teamCells');
      part.dataset.kind=row.kind;
      if(row.kind!=='locked'){
        const check=el('input');check.type='checkbox';
        const name=row.label+' · '+row.field;
        check.setAttribute('aria-label',name);check.onchange=update;
        label.append(check);choices.push({row,check});
      }
      label.append(el('b',row.label+' · '+row.field),el('small',row.ref+'　'+(row.status||'可分享')));
      function cell(title,value){
        const col=el('div');
        col.append(el('strong',title),document.createTextNode(value==null?'—':String(value)||'（空）'));
        cells.append(col);
      }
      if(!incoming||data.matched)cell('共同起点',row.original);
      if(incoming&&data.matched)cell('本机',row.local);
      cell(incoming?'对方建议':'本机新值',row.value);
      part.append(label,cells);list.append(part);
    }
    if(!choices.length)return;
    const selected=()=>choices.filter(e=>e.check.checked);
    const safe=choices.filter(e=>e.row.kind==='safe');
    if(safe.length)button(head,'选中无冲突项（'+safe.length+'）',()=>{
      for(const e of safe)e.check.checked=true;
      update();
    });
    button(head,'全部取消',()=>{for(const e of choices)e.check.checked=false;update()});
    if(incoming){
      code.placeholder='单独核对 10 位码';code.maxLength=10;code.autocomplete='off';
      code.setAttribute('aria-label','核对码');code.oninput=update;
      foot.append(code);
    }
    const submit=button(foot,incoming?'接收所选':'导出所选',async()=>{
      const picked=selected(), indices=picked.map(e=>e.row.index);
      const params={token:data.token,indices};
      if(incoming){
        const conflicts=picked.filter(e=>e.row.kind==='conflict').map(e=>e.row.index);
        if(!confirm('接收 '+indices.length+' 项，其中逐项核对 '+conflicts.length+' 项。将更新本机文字并取消相关确认。继续？'))return;
        const result=await api('receive',{...params,conflicts,text,code:code.value.trim().toLowerCase()});
        await refresh();await home('已接收 '+result.count+' 项，请重新核对相关条目');
      }else{
        const result=await api('export',params);
        reset();
        area.append(el('h3','已保存 '+result.count+' 项到本机'),el('p',result.path),
          el('p','仅将文件交给获准的校对者。通过另一条可信渠道告知以下核对码。'),
          el('b',result.code,'teamCode'),el('p','核对码用于检查文件是否一致，不能证明对方身份。'));
        button(area,'定位文件',()=>call('/api/reveal',{path:result.path}));
        button(area,'返回',()=>home());
      }
    },'primary');
    function update(){
      const n=selected().length;
      summary.textContent='已选 '+n+' / '+choices.length;
      submit.disabled=!n||n>500||(incoming&&!/^[0-9a-f]{10}$/i.test(code.value));
      feedback.textContent=n>500?'每次最多选择 500 项':'';
    }
    foot.append(feedback);area.append(foot);update();
  }
  try{await home()}catch(error){notice.textContent=error.message}
}
