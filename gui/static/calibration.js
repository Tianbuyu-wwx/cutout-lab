(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const modal = el('calibModal'), canvas = el('calCanvas'), ctx = canvas.getContext('2d');
  const message = text => { el('calMsg').textContent = text; };
  const names = {icon_box: '主体框', desc_box: '描述区', crop_box: '文案区'};
  const controls = [...el('calCoords').querySelectorAll('input')];
  const fields = () => Object.keys(names).filter(key => boxes[key]);
  const equal = (a,b) => a.every((v,i) => v === b[i]);
  let tpl = 'v2', active, state, boxes = {}, sample, drag, busy = false, epoch = 0;
  const changed = () => state && fields().some(k => !equal(boxes[k], state.boxes[k]));
  const discard = () => !changed() || confirm('放弃尚未保存的框选？');
  function scale(box, from, to) {
    return box.map((v,i) => Math.round(v * to[i%2] / from[i%2]));
  }
  function refresh() {
    el('calSave').disabled = busy || !sample || !changed() || !!drag;
    el('calPrev').disabled = busy || !sample || !state?.previous;
    el('calDefault').disabled = busy || !sample || !state;
    el('calReplace').disabled = busy || !state;
    el('calClose').disabled = busy;
    for (const b of el('calTabs').querySelectorAll('button')) {
      b.disabled = busy;
      b.classList.toggle('on', b.dataset.tpl === tpl);
    }
    el('calModes').replaceChildren();
    if (!sample || !state) {
      canvas.style.display = 'none';
      el('calCoords').hidden = true;
      el('calEmpty').style.display = 'flex';
      el('calSize').textContent = '';
      return;
    }
    canvas.style.display = 'block';
    el('calEmpty').style.display = 'none';
    el('calCoords').hidden = false;
    const [w,h] = sample.size, [rw,rh] = state.ref_size;
    const warn = Math.abs(w*rh/(h*rw)-1) > .01;
    el('calSize').textContent = '原图 ' + w + ' × ' + h + '  ·  模板 ' + rw + ' × ' + rh +
      (warn ? '  ·  宽高比不同，请先排除黑边和布局变化' : '');
    el('calSize').classList.toggle('cal-warning', warn);
    for (const key of fields()) {
      const b = document.createElement('button');
      b.textContent = names[key];
      b.dataset.cal = key;
      b.disabled = busy;
      b.classList.toggle('on',key === active);
      b.onclick = () => { active = key; refresh(); message('拖动重画' + names[key]); };
      el('calModes').append(b);
    }
    const pixels = scale(boxes[active],state.ref_size,sample.size);
    controls.forEach((node,i) => {
      node.disabled = busy;
      node.max = sample.size[i%2];
      node.value = pixels[i];
    });
    draw();
  }
  function draw() {
    ctx.drawImage(sample.img,0,0,canvas.width,canvas.height);
    for (const key of fields()) {
      let [x,y,r,b] = drag && active === key ? drag.box : boxes[key];
      const sx = canvas.width/state.ref_size[0], sy = canvas.height/state.ref_size[1];
      const color = key === 'icon_box' ? '#1369e9' : '#f49c10';
      ctx.fillStyle = color+'22';
      ctx.fillRect(x*sx,y*sy,(r-x)*sx,(b-y)*sy);
      ctx.setLineDash(key === active ? [] : [7,5]);
      ctx.lineWidth = key === active ? 3 : 2;
      ctx.strokeStyle = color;
      ctx.strokeRect(x*sx,y*sy,(r-x)*sx,(b-y)*sy);
    }
  }
  function edit(box) {
    if (box.some((v,i) => !Number.isInteger(v) || v < 0 || v > state.ref_size[i%2]) ||
        box[2] <= box[0] || box[3] <= box[1]) {
      message('框选超界或太小，已保留上一次的框');
    } else {
      boxes[active] = box;
      message(changed() ? '预览中，保存后用于后续处理' : '区域没有变化');
    }
    refresh();
  }
  controls.forEach((node,i) => {
    node.onchange = () => {
      if (!state || !sample || busy) return;
      const next = boxes[active].slice();
      const n = node.valueAsNumber;
      next[i] = Number.isInteger(n) && n >= 0 && n <= sample.size[i%2]
        ? Math.round(n * state.ref_size[i%2]/sample.size[i%2]) : NaN;
      edit(next);
    };
  });
  function point(e) {
    const r = canvas.getBoundingClientRect();
    const norm = v => Math.max(0, Math.min(1, v));
    return [Math.round(norm((e.clientX-r.left)/r.width)*state.ref_size[0]),
            Math.round(norm((e.clientY-r.top)/r.height)*state.ref_size[1])];
  }
  canvas.onpointerdown = e => {
    if (busy || !sample || !state || drag || e.button !== 0) return;
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    const [x,y] = point(e);
    drag = {id:e.pointerId,x,y,box:boxes[active]};
    el('calSave').disabled = true;
  };
  canvas.onpointermove = e => {
    if (drag?.id !== e.pointerId) return;
    const [x,y] = point(e);
    drag.box = [Math.min(drag.x,x), Math.min(drag.y,y), Math.max(drag.x,x), Math.max(drag.y,y)];
    draw();
  };
  canvas.onpointerup = e => {
    if (drag?.id !== e.pointerId) return;
    canvas.onpointermove(e);
    const {box} = drag;
    drag = null;
    edit(box);
  };
  canvas.onlostpointercapture = () => { if (drag) { drag = null; refresh(); } };
  async function show(src, ticket, width, height) {
    const img = new Image();
    img.src = src;
    await img.decode();
    if (ticket !== epoch) return;
    const size = [width || img.naturalWidth, height || img.naturalHeight];
    if (size[0]*size[1] > 48000000 || Math.min(...size) < 16 || Math.max(...size) > 16384) throw Error();
    sample = {img,size};
    const ratio = Math.min(1,1800/Math.max(...size));
    canvas.width = Math.round(size[0]*ratio);
    canvas.height = Math.round(size[1]*ratio);
    message('先核对版式和边缘，再拖动或输入原图坐标');
  }
  async function load(key) {
    const ticket = ++epoch;
    tpl = key; sample = state = drag = null; boxes = {};
    refresh();
    message('加载模板…');
    try {
      const response = await fetch('/api/calib/base?tpl='+tpl, {cache:'no-store'});
      const data = await response.json();
      if (ticket !== epoch) return;
      if (!response.ok) { message(data.error); return; }
      state = data;
      boxes = {...data.boxes};
      active = fields()[0];
      if (data.img) await show(data.img,ticket,data.w,data.h);
      else message('请选择一张与版式对应的截图');
    } catch {
      if (ticket === epoch) message('无法载入，请换图或重试');
    } finally {
      if (ticket === epoch) refresh();
    }
  }
  el('calib').onclick = () => { modal.classList.add('on'); load(tpl); };
  function close() {
    if (busy || !discard()) return;
    epoch++;
    sample = drag = state = null; boxes = {};
    canvas.width = 1;
    modal.classList.remove('on');
    el('calib').focus();
  }
  el('calClose').onclick = close;
  modal.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  el('calTabs').onclick = e => {
    const key = e.target.closest('[data-tpl]')?.dataset.tpl;
    if (!busy && key && key !== tpl && discard()) load(key);
  };
  el('calReplace').onclick = () => el('calFile').click();
  el('calFile').onchange = async e => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f || busy || !state) return;
    if (!/\.(png|jpe?g|webp|bmp)$/i.test(f.name) || f.size > 32*1024*1024) {
      message('请选择 32 MiB 以内的 PNG、JPEG、WebP 或 BMP'); return;
    }
    const url = URL.createObjectURL(f), ticket = ++epoch;
    busy = true; refresh();
    try { await show(url,ticket); }
    catch { message('无法读取该图片，请检查格式和尺寸'); }
    finally { URL.revokeObjectURL(url); busy = false; refresh(); }
  };
  for (const [id,source] of [['calDefault','defaults'],['calPrev','previous']]) {
    el(id).onclick = () => {
      if (!state?.[source] || busy || !discard()) return;
      boxes = {...state[source]};
      message('仅预览，核对后点保存使其生效');
      refresh();
    };
  }
  el('calSave').onclick = async () => {
    if (busy || !sample || !changed() || drag) return;
    busy = true; refresh();
    try {
      const r = await fetch('/api/calibrate', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({tpl,revision:state.revision,boxes})});
      const data = await r.json();
      if (!r.ok) { message(data.error); return; }
      state = data;
      boxes = {...data.boxes};
      message('已保存本地副本，原模板不变');
    } catch { message('未能确认保存结果，请重新打开核对'); }
    finally { busy = false; refresh(); }
  };
})();
