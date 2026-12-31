// Local file only. Never pass the video, its path, sound or unselected frames to Flask.
(()=>{
  const S=RecordingSamples, dialog=$('recordingDialog'), video=$('recVideo'), picker=$('recordingFile');
  const list=$('recList'), status=$('recStatus'), progress=$('recProgress');
  const from=$('recFrom'),to=$('recTo'),{maxBytes,groupSize}=S;
  const museum=$('recMuseum'),hint=$('recHint'),defaultHint=hint.textContent;
  const review=$('recReview'),defaultReview=review.textContent,selectAll=$('recSelectAll');
  const excludedTimes=new Set();
  let grouped=false;
  const sample=document.createElement('canvas'),thumb=document.createElement('canvas');
  sample.width=S.width;sample.height=S.height;thumb.width=320;
  const ctx=sample.getContext('2d',{willReadFrequently:true});
  let session=0,url='',items=[],task=null,posting=false,duration=0,ready=false,seekable=false;
  const notice=(text,bad=false)=>{status.textContent=text;status.classList.toggle('problem',bad);};
  let skipped=[],nextGap=0;
  const gaps=()=>S.gaps(skipped.filter(inRange));
  let issues=[],nextIssue=0,scanJob=null;
  function locate(item){
    const row=$('recPick'+item.ms)?.closest('.recItem');
    for(const el of list.querySelectorAll('.recTarget'))el.classList.remove('recTarget');
    row?.classList.add('recTarget');
    row?.scrollIntoView({block:'nearest'});
    jump(item.ms);
  }
  function inspect(group,index){
    const item=group.warning||group.items[0];
    locate(item);
    const reason=group.warning?'疑似通知，已禁用勾选。可在附近手动补选。':
      group.missing.length?'当前可选画面未见'+group.missing.join('、')+'页，可在附近检查或补选。':'逐页查看同一标题下的基础和科普资料。';
    notice('第 '+(index+1)+' 组 · '+S.clock(group.items[0].ms)+' 至 '+S.clock(group.end)+'。'+reason,!!group.warning);
  }
  $('recIssue').onclick=()=>{
    if(blocked()||!issues.length)return;
    const [group,index]=issues[nextIssue++%issues.length];
    inspect(group,index);
  };
  function headers(){
    const first=new Map();
    issues=[];
    const groups=grouped?S.groupPages(items.filter(x=>inRange(x.ms))):[];
    for(const [index,group] of groups.entries()){
      const button=document.createElement('button'),count=document.createElement('span'),status=document.createElement('span');
      const ignored=group.items.every(x=>x.excluded);
      const problem=!ignored&&(group.warning||group.missing.length);
      button.className='recGroup'+(group.warning?' problem':'');
      count.textContent='第 '+(index+1)+' 组 · '+group.items.length+' 页';
      status.textContent=ignored?'已排除':group.warning?'遮挡 · 回看':group.missing.length?'核对'+group.missing.join('、'):
        group.first.page?'基础与科普':'手选画面';
      button.append(count,status);
      button.onclick=()=>inspect(group,index);
      first.set(group.items[0],button);
      if(problem)issues.push([group,index]);
    }
    issues.sort(([a],[b])=>Number(!!b.warning)-Number(!!a.warning));
    $('recIssue').hidden=!issues.length;
    const warnings=issues.filter(([g])=>g.warning).length;
    $('recIssue').textContent=warnings?'回看遮挡 '+warnings+' · 缺页待核 '+(issues.length-warnings):'核对缺页（'+issues.length+'）';
    return first;
  }
  function switchFrame(item){
    run(async signal=>{
      const ms=item.alternative;
      if(!inRange(item.ms)||!inRange(ms)||excludedTimes.has(ms)||items.some(x=>x.ms===ms))
        throw Error('该备选帧不在范围内、已被排除或已在列表中。');
      await seek(ms,signal);check(signal);
      const sample=read(ms);
      sample.page=S.museumPage(sample);
      if(S.obstructed(sample)||!S.samePage(item.sample,sample))throw Error('备选画面有变化，请回看或手动保留。');
      const digest=await capture(null);check(signal);
      const thumb=preview();
      Object.assign(item,{ms,sample,digest,thumb,alternative:item.ms,swapped:!item.swapped,selected:false});
      render();
      $('recPick'+ms)?.scrollIntoView({block:'nearest'});
      notice('已切换至 '+S.clock(ms)+'，请核对后勾选。也可切回上一帧。');
    });
  }
  const chosen=()=>items.filter(x=>x.selected);
  const time=()=>Math.max(0,Math.floor((video.currentTime||0)*1000));
  const inRange=ms=>!seekable||(ms>=Math.round(from.valueAsNumber*1000)&&
    ms<Math.round(to.valueAsNumber*1000)&&from.valueAsNumber>=0&&Math.round(to.valueAsNumber*1000)<=duration);
  const blocked=()=>!!task||posting;
  const available=()=>items.filter(item=>inRange(item.ms)&&!item.excluded&&!item.warning);
  function buttons(){
    const lock=blocked()||!ready;
    for(const id of ['recPrev','recNext','recFrom','recTo','recIn','recOut','recScan','recMuseum','recEnd'])
      $(id).disabled=lock||!seekable;
    $('recKeep').disabled=lock;
    $('recLoad').disabled=lock||!seekable;
    const paused=canSaveScan();
    $('recSave').hidden=(!items.length&&!paused)||!seekable;
    $('recSave').disabled=lock||(!paused&&!items.some(x=>inRange(x.ms)));
    $('recSave').textContent=paused?'保存暂停进度':'保存选帧进度';
    $('recIssue').disabled=lock;
    $('recScan').textContent=scanJob?.key===scanKey()?
      (scanJob.offset===scanJob.total?'继续核对画面':'继续分析（'+Math.floor(scanJob.offset/scanJob.total*100)+'%）'):
      museum.checked?'查找基础与科普页':'查找稳定画面';
    $('recClose').disabled=posting;
    const missed=gaps().length;
    $('recGap').hidden=!missed;
    $('recGap').disabled=lock||!seekable||!missed;
    $('recGap').textContent='回看未选片段（'+missed+'）';
    const count=chosen().length;
    $('recCount').textContent=grouped&&items.length?list.querySelectorAll('.recGroup').length+' 组 · '+items.length+' 帧':'候选画面 '+items.length;
    const remaining=available().length;
    $('recAll').disabled=lock||(!remaining&&!count);
    $('recAll').textContent=grouped?(count?'清空选择':'勾选前 '+Math.min(groupSize,remaining)+' 张'):
      count&&count===remaining?'清空选择':'全选';
    selectAll.hidden=!grouped||remaining<=groupSize;
    selectAll.disabled=lock||count===remaining;
    selectAll.textContent='勾选全部可选帧（'+remaining+'）';
    review.textContent=grouped?'点缩略图核对隐私。每组最多 16 张、96 MiB，停止保留已加入的组。':defaultReview;
    $('recAdd').disabled=lock||count===0||chosen().some(x=>!inRange(x.ms));
    $('recAdd').textContent=count?(grouped&&count>groupSize?'分批加入（':'加入待处理（')+count+'）':'加入待处理';
    list.inert=blocked();
  }
  function render(){
    items.sort((a,b)=>a.ms-b.ms);
    list.replaceChildren();
    const heading=headers();
    for(const item of items){
      if(heading.has(item))list.append(heading.get(item));
      const row=document.createElement('div'),button=document.createElement('button');
      const img=document.createElement('img'),label=document.createElement('label');
      const box=document.createElement('input'),when=document.createElement('span'),info=document.createElement('small');
      row.className='recItem';button.className='recThumb';
      when.className='recStamp';when.textContent=S.clock(item.ms);
      box.type='checkbox';box.disabled=!!item.warning||!inRange(item.ms);box.checked=item.selected;box.id='recPick'+item.ms;
      label.htmlFor=box.id;
      info.textContent=!inRange(item.ms)?'范围外':item.warning?'疑似通知 · 暂停后手选':item.excluded?'已排除 · 可重选':item.manual?'手动保留':
        item.brief?(item.sample.page||'图鉴')+' · 短停待核':(item.sample.page||'稳定')+' '+((item.to-item.from)/1000).toFixed(2)+' 秒';
      button.setAttribute('aria-label','回看 '+when.textContent);
      button.disabled=!seekable;
      if(item.warning)button.textContent='回看';
      else {img.src=item.thumb;img.alt='';button.append(img);}
      label.append(when,info);
      box.onchange=()=>{
        item.selected=box.checked;
        if(grouped){
          item.excluded=!box.checked;
          if(item.excluded)excludedTimes.add(item.ms);else excludedTimes.delete(item.ms);
          notice((item.excluded?'已排除 ':'已选回 ')+S.clock(item.ms)+'。请检查是否含私人内容。');
          const scroll=list.scrollTop;
          render();list.scrollTop=scroll;
          $(box.id)?.focus({preventScroll:true});
          return;
        }
        buttons();
      };
      button.onclick=()=>{
        jump(item.ms);
        if(item.warning)notice('疑似有通知或遮挡。请另找干净画面，暂停后点「保留当前帧」。',true);
      };
      row.append(box,button,label);
      if(grouped&&inRange(item.ms)&&item.alternative!==undefined&&!item.warning&&!item.excluded&&inRange(item.alternative)&&
         !excludedTimes.has(item.alternative)&&!items.some(x=>x.ms===item.alternative)){
        const change=document.createElement('button');
        change.className='recAlt';
        change.textContent=item.swapped?'还原主帧':'换一帧';
        change.title='切换到 '+S.clock(item.alternative)+'，切换后需重新勾选';
        change.onclick=()=>switchFrame(item);
        row.append(change);
      }
      list.append(row);
    }
    buttons();
  }
  function jump(ms){
    if(blocked()||!seekable)return;
    video.pause();video.currentTime=Math.max(0,Math.min(duration-1,ms))/1000;
  }
  function check(signal){
    if(signal.aborted)throw new DOMException('操作已取消','AbortError');
  }
  function seek(ms,signal){
    check(signal);
    if(!video.seeking&&video.readyState>=2&&Math.abs(time()-ms)<=1)return Promise.resolve();
    return new Promise((resolve,reject)=>{
      const finish=error=>{
        clearTimeout(deadline);
        signal.removeEventListener('abort',stop);
        video.removeEventListener('seeked',done);
        video.removeEventListener('error',fail);
        if(error)reject(error);else resolve();
      };
      const fail=()=>finish(Error('无法读取 '+S.clock(ms)+'，请缩短区段或改用手动选帧。'));
      const stop=()=>finish(new DOMException('已停止','AbortError'));
      const done=()=>{
        if(video.seeking)return;
        if(video.readyState<2||Math.abs(time()-ms)>35)return fail();
        finish();
      };
      const deadline=setTimeout(fail,6000);
      video.addEventListener('seeked',done);
      video.addEventListener('error',fail);
      signal.addEventListener('abort',stop,{once:true});
      try{video.currentTime=ms/1000;}catch{fail();}
    });
  }
  function validSize(w,h){
    return w>0&&h>0&&w*h<=4096*2160&&Math.max(w,h)<=4096;
  }
  function read(ms){
    if(!validSize(video.videoWidth,video.videoHeight))throw Error('画面尺寸异常或超过 4K。');
    if(video.readyState<2||video.seeking)throw Error('画面还在载入，请暂停后重试。');
    ctx.drawImage(video,0,0,S.width,S.height);
    return S.describe(ctx.getImageData(0,0,S.width,S.height).data,ms);
  }
  function preview(){
    thumb.height=Math.max(1,Math.min(480,Math.round(thumb.width*video.videoHeight/video.videoWidth)));
    thumb.getContext('2d').drawImage(video,0,0,thumb.width,thumb.height);
    return thumb.toDataURL('image/jpeg',.86);
  }
  async function capture(expected){
    const canvas=document.createElement('canvas');
    try{
      canvas.width=video.videoWidth;canvas.height=video.videoHeight;
      const plane=canvas.getContext('2d',{willReadFrequently:true});
      plane.drawImage(video,0,0);
      if(expected!==undefined){
        if(!window.crypto?.subtle)throw Error('无法核对完整画面，请手动保留所需帧。');
        const pixels=plane.getImageData(0,0,canvas.width,canvas.height).data;
        const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',pixels));
        if(expected===null)return digest;
        if(!digest.every((byte,i)=>byte===expected[i]))
          throw Error('原尺寸画面与预览不一致，未导入。请手动保留该帧。');
      }
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
      if(!blob)throw Error('无法导出画面，请检查内存或减小录屏分辨率。');
      return blob;
    }finally{canvas.width=canvas.height=0;}
  }
  function showPhase(text,value,total){
    $('recPhase').textContent=text;
    progress.max=total;progress.value=value;
  }
  async function run(fn){
    if(blocked()||!ready)return;
    const owner=session;
    const controller=new AbortController();
    task=controller;
    video.pause();video.controls=false;video.inert=true;
    $('recBusy').hidden=false;$('recStop').hidden=false;
    showPhase('准备画面…',0,1);buttons();
    try{await fn(controller.signal);}
    catch(e){
      if(owner===session)notice(e.name==='AbortError'?'已停止，保留上一次的选择。':e.message,true);
    }finally{
      controller.abort();
      if(owner===session){
        task=null;posting=false;video.inert=false;video.controls=true;
        $('recBusy').hidden=true;buttons();
      }
    }
  }
  // Explicit local file. No filenames, paths, video, thumbnails or OCR results.
  // Read the whole source in fixed-size blocks so a change outside the chosen
  // interval is detected without allocating a multi-gigabyte buffer.
  const hex=bytes=>Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');
  async function fingerprint(file,signal){
    if(!window.crypto?.subtle)throw Error('当前环境无法校验录屏，请保留原文件并重新选帧。');
    const block=8*1024*1024;
    const list=new Uint8Array(Math.ceil(file.size/block)*32);
    for(let pos=0;pos<file.size;pos+=block){
      check(signal);
      showPhase('核对本机录屏 · '+Math.floor(pos*100/file.size)+'%',pos,file.size);
      const part=await file.slice(pos,pos+block).arrayBuffer();
      list.set(new Uint8Array(await crypto.subtle.digest('SHA-256',part)),pos/block*32);
    }
    check(signal);
    return hex(new Uint8Array(await crypto.subtle.digest('SHA-256',list)));
  }
  const canSaveScan=()=>scanJob?.offset>0&&scanJob.key===scanKey();
  const hash=async bytes=>hex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)));
  // Detect accidental changes to timing, choices or the pause cursor. The file
  // is not a trusted source. Check the original recording and decode it again.
  const seal=({seal,...data})=>hash(new TextEncoder().encode(JSON.stringify(data)));
  $('recSave').onclick=()=>run(async signal=>{
    const file=picker.files[0];
    const kept=items.filter(x=>inRange(x.ms));
    const state={version:1,grouped,duration,start:Math.round(from.valueAsNumber*1000),end:Math.round(to.valueAsNumber*1000),
      size:file.size,skipped:skipped.filter(inRange),frames:[]};
    for(const x of kept){
      const frame={ms:x.ms,from:x.from??x.ms,to:x.to??x.ms,manual:!!x.manual,
        selected:!!x.selected,excluded:!!x.excluded,warning:!!x.warning,brief:!!x.brief};
      if(grouped&&!x.warning&&x.alternative!==undefined&&inRange(x.alternative)&&!excludedTimes.has(x.alternative)){
        frame.alternative=x.alternative;frame.swapped=!!x.swapped;
      }
      if(x.manual){
        await seek(x.ms,signal);check(signal);
        const digest=await capture(null);check(signal);
        const pixels=await capture(digest);check(signal);
        const equal=await Promise.all([pixels,x.manual].map(async blob=>
          hex(new Uint8Array(await crypto.subtle.digest('SHA-256',await blob.arrayBuffer())))));
        if(equal[0]!==equal[1])throw Error('手选帧无法精确定位，请暂停后重新保留。');
        frame.digest=hex(digest);
      }else frame.digest=hex(x.digest);
      state.frames.push(frame);
    }
    state.source=await fingerprint(file,signal);check(signal);
    if(canSaveScan()){
      state.version=2;
      state.scan=await S.checkpoint(scanJob,bytes=>{check(signal);return hash(bytes);});
      state.seal=await seal(state);
      check(signal);
    }
    S.validateState(state,duration,file.size);
    const blob=new Blob([JSON.stringify(state)],{type:'application/json'});
    if(blob.size>256*1024)throw Error('进度过大，请缩小范围后再保存。');
    const link=document.createElement('a');
    link.href=URL.createObjectURL(blob);
    link.download='CutoutLab-选帧进度.json';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    notice(state.scan?'已请求保存暂停位置和现有选择。请确认进度文件下载完成，保留原录屏。':
      '已请求保存 '+kept.length+' 张候选的时间点与选择。请保留原录屏和进度文件。');
  });
  $('recLoad').onclick=()=>{if(!blocked())$('recFile').click();};
  $('recFile').onchange=()=>{
    const saved=$('recFile').files[0];$('recFile').value='';
    if(!saved||!dialog.open||blocked())return;
    if((items.length||scanJob)&&!window.confirm('用保存的进度替换当前候选和暂停的分析？已加入的图片保留在待处理列表。'))return;
    run(async signal=>{
      const file=picker.files[0];
      if(saved.size>256*1024)throw Error('选帧进度过大，请选择原始进度文件。');
      let state;
      try{state=JSON.parse(await saved.text());}
      catch{throw Error('无法读取选帧进度，请检查文件。');}
      check(signal);
      S.validateState(state,duration,file.size);
      if(state.scan){
        if(!window.crypto?.subtle||state.seal!==await seal(state))throw Error('暂停进度内容已变化，未恢复。');
        if(state.scan.museum&&Math.abs(video.videoWidth/video.videoHeight-16/9)>.02)
          throw Error('图鉴分析需要 16∶9 录屏，未恢复。');
      }
      check(signal);
      const signature=await fingerprint(file,signal);check(signal);
      if(state.source!==signature)throw Error('录屏内容已变，未恢复。请打开保存进度时的原录屏。');
      const restored=[];
      let bytes=0;
      for(const frame of state.frames){
        const {ms}=frame;
        showPhase('复核候选 '+(restored.length+1)+' / '+state.frames.length,restored.length+1,state.frames.length);
        await seek(ms,signal);check(signal);
        const sample=read(ms);
        if(state.grouped)sample.page=S.museumPage(sample);
        const digest=await capture(null);check(signal);
        if(hex(digest)!==frame.digest)throw Error(S.clock(ms)+' 画面与原进度不一致，未恢复。');
        const warning=frame.warning||state.grouped&&S.obstructed(sample);
        const manual=frame.manual&&!warning?await capture(digest):null;
        check(signal);
        bytes+=manual?.size||0;
        if(bytes>maxBytes)throw Error('手选帧超过容量限制，未恢复。');
        restored.push({ms,sample,digest,thumb:warning?null:preview(),manual,warning,from:frame.from,to:frame.to,
          alternative:frame.alternative,swapped:frame.swapped,
          excluded:frame.excluded,brief:frame.brief,selected:!warning&&!frame.excluded&&frame.selected});
      }
      let pending=null;
      if(state.scan){
        let count=0;
        const total=state.scan.pages.length+(state.scan.active?.refs.length||0);
        pending=await S.reopen(state,async ms=>{
          showPhase('核对暂停画面 '+S.clock(ms),++count,total);
          await seek(ms,signal);check(signal);
          return read(ms);
        },hash,entry=>verifyPage(entry,signal));
      }
      check(signal);
      grouped=state.grouped;museum.checked=state.scan?.museum??grouped;mode();
      from.value=String(state.start/1000);to.value=String(state.end/1000);
      scanJob=pending?{...pending,key:scanKey()}:null;
      items=restored;skipped=state.skipped;nextIssue=nextGap=0;
      excludedTimes.clear();
      for(const x of items)if(x.excluded)excludedTimes.add(x.ms);
      render();list.scrollTop=0;
      notice(pending?'已恢复暂停位置。点「'+$('recScan').textContent+'」接着查找，尚未加入图片。':
        '已恢复 '+items.length+' 张候选。请核对隐私和已加入的图片，避免重复导入。');
    });
  };
  const scanKey=()=>[session,duration,from.valueAsNumber,to.valueAsNumber,museum.checked].join('|');
  $('recScan').onclick=()=>run(async signal=>{
    const start=Math.round(from.valueAsNumber*1000),end=Math.round(to.valueAsNumber*1000);
    const layout=museum.checked;
    if(layout&&Math.abs(video.videoWidth/video.videoHeight-16/9)>.02)
      throw Error('图鉴试用仅适合 16∶9 全屏录制，请取消勾选或手动选帧。');
    const times=S.times(start,end,duration,layout);
    // Keep the unfinished hold across a pause. Never combine different ranges or files.
    const key=scanKey();
    if(scanJob?.key!==key)scanJob={key,groups:new S.Holds(layout),offset:0,total:times.length,verified:new Map()};
    const job=scanJob;
    try{
      await collect(job,layout,times,start,end,signal);
    }catch(error){
      if(scanJob===job&&job.offset>0){
        if(error.name==='AbortError')
          throw Error('已停止。可继续分析或保存暂停进度，下次打开原录屏接着查找。');
        throw Error(error.message+' 暂停位置已保留，可重试或保存进度。');
      }
      if(scanJob===job)scanJob=null;
      throw error;
    }
  });
  async function verifyPage(entry,signal){
    const digest=await capture(null);check(signal);
    return {...entry,ms:entry.sample.ms,digest,thumb:entry.warning?null:preview(),selected:false};
  }
  async function collect(job,layout,times,start,end,signal){
    const {groups}=job;
    let begin=performance.now();
    for(let i=job.offset;i<times.length&&!groups.truncated;i++){
      const ms=times[i];
      showPhase('分析 '+S.clock(ms)+' · '+(i+1)+' / '+times.length,i+1,times.length);
      await seek(ms,signal);check(signal);
      groups.add(read(ms));job.offset=i+1;
      if(groups.truncated)break;
      if(performance.now()-begin>120000)throw Error('单段耗时超过两分钟，已停止。请缩短区段。');
      // Renew the time budget every two minutes without splitting a hold.
      if((i+1)*S.step%S.limit===0)begin=performance.now();
    }
    groups.finish();
    if(layout&&groups.brief.length){
      let n=0;
      await groups.checkBrief(async ms=>{
        showPhase('复查短暂停留 '+S.clock(ms),++n,groups.brief.length*3);
        await seek(ms,signal);check(signal);
        return read(ms);
      });
    }
    // Preserve manual picks and previous selections within this interval only.
    const keep=items.filter(x=>x.ms>=start&&x.ms<end&&(x.manual||x.selected||x.swapped));
    const fresh=[];
    for(const [i,entry] of groups.pages.entries()){
      const ms=entry.sample.ms;
      if(keep.some(x=>x.ms===ms||x.swapped&&x.alternative===ms))continue;
      if(keep.length+fresh.length>=groups.cap){groups.truncated=true;break;}
      if(job.verified.has(ms)){fresh.push(job.verified.get(ms));continue;}
      showPhase('核对画面 '+(i+1)+' / '+groups.pages.length,i+1,groups.pages.length);
      await seek(ms,signal);check(signal);
      const actual=read(ms);
      if(!S.same(entry.sample,actual))throw Error('时间定位不稳定，请暂停后手动保留画面。');
      const verified=await verifyPage(entry,signal);
      job.verified.set(ms,verified);
      fresh.push(verified);
    }
    check(signal);
    scanJob=null;
    skipped=groups.skipped;nextGap=0;
    grouped=layout;nextIssue=0;
    for(const item of [...keep,...fresh])item.excluded=layout&&excludedTimes.has(item.ms)&&!item.selected;
    items=keep.concat(fresh);render();list.scrollTop=0;
    if(groups.truncated)notice('候选已满，请分段处理并检查末尾是否漏页。',true);
    else if(!items.length)notice('这段没有找到稳定画面，请暂停到合适位置并手动保留。');
    else if(layout&&items.some(x=>x.warning))
      notice('有 '+items.filter(x=>x.warning).length+' 张疑似通知，已排除。请回看并手动补帧。',true);
    else if(layout)notice('找到 '+fresh.length+' 张图鉴候选。请逐组核对页签、长文与隐私，取消勾选可排除。');
    else notice('已找到 '+fresh.length+' 张候选。请回看并勾选，确认没有私人内容。');
  }
  $('recKeep').onclick=()=>run(async signal=>{
    const ms=time();
    if(!inRange(ms))throw Error('当前帧不在选定范围内，请先调整起点或终点。');
    if(items.length>=(grouped?S.museumItems:S.maxItems)&&!items.some(x=>x.ms===ms))
      throw Error('候选已满，请先加入选中的画面，再另选区段。');
    const sample=read(ms),thumb=preview();
    if(grouped)sample.page=S.museumPage(sample);
    const manual=await capture();check(signal);
    if(items.reduce((sum,x)=>sum+(x.ms!==ms&&x.manual?x.manual.size:0),0)+manual.size>maxBytes)
      throw Error('手动帧合计超过 96 MiB，请先导入已选择的画面。');
    items=items.filter(x=>x.ms!==ms);
    excludedTimes.delete(ms);
    items.push({ms,sample,thumb,manual,selected:true});
    render();notice('已保留 '+S.clock(ms)+'。取消勾选即可排除。');
    document.getElementById('recPick'+ms)?.scrollIntoView({block:'nearest'});
  });
  $('recAdd').onclick=()=>run(async signal=>{
    const picks=chosen();
    if(!picks.length||timer||launching||loadingInputs)throw Error('请等待当前操作结束后再导入。');
    if(picks.some(item=>item.warning||item.excluded))throw Error('请先回看有遮挡或已排除的画面。');
    if(picks.some(item=>!inRange(item.ms)))throw Error('请重新核对选帧范围。');
    scanJob=null;
    let added=0;
    async function encode(item,i){
      check(signal);
      showPhase('已加入 '+added+' 张 · 生成 PNG '+(i+1)+' / '+picks.length,i+1,picks.length);
      let blob=item.manual;
      if(!blob){
        await seek(item.ms,signal);check(signal);
        if(!S.same(read(item.ms),item.sample))throw Error('画面与预览不一致，未导入。请手动保留该帧。');
        // capture draws synchronously into a private canvas before hashing.
        // Seek only within this selection while the snapshot is encoded.
        const next=grouped&&picks[i+1];
        try{
          [blob]=await Promise.all([capture(item.digest),
            next&&!next.manual?seek(next.ms,signal):null]);
        }catch(error){
          check(signal);
          throw Error(S.clock(item.ms)+' · '+error.message);
        }
        check(signal);
      }
      return new File([blob],'录屏-'+S.clock(item.ms).replaceAll(':','-')+'.png',{type:'image/png'});
    }
    try{
      for await(const files of S.batches(picks,grouped,encode)){
        check(signal);
        if(timer||launching||loadingInputs)throw Error('待处理列表正忙，请稍后继续。');
        posting=true;buttons();
        $('recStop').hidden=!grouped||added+files.length===picks.length;
        $('recStop').textContent='本组完成后停止';
        showPhase('加入待处理 · '+(added+1)+'–'+(added+files.length)+' / '+picks.length,added,picks.length);
        let reply,stale=false;
        try{
          reply=await addInputs([],files);
          // The service may have written the group before its reply was lost.
          // Only read the queue back. Never infer success from its length.
          if(!reply){
            try{await refresh();}catch{stale=true;}
          }
        }finally{
          posting=false;buttons();
          $('recStop').hidden=false;$('recStop').textContent='停止';
        }
        if(reply?.added===0)throw Error('本组未导入，请检查保存目录的可写权限和剩余空间。');
        if(reply?.added!==files.length){
          // A missing or partial receipt cannot tell us which frames to retry.
          const info=reply?'本组只导入了 '+reply.added+' / '+files.length+' 张':'未收到本组的导入确认';
          const step=stale?'队列刷新失败，请重新打开后核对再补选。':'请对照待处理列表补选。';
          inputWarnings(['此前已加入 '+added+' 张。'+info+'，已停止。'+step,...(reply?.errors||[])]);
          dialog.close();
          return;
        }
        added+=files.length;
      }
    }catch(error){
      if(!added||!dialog.open)throw error;
      const why=error.name==='AbortError'?'已停止。':error.message;
      notice(why+' 已加入 '+added+' 张，保留其余 '+(picks.length-added)+' 张选择。',true);
      return;
    }finally{
      if(added&&grouped&&dialog.open){
        const done=new Set(picks.slice(0,added));
        items=items.filter(item=>!done.has(item));
        render();list.scrollTop=0;
      }
    }
    if(grouped&&items.length){
      const warnings=items.filter(item=>item.warning).length;
      notice('已加入 '+added+' 张，剩余 '+available().length+' 张可选。'+
        (warnings?'另有 '+warnings+' 张疑似通知，请手动回看。':'可继续检查或关闭。'),!!warnings);
      return;
    }
    dialog.close();
  });
  $('recSelectAll').onclick=()=>{
    if(!grouped||blocked())return;
    for(const item of available())item.selected=true;
    render();
    notice('请回看勾选的画面，取消含私人内容的帧，确认后分批加入。');
  };
  $('recAll').onclick=()=>{
    if(grouped){
      const group=chosen().length?[]:available().slice(0,groupSize);
      for(const item of items)item.selected=group.includes(item);
      render();
      if(group.length)document.getElementById('recPick'+group[0].ms)?.scrollIntoView({block:'nearest'});
      notice(group.length?'请核对本组画面，取消勾选可排除。':'已清空选择，单独排除的画面仍会跳过。');
      return;
    }
    const select=items.some(item=>inRange(item.ms)&&!item.selected);
    for(const item of items)item.selected=inRange(item.ms)&&select;
    render();
  };
  function mode(){
    $('recEnd').hidden=!museum.checked;
    $('recScan').textContent=museum.checked?'查找基础与科普页':'查找稳定画面';
    hint.textContent=museum.checked?'先排除聊天等私人内容。最长 20 分钟，忽略主体动画，可能漏页。':defaultHint;
  }
  museum.onchange=()=>{
    mode();buttons();
    notice('下次查找时使用新模式。已有候选仍按上次结果显示。');
  };
  $('recEnd').onclick=()=>{
    to.value=String(duration/1000);trim();
    notice('已选至片尾，请先核对范围与私人内容，再开始查找。');
  };
  $('recGap').onclick=()=>{
    const ranges=gaps();
    if(!ranges.length||blocked())return;
    const i=nextGap++%ranges.length,range=ranges[i];
    jump(Math.floor((range.from+range.to)/2));
    notice('片段 '+(i+1)+' / '+ranges.length+' · '+S.clock(range.from)+' 至 '+S.clock(range.to)+
      '。可手动保留当前帧，或再点一次回看下一段。');
  };
  $('recPrev').onclick=()=>jump(time()-100);
  $('recNext').onclick=()=>jump(time()+100);
  function trim(){
    nextGap=nextIssue=0;
    let dropped=0;
    for(const item of items)if(item.selected&&!inRange(item.ms)){item.selected=false;dropped++;}
    if(dropped)notice('已取消范围外的 '+dropped+' 张选择，请检查剩余画面。');
    render();
  }
  from.onchange=to.onchange=trim;
  $('recIn').onclick=()=>{from.value=(time()/1000).toFixed(3);trim();};
  $('recOut').onclick=()=>{to.value=(time()/1000).toFixed(3);trim();};
  $('recStop').onclick=()=>{
    task?.abort();
    if(posting)$('recStop').textContent='等待本组完成…';
  };
  $('recClose').onclick=()=>{if(!posting)dialog.close();};
  dialog.oncancel=e=>{if(posting)e.preventDefault();};
  dialog.onclose=()=>{
    session++;task?.abort();task=null;posting=false;ready=false;
    video.pause();video.removeAttribute('src');video.load();
    if(url)URL.revokeObjectURL(url);
    excludedTimes.clear();scanJob=null;issues=[];nextIssue=0;
    url='';items=[];skipped=[];nextGap=0;list.replaceChildren();picker.value='';
    ctx.clearRect(0,0,S.width,S.height);thumb.height=0;
  };
  video.ontimeupdate=()=>{$('recTime').textContent=S.clock(time());};
  video.onerror=()=>{
    if(!dialog.open||!url)return;
    ready=false;buttons();notice('无法读取录屏，请使用系统能播放的 MP4 或 WebM 文件。',true);
  };
  video.onloadeddata=()=>{
    if(!dialog.open||video.currentSrc!==url||ready)return;
    const w=video.videoWidth,h=video.videoHeight;
    if(!validSize(w,h)){
      notice('画面尺寸异常或超过 4K，请换用更小的录屏。',true);return;
    }
    duration=Math.floor(video.duration*1000);
    seekable=Number.isSafeInteger(duration)&&duration>0&&video.seekable.length>0;
    $('recInfo').textContent=w+' × '+h+(seekable?'  ·  '+S.clock(duration):'  ·  手动选帧');
    from.value='0';to.value=seekable?String(Math.min(S.limit,duration)/1000):'';
    if(seekable)from.max=to.max=String(duration/1000);
    ready=true;buttons();
    if(!seekable)notice('时间信息不完整，请播放、暂停并手动保留当前帧。');
    else if(duration>S.limit)notice('录屏较长，先选中前 2 分钟。可设置起点和终点。');
  };
  $('recordingOpen').onclick=()=>{if(!blocked()&&!timer&&!launching&&!loadingInputs)picker.click();};
  picker.onchange=()=>{
    const file=picker.files[0];if(!file||dialog.open)return;
    if(timer||launching||loadingInputs){picker.value='';return;}
    session++;items=[];ready=false;grouped=false;museum.checked=false;mode();posting=false;seekable=false;
    $('recTime').textContent=S.clock(0);$('recInfo').textContent='正在读取录屏…';
    from.value=to.value='';$('recBusy').hidden=true;
    notice('录屏留在本机。只有勾选的画面会保存为原尺寸 PNG。');
    render();dialog.showModal();
    video.inert=false;video.controls=true;video.muted=true;
    url=URL.createObjectURL(file);video.src=url;
  };
})();
