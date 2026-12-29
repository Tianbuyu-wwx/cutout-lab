// Keep this page bound to its original desktop process, including after a port is reused.
(() => {
  'use strict';
  const session=document.currentScript.dataset.window,request=window.fetch.bind(window);
  const node=(tag,text='',cls='')=>{
    const n=document.createElement(tag);n.className=cls;n.textContent=text;return n;
  };
  function stop(message){
    if(!document.body||document.getElementById('spaceStop'))return;
    const panel=node('dialog','','spaceModal');panel.id='spaceStop';
    panel.setAttribute('aria-label','空间已切换');
    panel.append(node('h2','当前窗口已停止写入'),node('p',message),
      node('p','请使用新打开的窗口。如未自动打开，请重新启动 Cutout Lab。'));
    panel.oncancel=e=>e.preventDefault();
    document.body.append(panel);panel.showModal();
  }
  window.fetch=async(input,options={})=>{
    const req=input instanceof Request;
    const url=new URL(req?input.url:input,location.href);
    if(url.origin!==location.origin||!url.pathname.startsWith('/api/'))return request(input,options);
    const headers=new Headers(options.headers??(req?input.headers:undefined));
    headers.set('X-Cutout-Window',session);
    const result=await request(input,{...options,headers});
    if(result.status===409){
      const data=await result.clone().json().catch(()=>null);
      if(data?.stale_window)stop(data.error);
    }
    return result;
  };
  async function load(){
    const r=await fetch('/api/spaces',{cache:'no-store'});
    if(!r.ok)throw Error('空间状态暂时不可用，请重新打开首页。');
    return r.json();
  }
  function menu(state){
    const modal=node('dialog','','spaceModal');
    modal.setAttribute('aria-label','游戏空间');
    const top=node('header'),close=node('button','关闭');
    close.type='button';close.onclick=()=>modal.close();
    top.append(node('h2','游戏空间'),close);
    const note=node('p','切换会重启窗口。每个空间独立保存素材库、工作包进度、模板校准和截图设置。程序和模型共用。');
    const list=node('div','','spaceList'),status=node('p','','spaceMessage');
    status.setAttribute('role','status');
    let waiting=false;
    async function enter(name,params){
      if(waiting)return;
      if(!confirm('将关闭此工作窗口并打开「'+name+'」。请先保存其他窗口的修改。继续？'))return;
      waiting=true;modal.setAttribute('aria-busy','true');
      modal.oncancel=e=>e.preventDefault();
      status.textContent='正在切换，请稍候…';
      try{
        const res=await fetch('/api/spaces/switch',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({...params,revision:state.revision,confirmed:true})});
        const result=await res.json();
        if(!res.ok||!result.ok)throw Error(result.error||'无法切换，请重新打开。');
        modal.close();
        stop('已选择「'+name+'」。当前窗口不会继续编辑。');
      }catch(e){
        status.textContent=e.message;waiting=false;
        modal.removeAttribute('aria-busy');modal.oncancel=null;
      }
    }
    for(const [id,name] of Object.entries(state.names)){
      const active=id===state.active;
      const line=node('div','','spaceLine'),info=node('div');
      info.append(node('strong',name),node('small',id==='default'?'保留原有资料':'独立保存'));
      line.append(info);
      if(active){
        line.dataset.current='true';line.append(node('b','正在使用'));
      }else{
        const b=node('button','切换');
        b.setAttribute('aria-label','切换到'+name);
        b.onclick=()=>enter(name,{target:id});line.append(b);
      }
      list.append(line);
    }
    const form=node('form'),input=node('input'),submit=node('button','新建并切换','primary');
    input.type='text';input.maxLength=24;input.required=true;input.placeholder='输入游戏空间名';
    input.setAttribute('aria-label','新空间名');input.autocomplete='off';
    form.append(input,submit);
    form.onsubmit=e=>{
      e.preventDefault();const title=input.value.normalize('NFKC').trim();
      if(!title||!Array.from(title).some(c=>/[\p{L}\p{N}]/u.test(c))){status.textContent='请填写有效的空间名。';return}
      if(Object.values(state.names).some(n=>n.toLowerCase()===title.toLowerCase())){status.textContent='已有同名空间，请直接切换。';return}
      enter(title,{title});
    };
    close.onclick=()=>{if(!waiting)modal.close()};
    modal.append(top,note,list,form,status,node('small','新空间从空白开始。交换资料请使用相同空间名，并自行核实来源。其他游戏的识别版式仍需验证。'));
    document.body.append(modal);
    modal.addEventListener('close',()=>modal.remove(),{once:true});
    modal.showModal();
  }
  document.addEventListener('DOMContentLoaded',async()=>{
    const home=document.body.classList.contains('home');
    const brand=document.querySelector('.appbar .brand');
    if(!brand)return;
    try{
      const state=await load();
      if(!state.enabled)return;
      const name=state.names[state.active];window.cutoutSpaceName=name;
      const pill=node(home?'button':'span',name+(home?' ▾':''),'spaceBadge');
      pill.title=home?'游戏空间 · '+name:'当前空间 · '+name+'，返回导入页切换';
      if(home){
        pill.id='gameSpaces';pill.setAttribute('aria-label','游戏空间 · '+name);
        pill.onclick=()=>menu(state);
      }
      brand.append(pill);
      document.title=name+' · '+document.title;
    }catch(e){stop(e.message)}
  });
})();
