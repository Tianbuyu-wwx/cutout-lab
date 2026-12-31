// Local-only source comparison. Only the editor can save or confirm a proposed value.
'use strict';
function ReviewTools({clock,call,identity,message,current,changes,items,refresh,updateName,apply}){
  const owner=crypto.randomUUID();
  const risk=document.getElementById('riskFilter'), undoButton=document.getElementById('undoBulk');
  const categories=['身份冲突','待补拍','待精修','待补资料','待确认'];
  const selectors={
    '全部风险':()=>true,'风险优先':()=>true,
    ...Object.fromEntries(categories.map(k=>[k,r=>r.status!=='已确认'&&r.risks.includes(k)])),
    '旧版疑似误填':r=>!!r.legacy,
    '待抽查':r=>r.audit_selected&&!r.sampled,'已暂存':r=>r.held,'有草稿':r=>r.has_draft
  };
  for(const name of Object.keys(selectors))risk.add(new Option(name,name));
  function filter(rows){
    for(const o of risk.options)o.textContent=o.value+' · '+rows.filter(selectors[o.value]).length;
    const result=rows.filter(selectors[risk.value]);
    if(risk.value==='风险优先')result.sort((a,b)=>categories.indexOf(a.risks[0])-categories.indexOf(b.risks[0]));
    return result;
  }
  const workspace=(r,op,extra={})=>call('/api/review/workspace',{...identity(r),owner,op,...extra});
  let timer,pending=Promise.resolve(),saved;
  const same=r=>saved&&saved.id===r.id&&saved.batch===r.batch;
  function schedule(r){
    clearTimeout(timer);
    timer=setTimeout(()=>flush(r).catch(e=>message('草稿写入失败 · '+e.message,true)),450);
  }
  function flush(r,take){
    clearTimeout(timer);
    const fields={...changes()};
    pending=pending.catch(()=>{}).then(async()=>{
      if(!Object.keys(fields).length&&!same(r)&&!take)return;
      const fingerprint=JSON.stringify(fields);
      if(same(r)&&saved.fingerprint===fingerprint&&!take)return;
      const res=await workspace(r,'draft',{fields,take});
      saved=res.token?{...identity(r),token:res.token,fingerprint}:null;
      if(r===current()&&saved&&JSON.stringify(changes())===fingerprint)
        document.getElementById('draft').textContent='本地草稿';
    });
    return pending;
  }
  async function clean(r){
    if(!same(r))return;
    try{
      await workspace(r,'discard',{token:saved.token});
      r.has_draft=false;
    }catch(e){message('已保存正文，草稿待清理 · '+e.message,true)}
    saved=null;
  }
  async function cancel(r){
    clearTimeout(timer);await pending.catch(()=>{});
    await clean(r);
  }
  async function mark(r,op){
    await workspace(r,op,{enabled:!r[op]});
    await refresh();
  }
  let last;
  function canUndo(token,batch){last={token,batch};undoButton.hidden=false}
  async function undo(){
    if(!last||!confirm('撤销上一次批量确认？不改变文字和图标。'))return;
    const res=await call('/api/review/undo-bulk',last);
    last=null;undoButton.hidden=true;
    await refresh();message('已撤销 '+res.reverted+' 条确认');
  }
  function el(tag,text='',cls=''){
    const e=document.createElement(tag);e.className=cls;e.textContent=text;return e;
  }
  function action(host,text,fn,cls=''){
    const b=el('button',text,cls);b.type='button';
    b.onclick=async()=>{
      if(b.disabled)return;
      b.disabled=true;
      try{await fn(b)}catch(e){if(b.isConnected)notice.textContent=e.message}
      finally{b.disabled=false}
    };
    host.append(b);return b;
  }
  let dialog,notice,serial=0;
  function open(title){
    if(dialog?.open)dialog.close();
    const modal=dialog=el('dialog','','fieldDialog');
    modal.setAttribute('aria-label',title);
    const top=el('header','','fieldHeading'),body=el('section'),warn=el('div','','fieldNotice');
    notice=warn;
    warn.setAttribute('role','status');
    top.append(el('h2',title));
    action(top,'关闭',()=>modal.close());
    modal.onclose=()=>{if(dialog===modal)serial++;modal.remove()};
    modal.append(top,warn,body);document.body.append(modal);
    modal.showModal();
    return body;
  }
  async function recover(r){
    const {draft}=await workspace(r,'read');
    if(!draft){await refresh();return}
    const host=open('恢复本地草稿'), modal=dialog;
    const stale=r.rev!==draft.rev;
    host.append(el('p',stale?'原记录已改变。请逐项比较后再恢复。':'恢复后仍需保存，不会自动确认。'));
    const chosen=[];
    for(const [key,v] of Object.entries(draft.fields)){
      const input=document.querySelector('#fields [data-field="'+CSS.escape(key)+'"]');
      const label=el('label'),check=el('input');check.type='checkbox';check.checked=!stale&&!!input;check.disabled=!input;
      label.append(check,document.createTextNode(key+'　原值 '+draft.original[key]+'　现值 '+(input?.value??'字段不可用')));
      host.append(label,el('pre',v));chosen.push([check,key,v]);
    }
    const buttons=el('div','','fieldBtns');host.append(buttons);
    action(buttons,'恢复勾选内容',async()=>{
      const picks=chosen.filter(([check])=>check.checked);
      if(!picks.length)throw Error('请勾选要恢复的字段');
      if(picks.length<chosen.length&&!confirm('只恢复勾选字段，舍弃草稿中的其他字段？'))return;
      for(const [,key,v] of picks)apply(key,v);
      await flush(r,draft.token);
      modal.close();
    },'primary');
    action(buttons,'丢弃草稿',async()=>{
      await workspace(r,'discard',{token:draft.token});modal.close();await refresh();
    },'danger');
  }
  const terms=(r,op,extra={})=>call('/api/review/terms',{...identity(r),op,...extra});
  function inspect(r,key,input){
    const host=open('核对'+key),modal=dialog, initial=input.value;
    const source=el('div','','fieldPreview'),options=el('div','','fieldOptions'),buttons=el('div','','fieldBtns');
    const draft=el('textarea');draft.value=initial;draft.rows=key==='科普'?5:2;
    draft.setAttribute('aria-label','建议值');
    const panes=el('div','','fieldPanes');
    panes.append(source,options);
    host.append(el('p','当前值　'+(initial||'未填')),panes,el('p','建议值 · 仅写入本条草稿'),draft,buttons);
    let proposedTitle=null;
    function set(value){proposedTitle=null;draft.value=value;draft.focus()}
    const verify=()=>call('/api/review/item',identity(r));
    function checkIdentity(){
      if(['名称','类别','编号','尺寸','学名'].some(k=>Object.hasOwn(changes(),k)))
        throw Error('请先处理标识字段的未保存修改，再核对拼接');
    }
    async function adopt(){
      if(key==='科普')await verify();
      if(proposedTitle&&draft.value===proposedTitle.word){
        const saved=proposedTitle;
        const checked=await request(saved.page);
        if(proposedTitle!==saved||draft.value!==saved.word||checked.second?.读数!==saved.word)
          throw Error('原图或建议值已变化，请重新核对。');
      }
      if(!modal.open)return;
      if(current()!==r||input.value!==initial)throw Error('当前记录已变，请重新核对');
      modal.close();apply(key,draft.value);
    }
    const go=action(buttons,'写入草稿',adopt,'primary');
    go.id='fieldAdopt';
    action(buttons,'恢复原值',()=>set(initial));
    let selected;
    const request=(page,read=false)=>call('/api/review/field',{...identity(r),field:key,page,read});
    const live=n=>n===serial&&current()===r&&modal.open;
    async function show(page){
      const n=++serial;
      source.replaceChildren(el('p','正在读取原图…'));options.replaceChildren();notice.textContent='';
      const data=await request(page);
      if(!live(n))return;
      selected=data.page;
      if(key==='科普'&&data.assembly&&!host.querySelector('#eduPanel')){
        eduPanel({host,modal,el,action,data,show,draft,set,
          check:()=>{checkIdentity();return verify()},
          compare:async()=>{
            checkIdentity();
            const result=await call('/api/review/edu-compare',identity(r));
            checkIdentity();
            return result.comparison;
          },
          read:image=>{
            checkIdentity();
            return call('/api/review/edu-page',{...identity(r),sameEdition:true,image});
          }
        });
      }
      modal.classList.toggle('infoRowDialog',!!data.row);
      source.replaceChildren();options.replaceChildren();
      const bar=el('div','','fieldBtns');source.append(bar);
      const pick=el('select');pick.setAttribute('aria-label','选择来源页');
      for(const o of data.options)pick.add(new Option('第 '+(o.index+1)+' 页 '+o.name+
        (o.tail?' · 末行'+o.tail:o.row_warning?' · 可能漏字':''),o.index));
      pick.value=selected;pick.onchange=()=>show(Number(pick.value)).catch(e=>notice.textContent=e.message);
      bar.append(pick);
      const tail=data.options[selected]?.tail;
      if(tail){
        source.append(el('b',tail==='截断'?'末行可能只露出一部分。请查看下一页或向下滚动后补页。':
          '末行可能漏读。请核对下方原图，手动补全建议值。','fieldNotice'));
        if(data.tail_image){
          const end=el('img');end.alt='科普末行原图';end.src='data:image/png;base64,'+data.tail_image;
          source.append(end);
        }
      }
      if(data.image){
        const img=el('img');img.alt='来源页原文';img.src='data:image/png;base64,'+data.image;
        const output=el('div','','fieldReadout');
        output.setAttribute('role','status');
        source.append(output);
        if(data.row?.warning){
          const strips=el('div','','fieldStrips'),first=el('img');
          first.alt='初读范围';first.src='data:image/png;base64,'+data.row.image;
          first.style.height=(48*(data.row.first[3]-data.row.first[1])/data.extent[3])+'px';
          notice.textContent='初读可能漏字，请对照整行。';
          strips.append(el('small','初读框'),first,el('small','整行'),img);
          source.append(strips);
        }else source.append(img);
        if(data.boxes.length){
          let full=false;
          action(bar,'查看整页',b=>{
            full=!full;img.src=full?'/api/review/'+encodeURIComponent(r.id)+'/page/'+selected+'?full=1':'data:image/png;base64,'+data.image;
            if(data.row?.warning)img.parentElement.classList.toggle('showFull',full);
            b.textContent=full?'回到字段':'查看整页';
          });
          const label=data.row?'重读整行':'只重读此处';
          action(bar,label,async b=>{
            const baseline=draft.value;
            output.replaceChildren();
            notice.textContent=data.row?.warning?'初读可能漏字，请对照整行。':'';
            b.textContent='识别中…';
            let timeout;
            try{
              const result=await Promise.race([request(selected,true),new Promise((_,reject)=>{
                timeout=setTimeout(()=>reject(Error('重读超时，保留已有输入')),15000);
              })]);
              if(!live(n))return;
              if(draft.value!==baseline)throw Error('已有新的输入，重读结果未覆盖');
              const line=el('div','','fieldBtns');
              const text=el('span','重读　');
              const value=result.proposal;
              if(data.row&&value!==data.source){
                let start=0,end=0;
                const size=Math.min(value.length,data.source.length);
                while(start<size&&value[start]===data.source[start])start++;
                while(start+end<size&&value.at(-1-end)===data.source.at(-1-end))end++;
                text.append(value.slice(0,start),el('mark',value.slice(start,value.length-end)||'〔删字〕'),value.slice(value.length-end));
              }else text.append(value);
              line.append(text);
              action(line,'选用重读',()=>{
                if(!live(n)||draft.value!==baseline)throw Error('已有新的输入，请重新核对。');
                if(draft.value!==data.source&&draft.value!==value&&
                   !confirm('建议值与初读不同，确定替换为重读结果？'))return;
                set(value);
              });
              output.append(line);
              source.scrollTop=0;
            }finally{clearTimeout(timeout);b.textContent=label}
          }).id='fieldReread';
        }
      }
      if(data.notice)source.append(el('p',data.notice,'fieldNotice'));
      if(data.navigation)source.append(el('small','已分离页签「'+data.navigation+'」，可在整页核对。'));
      if(data.spacing_agrees)source.append(el('p','连写页分词与另一页一致。请对照原图，选定后写入草稿并保存。','fieldNotice'));
      source.append(el('p','原始读数　'+(data.raw||data.source||'未留存')),
                    el('small',[...new Set([data.title_method,data.method].filter(Boolean))].join(' · ')));
      if(key==='学名'&&data.spaced){
        const line=el('div','','fieldBtns');
        line.append(el('span','按间距复核　'+data.spaced));
        action(line,'选用分词',()=>set(data.spaced)).id='fieldSpaced';
        action(line,'保留初读',()=>set(data.source)).id='fieldJoined';
        source.append(line);
      }
      if(key==='名称'&&data.review_basis){
        source.append(el('p','预填依据　'+data.review_basis+'。请对照原图，名称预填不确认物品身份。'));
      }
      if(key==='名称'&&data.second){
        const {初读:first,读数:word,字位:edits}=data.second;
        const panel=el('section','','gapHint'),line=el('div','','fieldBtns');
        panel.append(el('b',(data.second.仅供对照?'空标题候选　':'字形复读　')+word));
        const zoom=el('img');zoom.hidden=true;
        zoom.onload=()=>{if(!zoom.hidden)zoom.scrollIntoView({block:'nearest'})};
        for(const edit of edits){
          const label='第 '+edit.position+' 字 '+(edit.old?edit.old+' → ':'补 ')+edit.char;
          const piece=data.letter_images?.find(p=>p.position===edit.position);
          if(!piece){panel.append(el('small',label));continue}
          action(panel,label,()=>{
            const collapse=zoom.alt===label&&!zoom.hidden;
            zoom.src='data:image/png;base64,'+piece.image;
            zoom.alt=label;zoom.hidden=collapse;
            if(!collapse&&zoom.complete)zoom.scrollIntoView({block:'nearest'});
          },'fieldGlyph');
        }
        panel.append(zoom,line,el('small','点字位放大原图。选用后仍需写入草稿，复读不参与素材推荐。'));
        function choose(value){
          if(!live(n)||selected!==data.page)throw Error('来源已切换，请重新核对。');
          if(draft.value!==initial&&draft.value!==value&&draft.value!==proposedTitle?.word&&
             !confirm('建议值已经修改，确定替换？'))return;
          set(value);
          if(value===word)proposedTitle={page:data.page,word};
        }
        action(line,'采用复读',()=>choose(word)).id='fieldSecond';
        action(line,'采用初读',()=>choose(first)).id='fieldFirst';
        source.append(panel);
      }else if(key==='名称'&&data.possible_gap&&data.source===initial){
        const gap=el('section','','gapHint');
        gap.append(el('b','标题可能少了一个字'),el('small','按截图字宽估计，请对照原图。候选不参与推荐。'));
        source.append(gap);
        action(gap,'查找缺字',async b=>{
          if(draft.value!==initial)throw Error('已有修改，请保留输入并对照原图。');
          const at=selected;
          b.textContent='比对字形中…';
          try{
            const res=await call('/api/review/field',{...identity(r),field:key,page:at,spelling:true});
            if(!live(n)||selected!==at)return;
            if(draft.value!==initial)throw Error('已有修改，未改动输入。');
            const hint=res.suggestion;
            if(!hint||hint.original!==initial){
              gap.replaceChildren(el('b','没有可靠的缺字候选，请按原图输入。'));return;
            }
            const img=el('img');img.src='data:image/png;base64,'+hint.image;img.alt='原图疑似漏字字形';
            const left=initial.slice(0,hint.position),right=initial.slice(hint.position);
            const preview=el('div','','gapOptions');
            gap.replaceChildren(el('b',left+' ＿ '+right+' · 第 '+(hint.position+1)+' 字待核'),img,preview);
            for(const letter of hint.letters){
              action(preview,'补入 '+letter,()=>{
                if(!live(n)||draft.value!==initial)throw Error('已有新的输入，请对照原文。');
                set(left+letter+right);
                draft.setSelectionRange(left.length,left.length+letter.length);
              });
            }
            gap.append(el('small','按字码排列，不代表正确度。仅插入点选的字，也可直接手输。'));
          }finally{b.textContent='查找缺字'}
        }).id='findMissingLetter';
      }
      if(r.conflicts.includes(key)){
        const other=data.options.find(o=>o.index!==selected&&o.value&&o.value!==data.options[selected].value);
        if(other){
          const compare=el('div','','fieldCompared');
          options.append(compare);
          request(other.index).then(second=>{
            if(!live(n))return;
            compare.append(el('b','对照第 '+(other.index+1)+' 页'));
            if(second.image){
              const img=el('img');img.alt='差异页原文';img.src='data:image/png;base64,'+second.image;
              compare.append(img);
            }else compare.append(el('p',second.notice));
          }).catch(e=>{if(live(n))compare.textContent=e.message});
        }
      }
      if(key==='名称'&&data.boxes?.length){
        const chars=el('div','','fieldBtns');
        const zoom=el('div','','fieldZoom');
        const crop=el('img');crop.src='data:image/png;base64,'+data.image;crop.alt='标题字位放大';
        zoom.append(crop);zoom.hidden=true;
        for(const [i,ch] of Array.from(initial).entries())action(chars,ch,()=>{
          const box=data.boxes[0], [x,,width]=data.extent;
          const mid=(box[0]+(i+.5)*(box[2]-box[0])/Array.from(initial).length-x)/width;
          zoom.hidden=false;crop.style.transform='translateX('+(-mid*100)+'%)';
          const pos=Array.from(draft.value).slice(0,i).join('').length;
          draft.focus();draft.setSelectionRange(pos,pos+(Array.from(draft.value)[i]?.length||0));
        });
        source.append(chars,zoom,el('small','点击文字放大估计字位。若有缺字，请按整行核对。'));
      }
      let bodyPreview,originalText;
      if(key==='科普'&&data.overlap){
        const {original,checked,pages}=data.overlap;
        const versions=el('section','','bodyReadings'),line=el('div','','fieldBtns');
        bodyPreview=el('details');
        originalText=el('pre',original);
        bodyPreview.append(el('summary','比较复核与初次拼接'),el('b','逐行复核'),el('pre',checked),
                           el('b','初次拼接'),originalText);
        const choose=value=>{
          if(draft.value!==value&&![original,checked].includes(draft.value)&&
             !confirm('建议值已有其他内容，替换这段文字？'))return;
          set(value);
        };
        action(line,'用复核正文',()=>choose(checked)).id='fieldCheckedBody';
        action(line,'保留原拼接',()=>choose(original)).id='fieldOriginalBody';
        versions.append(el('b','跨页复核 · 第 '+pages.map(i=>i+1).join('、')+' 页'),
                        el('small','已对照重叠行，仍需核对原图。下方接缝按初次拼接标记。'),line,bodyPreview);
        options.append(versions);
      }
      options.append(el('b',r.conflicts.includes(key)?'来源值有冲突':'逐页记录'));
      const old=Array.from(initial);
      if(key==='科普')for(const s of r.seams){
        const label='第 '+(s['页']+1)+' 页 · '+s['状态']+' · 重叠 '+s['重叠']+' 字';
        const part=data.options[s['页']]?.value;
        const joined=data.overlap?.original??initial;
        const offset=Array.from(joined).slice(0,s['位置']).join('').length;
        if(s['状态']==='未连接'&&part&&joined.startsWith(part,offset)){
          const jump=action(options,(data.overlap?'定位初读接缝':'定位接缝')+' · 第 '+(s['页']+1)+' 页',()=>{
            if(bodyPreview&&draft.value!==joined){
              const mark=el('mark',part);
              originalText.replaceChildren(joined.slice(0,offset),mark,joined.slice(offset+part.length));
              bodyPreview.open=true;
              mark.scrollIntoView({block:'nearest'});
              return;
            }
            if(draft.value!==joined)throw Error('正文已变，请对照逐页记录。');
            draft.focus();draft.setSelectionRange(offset,offset+part.length);
          });
          jump.classList.add('fieldSeam');
        }else options.append(el('small',label));
      }
      for(const o of data.options){
        const box=el('section','',o.index===selected?'activePage':'');
        const actions=el('div','','fieldBtns');box.append(actions);
        action(actions,'第 '+(o.index+1)+' 页'+(o.row_warning?' · 可能漏字':''),()=>show(o.index));
        if(o.value){
          action(actions,'选用',()=>set(o.value));
          if(key==='科普'){
            action(actions,'追加到末尾',()=>set([draft.value,o.value].filter(Boolean).join('\n')));
            action(actions,'插入到开头',()=>set([o.value,draft.value].filter(Boolean).join('\n')));
          }
        }
        const diff=el('pre');
        const letters=Array.from(o.value||'未读到');
        let prefix=0,suffix=0;
        const limit=Math.min(old.length,letters.length);
        while(prefix<limit&&letters[prefix]===old[prefix])prefix++;
        while(prefix+suffix<limit&&letters.at(-1-suffix)===old.at(-1-suffix))suffix++;
        if(o.value&&prefix+suffix===letters.length&&letters.length<old.length){
          const missing=old.slice(prefix,old.length-suffix).join('');
          box.append(el('small',missing===' '?'此页初读少一个空格':'此页初读比当前值少 '+(old.length-letters.length)+' 字'));
        }
        for(const [i,ch] of letters.slice(0,2048).entries()){
          if(o.value&&i<letters.length-suffix&&ch!==old[i])diff.append(el('mark',ch));
          else diff.append(ch);
        }
        if(letters.length>2048)diff.append(letters.slice(2048).join(''));
        box.append(diff);options.append(box);
      }
      for(const t of data.terms.filter(t=>t.enabled))action(options,'词典建议 · '+t.value,()=>set(t.value));
      if(data.source)action(options,'将建议值登记到词典',async()=>{
        if(!confirm('仅用于同一类别、编号、版本、变体及字段。记录“'+data.source+'”到“'+draft.value+'”吗？'))return;
        await terms(r,'add',{field:key,page:selected,value:draft.value});
        if(live(n))await show(selected);
      });
    }
    show().catch(e=>{if(modal.open)notice.textContent=e.message});
  }
  function checkNames(queue,onReturn){
    if(Object.keys(changes()).length||window.saveQueue.size||[...window.unsavedReview].some(x=>x.isConnected))
      throw Error('请先保存当前修改，再集中核名。');
    const host=open('集中核名'),modal=dialog,status=notice,close=modal.querySelector('header button');
    if(onReturn)modal.addEventListener('close',onReturn,{once:true});
    host.className='nameCheck';
    let index=0,count=0,saving=false,changed=false,lastSaved=null,adoptAfter=0;
    const receipt=el('div','','nameReceipt');
    close.before(receipt);
    const undo=action(receipt,'撤销上次保存',async()=>{
      if(!lastSaved||saving||changed||!modal.open)return;
      const saved=lastSaved;
      status.textContent='';
      saving=true;close.disabled=host.inert=true;
      try{
        const card=await call('/api/review/name-check',{...saved.ref,op:'undo',token:saved.token});
        if(!modal.open)return;
        // Bring the restored record back without replaying intervening skips.
        queue.splice(saved.index,1);
        queue.splice(--index,0,card);
        lastSaved=null;count--;updateName(card);show();
      }finally{
        saving=close.disabled=host.inert=false;
      }
    });
    undo.id='nameUndo';
    const previous=el('span');
    receipt.prepend(previous);
    // Holding a key or double-clicking must not act on the following record.
    modal.addEventListener('keydown',e=>{
      if(e.repeat&&(e.key==='Enter'||e.key===' ')&&e.target.closest('button'))e.preventDefault();
    },true);
    modal.addEventListener('click',e=>{
      if(e.detail>1&&e.target.closest('button'))e.stopImmediatePropagation();
    },true);
    function leave(){
      return !saving&&(!changed||confirm('放弃本条未保存的名称？'));
    }
    close.onclick=()=>{if(leave())modal.close()};
    modal.oncancel=e=>{if(!leave())e.preventDefault()};
    function dirty(value){
      changed=value;
      undo.disabled=changed||saving;
      if(value)window.unsavedReview.add(modal);
      else window.unsavedReview.delete(modal);
    }
    modal.addEventListener('close',()=>dirty(false));
    function show(){
      const r=queue[index],n=++serial;
      const live=()=>modal.open&&serial===n;
      status.textContent='';
      dirty(false);
      receipt.hidden=!lastSaved;
      previous.textContent=lastSaved?'已保存「'+lastSaved.word+'」':'';
      host.replaceChildren();
      modal.scrollTop=0;
      if(!r){
        host.append(el('h3','本轮核名结束'),el('p','已保存名称 '+count+' 条，跳过 '+(queue.length-count)+' 条。未确认任何条目。'));
        action(host,'返回校对',()=>modal.close(),'primary').focus();
        return;
      }
      const currentName=r.fields[0][1];
      const info=el('div','','nameSummary');
      info.append(el('b',(index+1)+' / '+queue.length+'　'+r.title_issue),
        el('span',[r.kind,r.number,r.range].filter(Boolean).join(' · ')));
      host.append(info,el('p','当前名称　'+(currentName||'未填写'),'nameCurrent'));
      if(r.flags.some(f=>f.includes('同编号')))host.append(el('p','同编号有不同记录。请对照每一页，修改名称不会合并条目。','fieldNotice'));
      const pages=el('div','','namePages'),choices=el('div','','fieldBtns nameChoices');
      const form=el('div','','nameEdits'),buttons=el('div','','fieldBtns');
      const input=el('input');
      input.type='text';input.maxLength=64;input.autocomplete='off';
      input.setAttribute('aria-label','核对后的名称');input.placeholder='选用上方候选，或对照原图输入';
      const skip=action(buttons,'跳过',()=>{if(leave()){index++;show()}});
      async function commit(){
        if(saving||!live()||!changed)return;
        status.textContent='';
        saving=true;undo.disabled=close.disabled=skip.disabled=save.disabled=input.disabled=true;choices.inert=true;
        try{
          const card=await call('/api/review/name-check',{...identity(r),op:'save',value:input.value.trim()});
          if(!live())return;
          lastSaved=card.undo_name?{index,token:card.undo_name,ref:identity(card),word:card.fields[0][1]}:null;
          delete card.undo_name;
          dirty(false);count++;updateName(card);index++;
        }finally{
          saving=false;close.disabled=skip.disabled=input.disabled=false;choices.inert=false;
          save.disabled=!changed;
          undo.disabled=changed;
        }
        show();
      }
      const save=action(buttons,'保存名称并继续',commit,'primary');
      save.id='nameSave';save.disabled=true;input.disabled=true;
      function syncAdopt(){
        const pending=performance.now()<adoptAfter;
        for(const button of choices.querySelectorAll('.nameAdopt'))button.disabled=changed||pending;
      }
      function edit(){
        dirty(!!input.value);
        save.disabled=!input.value.trim()||input.value.trim()===currentName;
        syncAdopt();
      }
      let typed=false;
      input.oninput=()=>{typed=true;edit()};
      form.append(input,buttons);
      host.append(pages,choices,form,el('small','只保存当前名称，仍需单独确认。不会写入素材库或修改原始读数。'));
      pages.append(el('p','正在核对来源页…'));
      const request=op=>call('/api/review/name-check',{...identity(r),op});
      request('preview').then(async data=>{
        if(!live())return;
        const values=new Set(),images=[];
        let gap=false;
        pages.replaceChildren();
        for(const [i,p] of data.pages.entries()){
          const tile=el('figure'),img=el('img');
          img.alt='第 '+(i+1)+' 页标题原图';img.src='data:image/png;base64,'+p.image;
          images.push(img.decode());
          tile.append(el('figcaption','第 '+(i+1)+' 页 · '+(p.tab||'原图')),img,
            el('small','初读　'+(p.initial||'未读出')+(p.reading?'　／　'+(p.hint?'仅供对照':'复读')+'　'+p.reading:'')));
          pages.append(tile);
          if(p.reading)values.add(p.reading);
          if(p.gap){
            gap=true;
            const {original,letters,position}=p.gap;
            for(const ch of letters)values.add(original.slice(0,position)+ch+original.slice(position));
          }
        }
        await Promise.all(images);
        if(!live())return;
        if(!images.length)throw Error('未找到原图，请回到校对页逐条检查。');
        values.delete(currentName);
        if(values.size){
          const hint=gap?'候选按字码排列，请核对笔画。':values.size>1?'各页读数不同，请逐页核对。':'';
          choices.append(el('small',hint+'点名称可先编辑，点「采用并继续」直接保存。'+
            (values.size>1?'← → 切换候选，':'聚焦候选后，')+'Shift + Enter 采用。'));
        }
        for(const word of values){
          const group=el('div','','nameOption');
          choices.append(group);
          const choice=action(group,'',()=>{
            if(!live()||saving)return;
            if(typed&&input.value&&input.value!==word&&!confirm('用所选候选替换手动输入的名称？'))return;
            typed=false;input.value=word;edit();save.focus();
          },'nameChoice');
          const before=Array.from(currentName),after=Array.from(word);
          let first=0,last=0;
          while(first<before.length&&before[first]===after[first])first++;
          while(last+first<Math.min(before.length,after.length)&&before.at(-1-last)===after.at(-1-last))last++;
          choice.append(after.slice(0,first).join(''),el('mark',after.slice(first,after.length-last).join('')),
            after.slice(after.length-last).join(''));
          choice.setAttribute('aria-label',word);
          choice.title='填入编辑框，暂不保存';
          const adopt=el('button','采用并继续','nameAdopt');
          adopt.type='button';
          adopt.setAttribute('aria-label','采用「'+word+'」并继续');
          choice.setAttribute('aria-keyshortcuts','Shift+Enter');
          choice.onkeydown=e=>{
            if(e.isComposing||e.ctrlKey||e.altKey||e.metaKey||!live())return;
            if(e.shiftKey&&e.key==='Enter'){
              e.preventDefault();
              if(!e.repeat&&!changed)adopt.click();
            }else if(!e.shiftKey&&(e.key==='ArrowLeft'||e.key==='ArrowRight')){
              e.preventDefault();
              const neighbor=e.key==='ArrowLeft'?group.previousElementSibling:group.nextElementSibling;
              neighbor?.querySelector('.nameChoice')?.focus();
            }
          };
          adopt.onclick=async event=>{
            if(!live()||saving||changed||input.value||input.disabled)return;
            // Browsers can reset click detail when the target DOM node changes.
            if(event.detail)adoptAfter=performance.now()+400;
            input.value=word;typed=false;edit();
            try{await commit()}
            catch(e){
              if(live()){
                adoptAfter=0;
                status.textContent=e.message;
                input.focus();
              }
            }
          };
          group.append(adopt);
        }
        input.disabled=false;
        if(performance.now()<adoptAfter){
          syncAdopt();
          setTimeout(()=>{if(live())syncAdopt()},Math.ceil(adoptAfter-performance.now())+1);
        }
        (choices.querySelector('button')||input).focus({preventScroll:true});
      }).catch(e=>{
        if(!live())return;
        status.textContent=e.message||'原图不可用，请回到校对页逐条检查。';
        pages.replaceChildren();
        action(pages,'重新核对原图',show);
      });
    }
    show();
  }
  function menu(){
    const host=open('校对工具'),r=current(),rows=items();
    host.append(el('b','本批进度'));
    for(const [label,list] of [['已抽查',rows.filter(r=>r.sampled)],['已暂存',rows.filter(r=>r.held)],
        ['已确认',rows.filter(r=>r.status==='已确认')]])host.append(el('p',label+'　'+list.length+' / '+rows.length));
    host.append(el('p','按类别固定抽取至少一条、约 10% 无疑点记录。抽查标记与确认分开保存。'));
    const names=rows.filter(x=>x.title_issue&&!x.has_draft&&!x.held&&!x.binding&&x.status==='待校对');
    if(names.length){
      action(host,'集中核名 · '+names.length,()=>checkNames(names),'primary').id='checkNames';
      host.append(el('small','全批次中仍缺字、缺名或复读不一致的记录。已有手改、草稿、暂存或关联的条目请单独核对。'));
    }
    if(r)action(host,'管理更正词典',()=>dictionary(r));
    if(rows.length)action(host,'离线协作 · 试用',async()=>{
      if(Object.keys(changes()).length||window.saveQueue.size||[...window.unsavedReview].some(e=>e.isConnected))
        throw Error('请先保存当前修改，再核对协作差异。');
      const area=open('离线协作 · 试用');
      await collaborationDesk({area,el,action,call,refresh,batch:rows[0].batch});
    });
    action(host,'素材整理与录入记录',async()=>{
      if(Object.keys(changes()).length)throw Error('请先保存当前修改');
      dialog.close();await openAssets({items,refresh,call});
    });
    action(host,'打开项目库',()=>{
      if(Object.keys(changes()).length)throw Error('请先保存当前修改，再归档批次。');
      dialog.close();window.openProjectArchive();
    });
    batchReceipt(host);
    host.append(el('h3','操作计时'));
    const session=clock.report();
    if(session){
      const seconds=t=>(t/1000).toFixed(2)+' 秒';
      const state=el('div','','timingResult');
      state.append(el('b',session.task+' · '+(session.stopped?'已结束':'计时中')+' · 共 '+seconds(session.wall)),
        el('p','前台非等待 '+seconds(session.front)+' · 请求等待 '+seconds(session.waiting)+' · 离开窗口 '+seconds(session.outside)),
        el('p','鼠标点击 '+session.clicks+' · 按键 '+session.keys+' · 请求 '+session.calls+' · 离开 '+session.exits+' 次'),
        el('p',Object.entries(session.steps).map(([k,n])=>k+' '+n).join(' · ')||'尚无操作'));
      host.append(state);
      if(!session.stopped)action(host,'结束计时',()=>{clock.stop();menu()}).id='clockStop';
      action(host,'删除计时',()=>{clock.clear();menu()}).id='clockDelete';
      host.append(el('p','数字截至打开面板时。离开窗口优先计入离开时长。校对、素材库和项目的数据请求重叠只计一次。前台非等待含阅读和停顿。'));
    }else{
      host.append(el('p','仅在本页统计操作类别、次数和用时，不记录输入内容。刷新即清除。'));
      const options=el('select');options.setAttribute('aria-label','计时任务');
      for(const task of clock.tasks)options.add(new Option(task,task));
      host.append(options);
      action(host,'开始计时',()=>{
        clock.start(options.value,document.hidden||!document.hasFocus());dialog.close();
      }).id='clockStart';
    }
  }
  async function dictionary(r){
    const res=await terms(r,'list');
    const host=open('更正词典');
    host.append(el('p','只在字段核对时提示。不会修改原始 OCR、影响素材库推荐或改写已确认条目。'));
    if(!res.terms.length)host.append(el('p','暂无词条'));
    for(const t of res.terms){
      const line=el('div','','fieldBtns');
      line.append(el('span',t.scope.filter(Boolean).join(' · ')+'　'+t.from+' → '+t.value));
      action(line,t.enabled?'停用':'启用',async()=>{await terms(r,'toggle',{term:t.id});await dictionary(r)});
      action(line,'移除',async()=>{await terms(r,'remove',{term:t.id});await dictionary(r)});
      host.append(line);
    }
    if(res.terms.length)action(host,'清空词典',async()=>{
      if(!confirm('清空全部 '+res.terms.length+' 条本地词典记录？'))return;
      await terms(r,'clear',{count:res.terms.length});await dictionary(r);
    },'danger');
  }
  return {filter,mark,schedule,flush,clean,cancel,recover,inspect,menu,undo,canUndo,checkNames};
}
