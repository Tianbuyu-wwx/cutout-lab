/* A local field order contains names only. No clipboard reads, HTML or remote mapping. */
(function(root) {
  'use strict';
  const version = 'local-1';
  const same = (a,b) => a.length === b.length && a.every((v,i) => v === b[i]);
  const valid = (names, allowed) => Array.isArray(names) && names.length === allowed.length &&
    new Set(names).size === names.length && names.every(k => allowed.includes(k));

  function parse(text, names) {
    if (text.length > 512) throw Error('只粘贴字段名，最多 512 个字符');
    const input = text.trim().split(/[\s,，、;；|→]+/u).filter(Boolean);
    if (!input.length) throw Error('请先输入字段名');
    if (input.some(k => !names.includes(k))) throw Error('含未识别的字段，请只保留下方列出的字段名');
    if (new Set(input).size !== input.length) throw Error('有重复字段，请每个名称只填一次');
    const rest = names.filter(k => !input.includes(k));
    return {order:input.concat(rest), rest};
  }

  function move(order, from, to) {
    if (![from,to].every(i => Number.isInteger(i) && i >= 0 && i < order.length)) return order;
    const next = order.slice();
    next.splice(to,0,next.splice(from,1)[0]);
    return next;
  }

  function profile(r, storage) {
    const names = r.fields.map(([k]) => k);
    const scope = JSON.stringify([version,!!r.museum,r.kind,names]);
    const key = 'copyOrder:' + scope;
    const base = {order:names, previous:null, scope};
    let before;
    try {
      before = storage.getItem(key);
      if (before !== null) {
        const value = JSON.parse(before);
        if (valid(value?.order,names) && valid(value?.previous,names))
          return {...base, order:value.order, previous:value.previous, before};
      } else {
        const legacy = JSON.parse(storage.getItem('formOrder:'+r.kind) || 'null');
        if (valid(legacy,names)) return {...base,order:legacy,before};
        if (legacy === null) return {...base,before};
      }
    } catch {}
    return {...base,before,warning:'本机顺序不可用，已按参考顺序显示'};
  }

  function save(storage, current, names, order) {
    if (!valid(order,names)) throw Error('请核对全部字段后再保存');
    const key = 'copyOrder:' + current.scope;
    let before;
    try { before = storage.getItem(key); }
    catch { throw Error('无法读取本机设置，请检查存储权限'); }
    if (before !== current.before) throw Error('其他窗口已调整顺序，请重新打开复制面板');
    try { storage.setItem(key,JSON.stringify({order, previous:current.order})); }
    catch { throw Error('保存失败，请检查本机存储空间或权限'); }
  }

  function queue(pairs, done, textOnly) {
    const entries = pairs.filter(([,value,type]) => value && type !== '上传' && (!textOnly || type === '复制'));
    const first = start => {
      const at = entries.findIndex(([field],i) => i >= start && !done(field));
      return at === -1 ? entries.length : at;
    };
    let index = first(0);
    return {
      get current() { return entries[index]; },
      get total() { return entries.length; },
      get left() { return entries.filter(([field]) => !done(field)).length; },
      get hasBack() { return index > 0; },
      success(field) { if (entries[index]?.[0] === field) index = first(index+1); },
      back() { index = Math.max(0,index-1); },
      skip() { index = first(index+1); },
      resume() { index = first(0); }
    };
  }

  function editor({r, current, store, saved}) {
    const labels = r.fields.map(([key]) => key);
    const types = new Map(r.fields.map(([key,,type]) => [key,type]));
    const modal = document.createElement('dialog');
    modal.id = 'orderDialog';
    modal.setAttribute('aria-labelledby','orderTitle');
    // This markup is static. All input and record data use textContent.
    modal.innerHTML = '<header><strong id="orderTitle">调整字段顺序</strong><span></span><button data-cancel>取消</button></header>'+
      '<div class="orderBody"><div class="orderGuide"><b>粘贴字段名</b>'+
      '<p>只填字段名，用逗号、空格或换行分隔。未列出的字段会依次放到末尾。</p>'+
      '<textarea aria-label="字段名顺序" maxlength="512" spellcheck="false"></textarea>'+
      '<button data-preview>预览顺序</button><p class="orderHint">也可拖动右侧列表，或用上下按钮微调。保存后只影响本机这类条目。</p>'+
      '<div role="status"></div></div><ol aria-label="字段顺序预览"></ol></div>'+
      '<footer><button data-default>参考顺序</button><button data-previous>上一版</button>'+
      '<button class="primary" data-save>保存顺序</button></footer>';
    document.body.append(modal);
    const find = selector => modal.querySelector(selector);
    const list = find('ol'), text = find('textarea'), status = find('[role=status]');
    let order = current.order.slice(), dragging = -1, pending = false;
    find('header span').textContent = r.museum ? r.kind : '普通素材';
    text.placeholder = '例如  ' + labels.filter(k => k !== '图片').slice(0,3).join('、');
    find('[data-previous]').disabled = !current.previous;
    find('[data-cancel]').onclick = () => modal.close();
    modal.onclose = () => modal.remove();
    function note(msg, error=false) {
      status.textContent = msg;
      status.classList.toggle('problem',error);
    }
    function actions() {
      find('[data-save]').disabled = pending || same(current.order,order) && !current.warning;
    }
    function render(next, msg, focus) {
      order = next;
      pending = false;
      text.value = '';
      actions();
      note(msg);
      list.replaceChildren();
      order.forEach((key,i) => {
        const row = document.createElement('li');
        row.innerHTML = '<span aria-hidden="true">⠿</span><small></small><b></b><em></em><button>↑</button><button>↓</button>';
        row.querySelector('small').textContent = String(i+1);
        row.querySelector('b').textContent = key;
        row.querySelector('em').textContent = types.get(key);
        row.tabIndex = 0;
        row.draggable = true;
        row.dataset.field = key;
        const shift = to => {
          if (pending) return note('请先预览输入的字段名，或清空输入后再移动',true);
          render(move(order,i,to),'已移动「'+key+'」，保存后生效',to);
        };
        row.querySelectorAll('button').forEach((button,n) => {
          const to = i + (n ? 1 : -1);
          button.disabled = to < 0 || to >= order.length;
          button.setAttribute('aria-label',(n?'下移':'上移')+key);
          button.onclick = () => shift(to);
        });
        row.onkeydown = e => {
          if (e.altKey && ['ArrowUp','ArrowDown'].includes(e.key)) {
            e.preventDefault();
            const to = i + (e.key === 'ArrowUp' ? -1 : 1);
            if (to >= 0 && to < order.length) shift(to);
          }
        };
        row.ondragstart = e => {
          dragging = i;
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain',key);
        };
        row.ondragover = e => {
          if (dragging < 0 || dragging === i) return;
          e.preventDefault();
          row.dataset.drop = dragging < i ? 'after' : 'before';
        };
        row.ondragleave = e => { if (!row.contains(e.relatedTarget)) delete row.dataset.drop; };
        row.ondrop = e => {
          e.preventDefault();
          delete row.dataset.drop;
          const from = dragging;
          dragging = -1;
          if (from < 0 || from === i) return;
          if (pending) return note('请先预览或清空输入',true);
          render(move(order,from,i),'已移动「'+order[from]+'」，保存后生效',i);
        };
        row.ondragend = () => {
          dragging = -1;
          for (const item of list.children) delete item.dataset.drop;
        };
        list.append(row);
      });
      if (focus !== undefined) list.children[focus].focus();
    }
    text.oninput = () => {
      pending = !!text.value.trim();
      note(pending ? '请先预览，确认无误后保存' : '');
      actions();
    };
    find('[data-preview]').onclick = () => {
      try {
        const {order:next,rest} = parse(text.value,order);
        render(next,rest.length ? '已保留在末尾：'+rest.join('、') : '字段齐全，请核对右侧顺序');
        list.scrollTop = 0;
      } catch (error) { note(error.message,true); }
    };
    find('[data-default]').onclick = () => render(labels.slice(),'正在预览参考顺序');
    find('[data-previous]').onclick = () => render(current.previous.slice(),'正在预览上一版');
    find('[data-save]').onclick = () => {
      try { save(store,current,labels,order); }
      catch (error) { note(error.message,true);return; }
      modal.close();
      saved();
    };
    render(order,current.warning || '调整顺序不会清除已复制记录。');
    modal.showModal();
  }
  const api = {parse, move, profile, save, queue, editor, version};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.CopyFlow = api;
})(globalThis);
