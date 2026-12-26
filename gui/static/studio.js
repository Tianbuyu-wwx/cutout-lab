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
  const pref=document.getElementById('defaultView'), note=document.querySelector('.viewNote');
  let last='desk';
  async function sync(write){
    pref.disabled=true;
    try{
      const response=await fetch('/api/review-view',write?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({view:pref.value})}:{cache:'no-store'});
      if(!response.ok)throw Error();
      last=(await response.json()).view;
      pref.value=last;
      note.textContent=write?'已保存，新批次生效':'新批次生效';
    }catch{
      pref.value=last;note.textContent=write?'未保存，请重试':'设置读取失败';
    }finally{pref.disabled=false}
    return last;
  }
  window.loadViewPreference=()=>sync(false);
  pref.onchange=()=>sync(true);
  const theme=document.getElementById('theme');
  theme.addEventListener('click',()=>theme.setAttribute('aria-pressed',String(document.documentElement.classList.contains('dark'))));
})();
