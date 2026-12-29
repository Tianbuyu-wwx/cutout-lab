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
      if(p.dual_ocr){
        const {pages,stop}=p.dual_ocr;
        const why={ineligible:'待处理数量、模式或设备条件不足',init:'第二路启动失败',ram:'内存余量不足或未知',
          gpu:'GPU 预算或推理异常',input:'图片读取失败',layout:'遇到其他版式或超大图',read:'文字识别异常'};
        message((pages?'双路识别 '+pages+' 页 · 每路最多 4 线程':'双路识别未启用')+
          (stop?'。'+why[stop]+'，其余页面使用单路。':'。'));
      }
      if(p.ocr_pixels){
        const {converted,fallback}=p.ocr_pixels;
        if(fallback)message('文字检测已改用原始换算，此前加速处理 '+converted+' 个文字区域。');
        else if(converted)message('文字检测已加速换算 '+converted+' 个区域。同一页可包含多个区域。');
      }
      if(p.prefetched!=null){
        message('实际预取 '+p.prefetched+' 页 · 同页并行 '+p.same_page+' 页 · 文字识别与抠图重叠 '+
          seconds(p.overlap_ms)+' · 调度时最低可用内存 '+(p.min_ram_mib==null?'未记录':p.min_ram_mib+' MiB'));
      }
      if(p.resources){
        const r=p.resources;
        const devices=r.devices.map(v=>v.toUpperCase()).join(' + ')||'无成功的模型推理';
        const ram=r.start_ram_mib;
        message('实际抠图设备 '+devices+' · 启动时可用内存 '+(ram==null?'未知':ram+' MiB')+
          ' · 文字加速'+(r.fast_ocr?'已勾选':'未勾选'));
        if(r.gpu_shortfall)message('加载模型时显存余量不足或无法确认，部分推理改用 CPU。');
        if(r.gpu_stop)message((r.gpu_stop==='budget'?'显存预算不足或无法确认':'GPU 推理异常')+
          '，本批后续推理改用 CPU。');
        if(r.ocr_fallback){
          message(({init:'缓冲初始化失败',ram:'运行时可用内存低于 4 GiB',unknown:'运行时无法读取内存余量'})[r.ocr_fallback]+
            '，本批已停用 OCR 缓冲复用。');
        }else if(r.fast_ocr && p.ocr_memory==='off'){
          if(ram==null)message('启动时无法读取内存余量，保留低负载设置。');
          else if(ram<4096)message('启动时可用内存低于 4 GiB，保留低负载设置。');
          else if(p.ocr_threads<=2)message('OCR 线程上限不超过 2，本批不复用缓冲。');
          else if(ram<6144)message('启动时可用内存低于 6 GiB，已增加 OCR 线程，不复用缓冲。');
        }
        const block={ram:'规划时可用内存低于 8 GiB',unknown:'规划时无法确认内存余量',
          cores:'逻辑处理器少于 8 个',cpu:'未计划使用 GPU',disabled:'已手动关闭预取'}[r.prefetch_status];
        if(block)message(block+'，本批不预取下一页。');
        if(r.prefetch_ram_skips)message('处理时可用内存不足 8 GiB 或读数缺失，跳过 '+r.prefetch_ram_skips+
          ' 次预取。对应页面仍按顺序处理。');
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
