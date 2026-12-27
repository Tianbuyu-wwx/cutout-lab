// No storage, telemetry, key values, record identifiers, URLs or user text.
'use strict';
function reviewClock(now=()=>performance.now()){
  let state;
  const tasks=['校对全程','找错与定位','修改与确认','复制与撤回','整理与导出'];
  const roles=['定位','修改','单条确认','批量确认','复制','撤回','导出','其他'];
  function settle(){
    if(!state||state.stopped)return;
    const current=Math.max(now(),state.at);
    state[state.away?'outside':state.inflight?'waiting':'front']+=current-state.at;
    state.at=current;
  }
  function start(task,away=false){
    const at=now();
    state={task:tasks.includes(task)?task:tasks[0],start:at,at,away,stopped:false,front:0,waiting:0,
      outside:0,exits:0,inflight:0,calls:0,clicks:0,keys:0,steps:{}};
  }
  function mark(kind,role){
    if(!state||state.stopped)return;
    const group=roles.includes(role)?role:'其他';
    if(kind==='keydown')state.keys++;
    else if(kind==='click')state.clicks++;
    else return;
    state.steps[group]=(state.steps[group]||0)+1;
  }
  function focus(away){
    if(!state||state.stopped||state.away===away)return;
    settle();state.away=away;if(away)state.exits++;
  }
  function pending(){
    if(!state||state.stopped)return ()=>{};
    settle();state.inflight++;state.calls++;
    const before=state;
    let ended=false;
    return ()=>{
      if(ended||state!==before||state.stopped)return;
      settle();state.inflight--;ended=true;
    };
  }
  function report(){
    if(!state)return null;
    settle();
    const {task,stopped,front,waiting,outside,exits,clicks,keys,calls,steps}=state;
    return {task,stopped,wall:state.at-state.start,front,waiting,outside,exits,clicks,keys,calls,steps:{...steps}};
  }
  return {active:()=>!!state&&!state.stopped,tasks,start,focus,mark,pending,report,clear:()=>{state=null},stop:()=>{if(state){settle();state.stopped=true}}};
}

function observeReview(clock){
  const roles=[
    ['#undoBulk,[data-revoke],#reloadItem','撤回'],
    ['#accept','单条确认'],['#batchConfirm,#selectSafe,#clearPick','批量确认'],
    ['#copyDesk,#reviewBtn','复制'],['#deliveryBtn,#exportBtn,.assetOutput','导出'],
    ['#records,#previous,#next,#quickFilters,#search,#riskFilter,[data-source],#fieldReread','定位'],
    ['#fields,#saveItem,#fieldAdopt,.fieldDialog,#refine','修改']
  ];
  function event(e){
    if(!clock.active())return;
    const t=e.target;
    if(!e.isTrusted||e.repeat||!t?.closest||t.closest('#reviewTools,.fieldDialog[aria-label="校对工具"]'))return;
    if(e.type==='click'&&e.detail===0)return; // keyboard activation was counted on keydown
    clock.mark(e.type,roles.find(([selector])=>t.closest(selector))?.[1]);
  }
  const update=()=>clock.focus(document.hidden||!document.hasFocus());
  document.addEventListener('keydown',event,true);
  document.addEventListener('click',event,true);
  window.addEventListener('focus',update);
  window.addEventListener('blur',update);
  document.addEventListener('visibilitychange',update);
  window.addEventListener('pagehide',clock.clear);
}
if(typeof module!=='undefined')module.exports=reviewClock;

async function batchReceipt(host){
  const pane=document.createElement('details');
  const heading=document.createElement('summary');
  heading.textContent='本批处理用时';
  pane.append(heading);
  const message=text=>{
    const p=document.createElement('p');p.textContent=text;pane.append(p);
  };
  const seconds=ms=>ms==null?'未记录':(ms/1000).toFixed(2)+' 秒';
  host.append(pane);
  pane.ontoggle=async()=>{
    if(!pane.open||pane.dataset.loaded)return;
    pane.dataset.loaded='1';
    try{
      const resp=await fetch('/api/review/timing',{cache:'no-store'});
      const p=await resp.json();
      if(!resp.ok||!p.available){message('本批没有可用的计时数据。导入的工作包不沿用其他批次的用时。');return}
      message(p.model+' · '+p.size+' px · '+p.pages+' 页 · 处理失败 '+p.failed+' 条'+
        (p.fallback?' · 发生设备回退':'')+' · 计划预取 '+p.prefetch+' 页'+
        (p.cutout_threads?' · 抠图 CPU 线程上限 '+p.cutout_threads:'')+
        (p.ocr_threads?' · OCR 线程上限 '+p.ocr_threads:'')+
        (p.ocr_memory?' · OCR 缓冲复用'+({active:'已启用',off:'未启用',fallback:'已回退'})[p.ocr_memory]:''));
      message('总用时 '+seconds(p.wall_ms)+' · 首张 '+seconds(p.first_ms)+' · 进程峰值 '+
        (p.peak_mib?p.peak_mib+' MiB':'未记录'));
      if(p.prefetched!=null){
        message('实际预取 '+p.prefetched+' 页 · 同页并行 '+p.same_page+' 页 · 文字识别与抠图重叠 '+
          seconds(p.overlap_ms)+' · 调度时最低可用内存 '+(p.min_ram_mib==null?'未记录':p.min_ram_mib+' MiB'));
      }
      const table=document.createElement('table');table.className='reviewTimings';
      const row=(values,tag)=>{
        const tr=table.insertRow();
        for(const v of values){
          const c=document.createElement(tag);c.textContent=v;tr.append(c);
        }
      };
      row(['阶段','次数','累计','跨度','单次 P95'],'th');
      for(const [name,data] of Object.entries(p.phases)){
        row([name,data.n,seconds(data.sum_ms),seconds(data.span_ms),data.p95_ms+' ms'],'td');
      }
      pane.append(table);
      message('跨度从阶段首次开始到最后结束。不同阶段可以重叠，不能相加当作总用时。峰值只指处理进程的物理内存。');
    }catch{message('未能读取计时数据，可继续校对。')}
  };
}
