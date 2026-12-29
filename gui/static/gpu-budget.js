(() => {
  const panel = document.querySelector('[data-gpu-budget]');
  if (!panel) return;
  const summary = document.getElementById('gpuBudgetStatus');
  const list = panel.querySelector('.gpu-budget-methods');
  const picker = document.querySelector('[data-gpu-picker]');
  const options = Array.from(picker.options, option => ({option, label: option.textContent}));
  const names = {
    single_ben2: 'BEN2', single_lite: 'BiRefNet-lite', single_u2: 'U²-NetP',
    fuse_union: '三模型并集', fuse_vote: '三模型投票', fuse_smart: '三模型融合（限制补边）',
    assist_cpu: '低负载半自动', manual: '手动点选',
  };
  const modes = options.map(({option}) => option.value);
  if (picker.id === 'mode') modes.push('assist_cpu', 'manual');
  const format = mib => `${(mib / 1024).toLocaleString('zh-CN', {maximumFractionDigits: 2})} GiB`;
  let pending = false;
  let previous;
  let lastMethods = {};
  const fast = document.getElementById('fastOcr');
  const estimate = document.getElementById('ocrEstimate');
  let budget;

  function showEstimate() {
    if (!fast || !estimate) return;
    estimate.hidden = !fast.checked || fast.disabled;
    if (estimate.hidden) return;
    if (!budget) {
      estimate.textContent = '正在核对系统内存，启动时再确定线程上限。';
      return;
    }
    const {ram_mib: ram, threads, buffers} = budget;
    const free = ram == null ? '内存余量未知' : '可用内存 ' + ram + ' MiB';
    const state = threads <= 2 ? '保持低负载' : buffers ? '可复用缓冲' : '不足 6 GiB，暂不复用缓冲';
    estimate.textContent = free + ' · 预计最多 ' + threads + ' 线程，' + state + '。启动时复核。';
  }
  fast?.addEventListener('change', showEstimate);
  document.getElementById('runMode')?.addEventListener('change', showEstimate);

  const updateSelection = () => {
    picker.classList.toggle('gpu-budget-low', lastMethods[picker.value]?.status === 'low' && !picker.disabled);
  };
  picker.addEventListener('change', updateSelection);
  document.getElementById('runMode')?.addEventListener('change', updateSelection);

  function render(gpu, methods) {
    if (gpu) {
      summary.textContent = `${gpu.name} · 剩余 ${format(gpu.free_mib)} / ${format(gpu.total_mib)} · ` +
        `新任务可用 ${format(gpu.usable_mib)}（受 Windows 预算限制，已留 ${format(gpu.reserve_mib)}）`;
      summary.title = `剩余 ${gpu.free_mib} MiB · 新任务可用 ${gpu.usable_mib} MiB`;
    } else {
      summary.textContent = '无法读取独立显存余量';
      summary.removeAttribute('title');
    }
    lastMethods = methods;
    list.replaceChildren(...modes.map(mode => {
      const method = methods[mode];
      const row = document.createElement('li');
      const name = document.createElement('span');
      const need = document.createElement('strong');
      const detail = document.createElement('small');
      row.dataset.status = method.status;
      row.dataset.mode = mode;
      name.textContent = names[mode];
      need.textContent = format(method.required_mib);
      need.title = method.resident_mib > method.required_mib
        ? `分批预计需要 ${format(method.required_mib)}，同时驻留预计 ${format(method.resident_mib)}`
        : 'GPU 调度预算，包含模型分配余量';
      detail.textContent = method.detail;
      if (method.peak_mib != null) {
        detail.textContent += ` · 同配置实测峰值 ${format(method.peak_mib)}`;
        detail.title = '采样的是抠图进程独显峰值，融合按分批轮换测量';
      }
      row.append(name, need, detail);
      return row;
    }));
    for (const {option, label} of options) {
      const method = methods[option.value];
      const low = method.status === 'low';
      option.classList.toggle('gpu-budget-low', low);
      option.textContent = low ? `${label} · ${method.detail.split(' · ')[0].split('，')[0]}` : label;
    }
    updateSelection();
  }

  async function poll() {
    if (pending || document.hidden || !panel.getClientRects().length) return;
    pending = true;
    try {
      const response = await fetch('/api/gpu-budget', {cache: 'no-store', signal: AbortSignal.timeout(4000)});
      if (!response.ok) throw new Error(`GPU budget HTTP ${response.status}`);
      const snapshot = await response.json();
      budget = snapshot.fast_ocr;
      showEstimate();
      const signature = JSON.stringify([snapshot.gpu, snapshot.methods]);
      if (signature !== previous) render(snapshot.gpu, snapshot.methods);
      previous = signature;
    } catch {
      previous = undefined;
      budget = undefined;
      showEstimate();
      summary.textContent = '暂时无法读取最新显存余量，正在重试';
      summary.removeAttribute('title');
      lastMethods = {};
      for (const row of list.children) {
        if (row.dataset.status === 'cpu') continue;
        row.dataset.status = 'unknown';
        row.lastElementChild.textContent = '状态待更新';
      }
      for (const {option, label} of options) {
        option.classList.remove('gpu-budget-low');
        option.textContent = label;
      }
      updateSelection();
    } finally {
      pending = false;
    }
  }

  poll();
  setInterval(poll, 2000);
  document.addEventListener('visibilitychange', poll);
})();
