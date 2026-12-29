// Local proposals only. Original pages, automatic joins and saved corrections never change here.
'use strict';
function compareSeam(left,right){
  const uncertain=reason=>({reason,cut:0});
  if(left===right)return uncertain('相同正文');
  if(left.includes(right)||right.includes(left))return uncertain('一页包含另一页');
  const a=Array.from(left),b=Array.from(right);
  if(Math.min(a.length,b.length)<8)return uncertain('重叠不足');
  // An exact overlap must have only one placement, in only one direction.
  const starts=chars=>chars.slice(0,8).join('');
  const at=(text,needle)=>text.indexOf(needle)!==text.lastIndexOf(needle);
  const head=starts(b),tail=a.slice(-8).join('');
  const offset=left.indexOf(head);
  if(offset<0)return uncertain('未找到接缝');
  if([left,right].some(t=>at(t,head)||at(t,tail)))return uncertain('有重复句');
  const shared=left.slice(offset);
  if(!right.startsWith(shared)||shared.trim()!==shared||
     (shared.match(/[\p{L}\p{N}]/gu)||[]).length<8)return uncertain('重叠不足');
  const reverse=starts(a);
  let pos=right.lastIndexOf(reverse);
  while(pos>=0){
    if(left.startsWith(right.slice(pos)))return uncertain('顺序待核');
    if(!pos)break;
    pos=right.lastIndexOf(reverse,pos-1);
  }
  return {cut:shared.length,letters:Array.from(shared).length};
}

function pagePlan(compare=compareSeam){
  const memo=new Map();
  return (pages,keep=new Set())=>{
    let text=pages[0]?.text||'', previous=0, warnings=0;
    const seams=[];
    for(let i=1;i<pages.length;i++){
      const a=pages[i-1],b=pages[i],key=a.id+':'+b.id;
      let cached=memo.get(key);
      if(!cached||cached.a!==a.text||cached.b!==b.text){
        cached={a:a.text,b:b.text,edge:compare(a.text,b.text)};
        memo.set(key,cached);
      }
      const edge=cached.edge;
      // Two adjacent cuts must leave some text belonging only to the middle page.
      const reason=edge.reason||(previous+edge.cut>=a.text.length?'中页重叠过多':'');
      const cut=reason||keep.has(key)?0:edge.cut;
      if(!cut)warnings++;
      seams.push({key,reason,cut,letters:edge.letters});
      text+=cut?b.text.slice(cut):'\n'+b.text;
      previous=cut;
    }
    return {text,seams,warnings};
  };
}

if(typeof module!=='undefined')module.exports={compareSeam,pagePlan};

// One scratchpad per open dialog. The only way out is the explicit proposal button.
function eduPanel({host,modal,el,action,data,show,read,check,compare,set,draft}){
  const box=el('details','','eduPanel');
  box.id='eduPanel';
  const summary=el('summary','按页拼接与补读');
  box.append(summary);
  host.prepend(box);
  if(!data.assembly.allowed){
    box.append(el('small',data.assembly.reason));
    return;
  }
  const original=data.options.filter(o=>o.value.trim()).map(o=>({
    id:'p'+o.index,index:o.index,label:'第 '+(o.index+1)+' 页',text:o.value
  }));
  let pages=original.slice(), plan=pagePlan(), counter=0, busy=false, saved, applied;
  const keep=new Set();
  const temporary=new Set();
  modal.addEventListener('close',()=>{
    for(const url of temporary)URL.revokeObjectURL(url);
    temporary.clear();
    box.remove();
  },{once:true});
  const toolbar=el('div','','fieldBtns'), order=el('div','','eduOrder');
  const context=el('small','逐页取自原始读数。拼接只生成建议，未连接的段落会换行保留。');
  const status=el('div','','eduStatus'),preview=el('pre','','eduPreview');
  status.setAttribute('role','status');
  preview.setAttribute('aria-label','拼接预览');
  const line=el('div','','fieldBtns'), insert=el('select'),file=el('input');
  insert.setAttribute('aria-label','补页位置');
  file.type='file';file.accept='image/png,image/jpeg,image/webp';file.hidden=true;
  file.id='eduFile';
  const info=el('div','','eduInfo');
  info.setAttribute('role','status');
  const choose=action(toolbar,'补读截图',()=>file.click());
  choose.id='eduPick';
  toolbar.prepend(insert);
  const capture=el('details','','eduCapture');
  capture.append(el('summary','补页原图'));
  const tip=el('small','补页只在本窗口临时使用，关闭后不保留截图。');
  const proposal=el('div','','eduProposal');
  proposal.append(status,line);
  const comparison=el('div','','eduComparison');
  box.append(el('b',data.assembly.title),context,comparison,order,toolbar,file,tip,info,capture,proposal,preview);
  const active=()=>modal.open&&box.isConnected;
  const accept=action(line,'用作建议值',async()=>{
    const before=draft.value, proposed=value;
    await check();
    if(!active()||busy||before!==draft.value||proposed!==value)return;
    if(before!==value){saved=before;applied=value}
    undo.hidden=saved===undefined;
    set(value);
  },'primary');
  accept.id='eduUse';
  const undo=action(line,'还原采用前的文字',()=>{
    if(draft.value!==applied&&!confirm('建议值已修改，仍还原采用前的文字？'))return;
    set(saved);saved=applied=undefined;undo.hidden=true;
  });
  undo.hidden=true;
  let value;
  function offerComparison(){
    comparison.replaceChildren();
    if(pages.length<2||pages.length>5||keep.size||pages.some((p,i)=>p!==original[i]))return;
    const report=el('div');
    report.setAttribute('role','status');
    const button=action(comparison,'逐行对照滚动页',async()=>{
      report.replaceChildren(el('small','正在对齐原图并复读标点…'));
      let view;
      try{view=await compare()}
      finally{report.replaceChildren()}
      if(!active()||busy||!report.isConnected)return;
      if(!view){
        report.append(el('small','原图无法逐行对齐，请检查末行、补页或保留分段。'));
        return;
      }
      const selected=[];
      report.append(el('small','对照第 '+(view.page+1)+' 页原图。请逐行核对，读数不同时请选择一项。仍可在建议值里改字。'));
      const controls=el('div','','fieldBtns');
      const apply=action(controls,'采用对照结果',async()=>{
        const before=draft.value, proposed=selected.join('');
        if(!selected.every(Boolean)||busy)return;
        const latest=await compare();
        if(!active()||busy||!apply.isConnected||draft.value!==before||proposed!==selected.join(''))return;
        if(JSON.stringify(latest)!==JSON.stringify(view))throw Error('原图或读数已变，请重新对照');
        if(before!==proposed){
          if(before!==original.map(p=>p.text).join('\n')&&!confirm('替换建议值中的现有文字？可还原。'))return;
          saved=before;applied=proposed;undo.hidden=false;
        }
        set(proposed);
      },'primary');
      apply.id='eduCompareUse';
      const update=()=>{apply.disabled=!selected.every(Boolean)};
      for(const [i,row] of view.rows.entries()){
        const group=el('fieldset');
        group.append(el('legend','第 '+(i+1)+' 行'));
        const frame=el('div','','eduStroke');
        const img=el('img');img.alt='第 '+(i+1)+' 行原图';img.src='data:image/png;base64,'+row.image;
        frame.append(img);group.append(frame);
        if(row.partial.length)group.append(el('small','第 '+row.partial.map(n=>n+1).join('、')+' 页此行未读全，已保留原记录。','fieldNotice'));
        selected.push(row.variants.length===1?row.variants[0].text:'');
        const strings=row.variants.map(item=>Array.from(item.text));
        const limit=Math.min(...strings.map(s=>s.length));
        let left=0,right=0;
        while(left<limit&&strings.every(s=>s[left]===strings[0][left]))left++;
        while(left+right<limit&&strings.every(s=>s.at(-1-right)===strings[0].at(-1-right)))right++;
        for(const [n,choice] of row.variants.entries()){
          const label=el('label');
          label.append(el('small','第 '+choice.pages.map(p=>p+1).join('、')+' 页'+
            (choice.punctuation?' · 标点复读':'')+'　'));
          if(row.variants.length>1){
            const radio=el('input');
            radio.type='radio';radio.name='eduChoice'+i;
            radio.onchange=()=>{selected[i]=choice.text;update()};
            const chars=strings[n],end=chars.length-right;
            label.prepend(radio);
            label.append(chars.slice(0,left).join(''),el('mark',chars.slice(left,end).join('')||'□'),
                         chars.slice(end).join(''));
          }else label.append(choice.text);
          group.append(label);
        }
        report.append(group);
      }
      report.append(controls);update();
    });
    button.id='eduCompare';
    comparison.append(report);
  }
  const reset=action(toolbar,'重置顺序',()=>{
    if(pages.some(p=>p.digest)&&!confirm('重置会移除本次临时补页。已写到建议值的文字仍保留，确定重置？'))return;
    for(const url of temporary)URL.revokeObjectURL(url);
    temporary.clear();
    pages=original.slice();keep.clear();plan=pagePlan();render();
    info.textContent='';
  });
  function move(i,by){
    const p=pages.splice(i,1)[0];
    pages.splice(i+by,0,p);
    render();
    order.querySelectorAll('.eduPage')[i+by].focus();
  }
  function readingChoice(p){
    const hint=el('div','','eduHint');
    const {at,char}=p.addition, chars=Array.from(p.first);
    const prefix=chars.slice(Math.max(0,at-8),at).join(''),suffix=chars.slice(at,at+8).join('');
    const initial=p.text===p.first;
    hint.append(el('b','补页可能漏字'),el('span','初读　'+prefix+suffix));
    const alt=el('span','复读　'+prefix);
    alt.append(el('mark',char),suffix);
    hint.append(alt);
    action(hint,initial?'选用复读':'还原初读',()=>{
      if(initial)chars.splice(at,0,char);
      p.text=initial?chars.join(''):p.first;
      render();
    });
    return hint;
  }
  function render(){
    const {text,seams,warnings}=plan(pages,keep);
    offerComparison();
    order.replaceChildren();insert.replaceChildren(new Option('最前面','0'));
    capture.replaceChildren(el('summary','补页原图'));capture.hidden=true;
    let slot=-1;
    pages.forEach((p,i)=>{
      const row=el('div','','eduPage');
      row.tabIndex=-1;
      const label=action(row,p.label,async()=>{
        if(!p.digest){
          await show(p.index);
          if(active())host.querySelector('.fieldPanes').scrollIntoView({block:'center'});
          return;
        }
        capture.open=true;capture.querySelector('#'+p.id).scrollIntoView({block:'center'});
      });
      label.title=p.digest?'查看临时原图':'查看来源页';
      const snippet=el('span',p.text);
      snippet.title=p.text;
      row.append(snippet);
      for(const [caption,by] of [['上移',-1],['下移',1]]){
        const b=action(row,caption,()=>move(i,by));
        b.setAttribute('aria-label',p.label+caption);
        b.disabled=i+by<0||i+by>=pages.length;
      }
      if(p.digest){
        action(row,'移除',()=>{
          URL.revokeObjectURL(p.url);temporary.delete(p.url);
          pages.splice(i,1);render();info.textContent='已从预览移除补页';
        });
        capture.hidden=false;
        const img=el('img');img.id=p.id;img.alt=p.label;img.src=p.url;
        capture.append(el('b',p.label),img);
      }
      order.append(row);
      if(p.addition)order.append(readingChoice(p));
      insert.add(new Option(p.label+'之后',String(i+1)));
      const edge=seams[i];
      if(!edge)return;
      const next=pages[i+1],pair=el('div','','eduPair');
      const excerpt=(str,n)=>Array.from(str).slice(n<0?n:0,n<0?undefined:n).join('');
      const prev=el('span',excerpt(p.text,-25)),after=el('span',excerpt(next.text,25));
      const name=edge.reason?'分段 · '+edge.reason:edge.cut?'重叠 '+edge.letters+' 字':'已保留分段';
      if(!edge.cut){pair.classList.add('uncertain');if(slot===-1)slot=i+1}
      if(edge.reason)pair.append(prev,el('strong',name),after);
      else{
        const toggle=action(pair,name,()=>{
          if(keep.has(edge.key))keep.delete(edge.key);else keep.add(edge.key);
          render();
        });
        toggle.textContent+=edge.cut?' · 保留分段':' · 合并重叠';
        pair.prepend(prev);pair.append(after);
      }
      order.append(pair);
    });
    insert.value=String(slot<0?pages.length:slot);
    choose.disabled=temporary.size>=data.assembly.remaining;
    value=text;preview.textContent=text;
    status.textContent=pages.length+' 页 · '+Array.from(text).length+' 字'+
      (warnings?' · '+warnings+' 处保留分段，请核对缺页或重复句':' · 请对照原文核实首尾');
    if(!pages.length)status.textContent='暂无科普正文，可补读一张截图。';
    accept.disabled=!text||busy;
    summary.textContent='按页拼接与补读'+(pages.length>1?' · '+pages.length+' 页':'');
  }
  file.onchange=async()=>{
    const picked=file.files[0];
    file.value='';
    if(!picked||busy)return;
    info.textContent='';
    if(picked.size>12*1024*1024){info.textContent='请选择不超过 12 MiB 的截图';return}
    if(!confirm('请核对截图属于「'+data.assembly.title+'」的同一游戏版本和变体。只读文字，不保存截图。继续？'))return;
    const at=Number(insert.value);
    busy=true;order.inert=true;insert.disabled=choose.disabled=reset.disabled=accept.disabled=true;
    comparison.replaceChildren();
    info.textContent='正在补读科普页…';
    try{
      if(temporary.size&&crypto.subtle){
        const bytes=await crypto.subtle.digest('SHA-256',await picked.arrayBuffer());
        const key=Array.from(new Uint8Array(bytes),x=>x.toString(16).padStart(2,'0')).join('');
        if(pages.some(p=>p.digest===key))throw Error('这张截图已补读，无需重复添加');
      }
      const encoded=await new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onload=()=>resolve(reader.result);
        reader.onerror=()=>reject(Error('无法读取补页截图'));
        reader.readAsDataURL(picked);
      });
      if(!active())return;
      const {text,digest,addition}=await read(encoded.split(',')[1]);
      if(!active())return;
      if(pages.some(p=>p.digest===digest))throw Error('这张截图已补读，无需重复添加');
      const num=++counter;
      const url=URL.createObjectURL(picked);
      temporary.add(url);
      pages.splice(at,0,{id:'x'+num,label:'补页 '+num,text,first:text,addition,digest,url});
      info.textContent='补页已加入预览。请核对原图和相邻段落。';
    }catch(e){
      if(active())info.textContent=e.message;
    }finally{
      busy=false;
      if(active()){
        order.inert=false;insert.disabled=reset.disabled=false;
        render();
      }
    }
  };
  render();
}
