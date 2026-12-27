(() => {
  const shapes = {
    edit:'M5 19l4-1L20 7l-4-4L5 14zM14 5l4 4M4 22h16',
    gear:'M10 3h4l.8 2.4 2 .9 2.4-1.1 2 3.5-1.9 1.8v3l1.9 1.8-2 3.5-2.4-1.1-2 .9L14 21h-4l-.8-2.4-2-.9-2.4 1.1-2-3.5 1.9-1.8v-3L2.8 8.7l2-3.5 2.4 1.1 2-.9Z M15.3 12a3.3 3.3 0 1 1-6.6 0 3.3 3.3 0 1 1 6.6 0',
    theme:'M21 12a9 9 0 1 1-9-9 7 7 0 0 0 9 9Z',
    log:'M5 3h14v18H5zM9 8h6M9 12h6M9 16h4',
    crop:'M3 6h15v15M6 3v15h15',
    folder:'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18',
    image:'M3 4h18v16H3zM3 16l5-5 6 6 3-3 4 4M16 9a1.5 1.5 0 1 0-3 0 1.5 1.5 0 0 0 3 0',
    box:'M3 8h18v13H3zM2 4h20v4H2zM9 12h6',
    reload:'M20 11a8 8 0 1 0-1 5M20 5v6h-6',
    plus:'M5 12h14M12 5v14',run:'M7 4l12 8-12 8Z',
    back:'M20 12H4l7-7m-7 7 7 7',
    download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
    copy:'M8 8h12v13H8zM5 16H3V3h12v2',
    grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    desk:'M2 4h20v16H2zM8 4v16M16 4v16',
    check:'M4 12l5 5L20 6', open:'M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5',
    tune:'M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z',
    close:'M6 6l12 12M18 6 6 18'
  };
  for(const node of document.querySelectorAll('[data-ico]')){
    const icon=document.createElementNS('http://www.w3.org/2000/svg','svg');
    icon.setAttribute('viewBox','0 0 24 24');
    icon.setAttribute('aria-hidden','true');
    const path=document.createElementNS(icon.namespaceURI,'path');
    path.setAttribute('d',shapes[node.dataset.ico]);
    icon.append(path);node.prepend(icon);
  }
  // Both windows share the same commit rules. Never show a pending value as saved.
  const byId=id=>document.getElementById(id);
  const home=!!byId('settingsModal');
  const modal=byId(home?'settingsModal':'setModal');
  const status=byId('settingsStatus');
  const versions=new Map();
  const controls=[
    {id:'defaultView',route:'review-view',key:'view',prop:'value',saved:()=>'已保存，新批次生效'},
    {id:home?'setMuseum':'pSetMuseum',route:'layout',key:'museum',prop:'checked',
      saved:on=>on?'已保存，全部按万象馆图鉴处理':'已保存，按图片判断版式'},
    {id:home?'setParallel':'pSetParallel',route:'parallel',key:'parallel3',prop:'checked',
      saved:on=>on?'已启用自动加速':'融合使用 CPU'}
  ];
  function message(text, failed=false){
    status.textContent=text;
    status.classList.toggle('failed',failed);
  }
  async function request(route, update){
    const write=update!==undefined;
    const options={cache:'no-store'};
    if(write){
      if(!versions.has(route))throw Error('请重新打开设置，读取后再试。');
      options.method='POST';
      options.headers={'Content-Type':'application/json','If-Match':versions.get(route)};
      options.body=JSON.stringify(update);
    }
    let response, data;
    try{
      response=await fetch('/api/'+route,options);
      data=await response.json();
    }catch{
      throw Error(write?'无法确认保存结果。请重新打开设置核对。':'无法读取设置。请检查本机服务后重试。');
    }
    if(!response.ok || !data || data.error || (write && data.ok!==true))
      throw Error(data?.error || '设置操作失败，请重新打开设置核对。');
    const token=response.headers.get('ETag');
    if(!token)throw Error('无法核对配置版本。请重新打开设置。');
    versions.set(route,token);
    return data;
  }
  function apply(item,value){
    item.last=value;
    byId(item.id)[item.prop]=value;
    if(home && item.key==='museum')window.applyMuseumUI(value);
  }
  async function load(item){
    const data=await request(item.route);
    apply(item,data[item.key]);
    return data;
  }
  window.loadViewPreference=async()=>{
    try{return (await load(controls[0])).view}
    catch{return controls[0].last || 'desk'}
  };
  function lock(){
    const list=[...modal.querySelectorAll('input,select,button')].filter(el=>!el.disabled);
    list.forEach(el=>el.disabled=true);
    return ()=>list.forEach(el=>el.disabled=false);
  }
  async function open(){
    versions.clear();
    message('');
    const close=byId(home?'setClose':'pSetClose');
    const fields=[...modal.querySelectorAll('input,select,button')].filter(el=>el!==close);
    fields.forEach(el=>el.disabled=true);
    try{
      const values=await Promise.all(controls.map(load));
      const capture=home?await request('settings'):null;
      if(home)window.showCaptureSettings(capture);
      if(values.some(v=>v.damaged) || capture?.damaged)
        message('配置文件损坏，保存时会先备份原文件。',true);
      fields.forEach(el=>el.disabled=false);
    }catch(error){
      message(error.message,true);
    }
  }
  async function save(route,update,success,rollback){
    const unlock=lock();
    message('正在保存…');
    try{
      const data=await request(route,update);
      message((data.backup?'原配置已备份。':'')+success(data));
      return true;
    }catch(error){
      if(rollback){
        try{await load(rollback)}
        catch{apply(rollback,rollback.last)}
      }
      message(error.message,true);
      return false;
    }finally{unlock()}
  }
  for(const item of controls){
    const input=byId(item.id);
    input.onchange=async()=>{
      const value=input[item.prop];
      const run=home?byId('run'):null;
      const disabled=run?.disabled;
      if(run)run.disabled=true;
      try{
        await save(item.route,{[item.key]:value},data=>{
          apply(item,data[item.key]);
          return item.saved(data[item.key]);
        },item);
      }finally{if(run)run.disabled=disabled}
    };
  }
  window.openPreferences=open;
  window.saveCaptureSettings=(update,success)=>save('settings',update,success);
  const theme=document.getElementById('theme');
  theme.addEventListener('click',()=>theme.setAttribute('aria-pressed',String(document.documentElement.classList.contains('dark'))));
})();
