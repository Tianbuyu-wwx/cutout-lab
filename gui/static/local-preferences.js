'use strict';
// Private to one game and scene. Reading never mutates settings or starts a task.
const LocalPreferences=(()=>{
  const names={batch:'批量处理',mask:'蒙版笔',export:'多规格导出'};
  const models={single_ben2:'BEN2',single_lite:'BiRefNet Lite',single_u2:'U²-NetP',
    fuse_smart:'限制补边',fuse_vote:'三模型投票',fuse_union:'三模型并集'};
  function describe(scope,p){
    if(scope==='batch')return models[p.model]+' · '+p.size+' × '+p.size;
    if(scope==='mask')return [['透明格','深色','白色'][p.base],'半径 '+p.radius,'硬度 '+p.hardness+'%','强度 '+p.strength+'%'].join(' · ');
    return [p.sizes.join(' / ')||'未选尺寸','占比 '+p.percent+'%',p.categories?'分类目录':'同一目录',p.named?'按名称':'按编号'].join(' · ');
  }
  async function request(scope,op,revision,settings){
    const response=await fetch('/api/local-preferences',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({scope,op,revision,settings})});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||'无法读取个人偏好');
    return data;
  }
  const observe=(scope,settings)=>request(scope,'observe',null,settings).catch(()=>null);
  async function open(scope,read,apply){
    const modal=document.createElement('dialog');
    modal.className='localPrefs';
    modal.setAttribute('aria-label','本机偏好');
    const box=document.createElement('section'),result=document.createElement('p');
    result.setAttribute('role','status');
    modal.append(box,result);
    document.body.append(modal);modal.showModal();
    let state,waiting=false;
    function text(parent,tag,value){
      const n=document.createElement(tag);n.textContent=value;parent.append(n);return n;
    }
    function button(parent,label,fn){
      const b=text(parent,'button',label);b.type='button';b.onclick=()=>{if(!waiting)fn()};
    }
    function entry(title,settings){
      const row=document.createElement('div');
      text(row,'strong',title);
      text(row,'p',describe(scope,settings));
      box.append(row);
      return row;
    }
    function use(p){
      try{apply(p);modal.close()}catch(error){result.textContent=error.message}
    }
    async function update(op,settings){
      if(waiting)return;
      waiting=true;result.textContent='';box.inert=true;
      try{
        state=await request(scope,op,state?.revision,settings);
        if(modal.open)draw();
      }catch(e){
        result.textContent=e.message;
        if(!state)button(box,'关闭',()=>modal.close());
      }finally{waiting=false;box.inert=false}
    }
    function draw(){
      const h=state.history,last=h.at(-1);
      box.replaceChildren();
      const top=text(box,'header','本机偏好 · '+names[scope]);
      button(top,'关闭',()=>modal.close());
      text(box,'p','仅用于当前游戏的这一场景。应用只改变眼前的选项，处理、保存和导出仍由你决定。');
      const current=read(),now=entry('当前选项',current);
      button(now,'记住当前选项',()=>update('save',current));
      if(last){
        const saved=entry(state.enabled?'已记住':'已停用',last);
        if(state.enabled)button(saved,'应用一次',()=>use(last));
        button(saved,state.enabled?'停用':'启用',()=>update(state.enabled?'disable':'enable'));
        if(h.length>1){
          const old=entry('上一版',h.at(-2));
          button(old,'回退到这一版',()=>update('rollback'));
        }
      }
      if(state.suggestion){
        const card=entry('根据最近操作建议',state.suggestion);
        button(card,'试用一次',()=>use(state.suggestion));
        button(card,'记为偏好',()=>update('save',state.suggestion));
      }
      text(box,'p',state.learning?'已记录最近 '+state.recent.length+' 次使用。最近五次中相同设置出现三次才建议。停止学习会清空这些记录。':
        '可选学习只记录最近五次使用的参数，不记录图片、路径或物品名。');
      button(box,state.learning?'停止学习':'开启本场景学习',()=>update(state.learning?'pause':'learn'));
      if(last||state.learning)button(box,'清空本场景偏好',()=>{
        if(window.confirm('清空当前游戏的这一场景的历史版本和学习记录？'))update('clear');
      });
    }
    modal.oncancel=e=>{if(waiting)e.preventDefault()};
    modal.onclose=()=>modal.remove();
    await update('read');
  }
  return {open,observe};
})();
