import {memoryPanel} from './playground-memory.mjs';
const $ = id => document.getElementById(id);
const preview = document.body.hasAttribute('data-preview');
const markdown = window.markdownit({html:false, linkify:false, breaks:true});
let renderMarkdown = true;

function renderMessage(node) {
  node.dataset.rawMode = String(!renderMarkdown);
  if (renderMarkdown) node.innerHTML = markdown.render(node.dataset.raw || '');
  else node.textContent = node.dataset.raw || '';
}
for (const mode of ['markdown', 'raw']) {
  $('view-' + mode).onclick = () => {
    renderMarkdown = mode === 'markdown';
    $('view-markdown').setAttribute('aria-pressed', String(renderMarkdown));
    $('view-raw').setAttribute('aria-pressed', String(!renderMarkdown));
    for (const node of document.querySelectorAll('#history .message-content')) renderMessage(node);
  };
}

function drawWave() {
  const canvas = $('wave');
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const density = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = width * density;
  canvas.height = height * density;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.scale(density, density);
  const color = ctx.createLinearGradient(0, 0, width, height);
  color.addColorStop(0, '#529e9d');
  color.addColorStop(.52, '#baf8dc');
  color.addColorStop(1, '#64d4c7');
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  for (let row = 0; row < 63; row++) {
    const v = row / 62;
    ctx.beginPath();
    for (let col = 0; col <= 180; col++) {
      const u = col / 180;
      const y = .49 + .27 * Math.sin(u * 6.9 + v * 2.1)
        + (v - .5) * (.5 + .45 * Math.cos(u * 7.2)) - .13 * u;
      if (col === 0) ctx.moveTo(0, y * height);
      else ctx.lineTo(u * width, y * height);
    }
    ctx.globalAlpha = .35 + .45 * Math.sin(Math.PI * v);
    ctx.stroke();
  }
}
new ResizeObserver(drawWave).observe($('wave'));
for (const button of document.querySelectorAll('[data-prompt]')) {
  button.onclick = () => {
    $('prompt').value = button.dataset.prompt;
    $('prompt').focus(); controls();
  };
}
$('prompt').onkeydown = event => {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    if (!$('send').disabled) $('compose').requestSubmit();
  }
};
let session = '', messages = [], busy = false, from = null;
let activeMode = 'chat', online = false, startingScreen = false;
let activeGeneration = null;
let modelState = {state:'unloaded'};
const isQwen4B = id => id === 'Qwen3-4B' || id === 'mate80-pro/Qwen3-4B';
let requested4B = false;
const splitPhone = 'kirin9050-pro';
const splitModel = 'Qwen3.5-35B-A3B';
const footprint = memoryPanel($, blocks => request('/v1/model/load', {model:splitModel, blocks}));
const onSplitPhone = () => $('phone').value === splitPhone;
const residentModel = () => !onSplitPhone() && ($('models').value.startsWith('Qwen3.5') || isQwen4B($('models').value));
// Production split-long runs, 2026-12-28. Each tuple holds the real input count,
// physical rows, load ms, prefill step ms, decode intervals and total decode ms.
const splitRuns = [
  [21, 64, 9420.959, 543.207, 511, 12695.759],
  [146, 192, 4707.578, 941.651, 63, 2561.371],
  [257, 320, 5058.454, 736.170, 63, 2556.169],
  [513, 576, 3393.863, 764.716, 63, 1906.196],
  [896, 896, 4554.797, 845.932, 63, 1788.957],
  [1025, 1088, 3129.374, 1148.978, 63, 1945.629],
  [1920, 1920, 3339.266, 1642.314, 63, 1981.330],
  [3840, 3840, 3172.963, 3073.539, 63, 2208.238],
  [4002, 4032, 4220.301, 3228.396, 63, 2845.069],
  [4096, 4096, 3212.154, 3268.632, 63, 2544.213],
];
function formatMetrics({input_tokens, rows, load_ms, prefill_ms, decode_tps, preloaded, memory, first_ms}) {
  const values = [];
  if (Number.isFinite(first_ms)) values.push(`首段等待 ${(first_ms / 1000).toFixed(2)} 秒`);
  if (input_tokens && rows) values.push(`输入 ${input_tokens} → ${rows} 行`);
  if (Number.isFinite(load_ms)) values.push(`${preloaded ? "预加载" : "加载"} ${(load_ms / 1000).toFixed(2)} 秒`);
  if (Number.isFinite(prefill_ms)) {
    const rate = input_tokens && prefill_ms > 0 ? `（${Math.round(input_tokens * 1000 / prefill_ms)} token/s）` : '';
    values.push(`预填充 ${prefill_ms.toFixed(1)} 毫秒${rate}`);
  }
  if (memory?.streaming) values.push('专家按需读取');
  if (Number.isFinite(decode_tps)) values.push(`解码 ${decode_tps.toFixed(2)} token/s`);
  if (memory?.peak_kib > 0) values.push(`峰值 RSS ${(memory.peak_kib / 2 ** 20).toFixed(2)} GiB`);
  return values.join(' · ');
}
const recordedRun = $('qwen35-run');
for (const [tokens, , , , intervals] of splitRuns) {
  const task = tokens === 21 ? '快速排序' : '代码任务';
  recordedRun.add(new Option(`${task} · ${tokens} 输入 / ${intervals + 1} 输出`));
}
recordedRun.onchange = () => {
  const [input_tokens, rows, load_ms, prefill_ms, count, ms] = splitRuns[recordedRun.selectedIndex];
  $('qwen35-stats').textContent = formatMetrics({input_tokens, rows, load_ms, prefill_ms, decode_tps:count * 1000 / ms});
};
recordedRun.onchange();

$('copy').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('sample').textContent);
    $('feedback').textContent = '命令已复制。';
  } catch { $('feedback').textContent = '请选中示例并复制。'; }
};
// Both hosted Playgrounds use the Cloudflare Pages WebSocket endpoint.
const sharedEndpoint = 'wss://msl-kanban.pages.dev/api/playground/playground';
const hosted = location.hostname === 'msl-kanban.pages.dev' || location.hostname === 'msl-kanban.vercel.app';
// The relay permits one request per socket. Negotiate the next connection
// while the user is composing, without transmitting a draft or starting a job.
let spare, spareTimeout;
function closeSpare() {
  clearTimeout(spareTimeout);
  spare?.close();
  spare = null;
}
function prepareSocket() {
  if (!hosted || !online || busy || preview || !onSplitPhone() || document.hidden || spare) return;
  const socket = new WebSocket(sharedEndpoint + '-9050');
  spare = socket;
  socket.onclose = () => { if (spare === socket) spare = null; };
  spareTimeout = setTimeout(closeSpare, 30000);
}
$('prompt').addEventListener('focus', prepareSocket);
$('prompt').addEventListener('input', prepareSocket);
document.addEventListener('visibilitychange', () => { if (document.hidden) closeSpare(); });
function sharedRequest(path, body, signal) {
  return new Promise((resolve, reject) => {
    const phone = $('phone').value;
    const reuse = onSplitPhone() && path === '/v1/chat/completions' && spare && spare.readyState <= WebSocket.OPEN;
    const socket = reuse ? spare : new WebSocket(onSplitPhone() ? sharedEndpoint + '-9050' : sharedEndpoint);
    if (reuse) { spare = null; clearTimeout(spareTimeout); }
    let controller, settled = false, ended = false;
    const stream = new ReadableStream({
      start(c) { controller = c; },
      cancel() { socket.close(); },
    });
    const abort = () => {
      if (ended) return;
      ended = true;
      const error = new DOMException('生成已停止', 'AbortError');
      if (!settled) reject(error);
      controller.error(error);
      socket.close();
    };
    if (signal?.aborted) { abort(); return; }
    signal?.addEventListener('abort', abort, {once:true});
    const submit = () => socket.send(JSON.stringify({path, body, phone}));
    if (socket.readyState === WebSocket.OPEN) submit();
    else socket.onopen = submit;
    socket.onmessage = event => {
      if (ended) return;
      try {
        const item = JSON.parse(event.data);
        if (item.status) {
          settled = true;
          resolve(new Response(stream, {status:item.status, headers:{'Content-Type':item.content_type}}));
        } else if (item.data !== undefined) controller.enqueue(new TextEncoder().encode(item.data));
        else if (item.end) { ended = true; controller.close(); socket.close(); }
        else if (item.error) { ended = true; controller.error(Error(item.error)); socket.close(); if (!settled) reject(Error(item.error)); }
      } catch (error) { if (!settled) reject(error); else controller.error(error); socket.close(); }
    };
    socket.onerror = () => { if (!settled) reject(Error('暂时无法连接模型服务。')); };
    socket.onclose = () => { signal?.removeEventListener('abort', abort); if (ended) return; if (!settled) reject(Error('暂时无法连接模型服务。')); else if (!ended) controller.error(Error('模型连接中断。')); };
  });
}
function modelFetch(path, body, signal) {
  if (hosted) return sharedRequest(path, body, signal);
  return fetch(path, {signal, method: body ? 'POST' : 'GET', headers: {'X-Phone-Type':$('phone').value, ...(body ? {'Content-Type':'application/json'} : {})}, body:body ? JSON.stringify(body) : undefined, cache:'no-store', redirect:'error'});
}
async function request(path, body, lease) {
  const headers = {'X-Phone-Type': $('phone').value};
  if (lease) headers['X-Device-Session'] = lease;
  if (body) headers['Content-Type'] = 'application/json';
  const response = hosted && path.startsWith('/v1/') ? await sharedRequest(path, body) : await fetch(path, {
    method: body ? 'POST' : 'GET', headers, body: body && JSON.stringify(body),
    cache: 'no-store', redirect: 'error'
  });
  if (!response.headers.get('content-type')?.includes('application/json'))
    throw Error('当前站点尚未接入 dog 网关。');
  const result = await response.json();
  if (!response.ok) throw Error(result.error?.message || '请求失败，请重新连接。');
  return result;
}
function controls() {
  $('phone').disabled = busy || !!session || startingScreen;
  $('send').disabled = busy || !online || preview || (residentModel() && modelState.state !== 'ready') || !$('prompt').value.trim();
  $('model-lifecycle').hidden = !residentModel();
  $('load-model').disabled = busy || !online || preview || ['loading','checking','generating'].includes(modelState.state);
  $('load-model').textContent = modelState.state === 'ready' ? '卸载模型' : modelState.state === 'loading' ? '加载中…' : modelState.state === 'unavailable' ? '重试连接' : '加载模型';
  $('model-state').textContent = ({ready:'模型已加载',loading:'正在加载模型…',unloaded:'模型未加载',checking:'正在检查模型状态…',generating:'模型正在生成',unavailable:'模型连接异常'})[modelState.state] || '模型未加载';
  $('model-state-help').textContent = modelState.error || (modelState.state === 'ready' ? '已常驻手机 · 默认直接回答 · 后续对话复用模型' + (modelState.load_ms ? ' · 加载耗时 ' + (modelState.load_ms / 1000).toFixed(1) + ' 秒' : '') : modelState.state === 'loading' ? '大模型首次加载较慢，请稍候；可点击停止生成取消加载。' : '先加载模型，再发送消息。');
  $('send').textContent = busy ? '处理中…' : '发送 ↑';
  $('send').hidden = !!activeGeneration;
  $('stop-generation').hidden = !activeGeneration;
  $('stop-generation').disabled = !!activeGeneration?.stopping;
  $('stop-generation').textContent = activeGeneration?.stopping ? '正在停止…' : '■ 停止生成';
  $('compose-hint').textContent = preview ? '离线预览 · 可编辑提示词，不发送到真机' : !online ? '连接服务后可发送；你可以先编写提示词' : '⌘ / Ctrl + Enter 发送 · Enter 换行';
  $('chat-context').textContent = online ? $('models').selectedOptions[0]?.textContent + ' · 切换模型将开始新对话' : '等待连接 · 草稿可以先写好';
  $('retry').disabled = busy;
  $('copy').disabled = !online || hosted;
  $('clear').disabled = busy || !messages.length;
  $('start').disabled = busy || !online || !!session || preview || hosted;
  $('models').disabled = !online || busy || !!session || startingScreen;
  const split = $('choose-qwen35');
  split.disabled = $('phone').disabled || onSplitPhone();
  split.textContent = !onSplitPhone() ? '切换到 9050 Pro' : online ? '已选择' : busy ? '连接中…' : '真机离线';
  const option = Array.from($('models').options).find(item => isQwen4B(item.value));
  const selected = option && $('models').value === option.value;
  const choose = $('choose-qwen4b');
  $('qwen4b-card').hidden = $('phone').value !== 'mate80-pro';
  choose.disabled = $('models').disabled || !option || selected;
  choose.value = option?.value || '';
  choose.textContent = !online ? '等待连接' : !option ? '待接入真机' : selected ? '已选择' : '选择此模型';
}
$('prompt').addEventListener('input', controls);
function connection(state, title, help) {
  $('connection').closest('.status').dataset.state = state;
  $('connection').textContent = title;
  $('connection-help').textContent = help;
}
function sample() {
  if (hosted) { $('sample').textContent = '网页对话已通过临时共享通路连接真机，HTTP API 暂不对外开放。'; return; }
  const body = {model: $('models').disabled ? '<model-id>' : $('models').value,
    messages: [{role: 'user', content: '你好'}], max_tokens: 1024};
  $('sample').textContent = 'curl ' + (preview ? '"$MSLITE_BASE_URL"' : location.origin) + '/v1/chat/completions \\\n  -H "X-Phone-Type: ' + $('phone').value + '" \\\n  -H "Content-Type: application/json" \\\n  --data-binary @- <<\'JSON\'\n' + JSON.stringify(body, null, 2) + '\nJSON';
}
function reset() {
  messages = [];
  $('history').replaceChildren();
  $('empty').hidden = false;
  controls();
}
function line(role, content) {
  const block = document.createElement('article'), name = document.createElement('strong');
  name.textContent = role;
  block.className = role === '你' ? 'message-user' : 'message-model';
  const message = document.createElement('div');
  message.className = 'message-content';
  message.dataset.raw = content;
  renderMessage(message);
  block.append(name, message);
  $('history').append(block);
  const history = $('history');
  history.scrollTop = history.scrollHeight;
}
async function loadModels() {
  footprint.connect(null);
  closeSpare();
  requested4B = false;
  $('retry').hidden = true;
  busy = true; controls();
  connection('loading', '正在连接服务', '正在获取所选设备的部署模型。');
  try {
    const {data} = preview
      ? {data: onSplitPhone() ? [{id:splitModel}] : [{id:'Qwen3-4B'}, {id:'Qwen3-0.6B'}]}
      : await request('/v1/models');
    if (!Array.isArray(data) || !data.length) throw Error('服务未登记模型。');
    const scoped = data.some(m => /^(mate80-pro|mate70-pro|kirin9050-pro)\//.test(m.id));
    const prefix = $('phone').value + '/';
    // An older relay may return the Mate 80 catalog even for an unknown phone.
    const available = data.filter(m => {
      if (scoped && !m.id.startsWith(prefix)) return false;
      const name = scoped ? m.id.slice(prefix.length) : m.id;
      return onSplitPhone() ? name === splitModel : name !== splitModel;
    });
    if (!available.length) throw Error('所选手机尚未登记部署模型。');
    $('models').replaceChildren(...available.map(m => {
      const name = scoped ? m.id.slice(prefix.length) : m.id;
      return new Option(name === 'Qwen3.5 · 3001（临时）' ? 'Qwen3.5-35B-A3B（实验性）' : name, m.id);
    }));
    online = true;
    if (onSplitPhone() && !preview) footprint.connect(available[0]);
    connection(preview ? 'preview' : 'ready', preview ? '离线预览' : '模型服务已连接', preview ? '示例模型仅供查看界面，不会发送请求或操作手机。' : onSplitPhone() ? '每轮都包含此前的对话内容。回复下方显示首段等待时间和设备耗时。' : '已获取部署模型；发送消息时将在真机上加载并运行。');
    reset();
  } catch (e) {
    online = false;
    $('models').replaceChildren(new Option(onSplitPhone() ? splitModel + '（离线）' : '暂无可用模型', ''));
    connection('offline', onSplitPhone() ? '麒麟 9050 Pro 暂未连接' : '暂未连接模型服务', e.message + ' 可先浏览界面、编写提示词，服务就绪后点击重新连接。');
    $('retry').hidden = false;
  } finally { busy = false; controls(); sample(); await refreshModelState(); }
}
$('retry').onclick = loadModels;
$('phone').onchange = () => {
  online = false;
  reset();
  $('feedback').textContent = '';
  $('screenState').textContent = '';
  $('models').replaceChildren(new Option('正在加载模型…', ''));
  loadModels();
};
// Coalesce incoming fragments, then render the final batch immediately.
function createTypewriter(node) {
  let target = '', timer = null;
  function flush() {
    if (timer === null) return;
    clearTimeout(timer);
    timer = null;
    const history = $('history');
    const follow = history.scrollHeight - history.scrollTop - history.clientHeight <= 24;
    node.dataset.raw = target;
    renderMessage(node);
    if (follow) history.scrollTop = history.scrollHeight;
  }
  return {
    append(text) {
      target += text;
      if (timer === null) timer = setTimeout(flush, 32);
    },
    stop() { flush(); return target; },
    drain: flush,
  };
}

$('compose').onsubmit = async event => {
  event.preventDefault();
  const draft = $('prompt').value;
  const content = draft.trim();
  if (!content || busy || !online || preview || (residentModel() && modelState.state !== 'ready')) return;
  $('prompt').value = '';
  const next = [...messages, {role:'user', content}];
  const model = $('models').value;
  const generation = {id:crypto.randomUUID().replaceAll('-', ''), model, controller:new AbortController(), stopping:false, stopped:false};
  activeGeneration = generation;
  busy = true; controls(); $('feedback').textContent = '';
  $('empty').hidden = true;
  line('你', content);
  $('pending').hidden = false; $('history').setAttribute('aria-busy','true');
  let typewriter, metrics, firstMs;
  const started = performance.now();
  if (onSplitPhone()) footprint.begin();
  try {
    const response = await modelFetch('/v1/chat/completions', {model, messages:next, max_tokens:1024, stream:true, request_id:generation.id}, generation.controller.signal);
    if (!response.ok) {
      const error = await response.json();
      throw Error(error.error?.message || '请求失败，请重新连接。');
    }
    if (!response.headers.get('content-type')?.includes('text/event-stream') || !response.body)
      throw Error('服务暂不支持流式输出。');
    $('empty').hidden = true;
    line($('models').selectedOptions[0].textContent, '');
    const answerBlock = $('history').lastElementChild;
    const answerText = answerBlock.querySelector('.message-content');
    typewriter = createTypewriter(answerText);
    generation.writer = typewriter;
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = '', answer = '', done = false;
    while (true) {
      const chunk = await reader.read();
      if (generation.stopped) throw new DOMException('生成已停止', 'AbortError');
      buffer += decoder.decode(chunk.value || new Uint8Array(), {stream: !chunk.done});
      const events = buffer.split('\n\n');
      buffer = events.pop();
      for (const event of events) {
        if (!event.startsWith('data: ')) continue;
        const data = event.slice(6);
        if (data === '[DONE]') { done = true; continue; }
        const item = JSON.parse(data);
        if (item.error) throw Error(item.error.message);
        if (onSplitPhone() && item.memory) footprint.sample(item.memory);
        if (onSplitPhone() && item.metrics) metrics = item.metrics;
        const text = item.choices?.[0]?.delta?.content || '';
        if (text) {
          firstMs ??= performance.now() - started;
          $('pending').hidden = true;
          answer += text;
          typewriter.append(text);
        }
      }
      if (chunk.done) break;
    }
    typewriter.drain();
    if (generation.stopPromise) await generation.stopPromise;
    if (generation.stopped) throw new DOMException('生成已停止', 'AbortError');
    if (!done) throw Error('生成中断，请重试。');
    if (metrics) {
      const stats = document.createElement('p');
      stats.className = 'section-hint turn-stats';
      stats.textContent = formatMetrics({...metrics, first_ms:firstMs});
      answerBlock.append(stats);
    }
    messages = [...next, {role:'assistant', content:answer}];
    $('feedback').textContent = '';
  } catch (e) {
    if (generation.stopPromise) await generation.stopPromise;
    if (generation.stopped) {
      const partial = typewriter?.stop() || '';
      messages = partial ? [...next, {role:'assistant', content:partial}] : next;
      $('feedback').textContent = '已停止生成，已保留当前回复。';
    } else {
      if (typewriter) typewriter.drain();
      $('feedback').textContent = e.message;
      if (!$('prompt').value) $('prompt').value = draft;
    }
  }
  finally {
    activeGeneration = null;
    busy = false;
    $('pending').hidden = true;
    $('history').setAttribute('aria-busy','false');
    controls();
    if (onSplitPhone()) footprint.finish(metrics);
    await refreshModelState();
  }
};
async function refreshModelState() {
  if (isQwen4B($('models').value) && !requested4B) {
    modelState = {state:'unloaded'}; controls(); return;
  }
  if (!residentModel() || !online || preview) return;
  const model = $('models').value;
  modelState = {state:'checking'}; controls();
  try {
    const state = await request('/v1/model/status', {model});
    if ($('models').value === model) modelState = state;
  } catch (error) {
    if ($('models').value === model) modelState = {state:'unloaded',error:error.message};
  }
  controls();
}
$('load-model').onclick = async () => {
  if (busy || !residentModel()) return;
  if (modelState.state === 'unavailable') {
    await refreshModelState();
    if (modelState.state !== 'unloaded') return;
  }
  const model = $('models').value;
  if (modelState.state === 'ready') {
    busy = true; controls();
    try { modelState = await request('/v1/model/unload', {model}); }
    catch (error) { $('feedback').textContent = error.message; }
    finally { busy = false; controls(); }
    return;
  }
  const generation = {id:crypto.randomUUID().replaceAll('-', ''), model, kind:'load', controller:new AbortController(), stopping:false, stopped:false};
  activeGeneration = generation; busy = true;
  if (isQwen4B(model)) requested4B = true;
  modelState = {state:'loading'}; controls(); $('feedback').textContent = '';
  try {
    modelState = await request('/v1/model/load', {model, request_id:generation.id});
    const deadline = Date.now() + 190000;
    while (modelState.state === 'loading' && !generation.stopped && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 1500));
      if (generation.stopped) break;
      modelState = await request('/v1/model/status', {model}); controls();
    }
    if (generation.stopPromise) await generation.stopPromise;
    if (generation.stopped) $('feedback').textContent = '已取消模型加载。';
    else if (modelState.state !== 'ready') throw Error(modelState.error || '模型尚未就绪，请重试。');
  } catch (error) { $('feedback').textContent = error.message; }
  finally { activeGeneration = null; busy = false; await refreshModelState(); controls(); }
};
$('stop-generation').onclick = async () => {
  const generation = activeGeneration;
  if (!generation || generation.stopping) return;
  generation.stopping = true; controls();
  generation.stopPromise = (async () => {
  try {
    const response = await modelFetch('/v1/chat/cancel', {model:generation.model, request_id:generation.id});
    const result = await response.json();
    if (!response.ok || result.status !== 'stopped') throw Error(result.error?.message || '停止失败，请重试。');
    if (activeGeneration !== generation) return;
    generation.stopped = true;
    generation.writer?.stop();
    generation.controller.abort();
  } catch (error) {
    if (activeGeneration === generation) {
      generation.stopping = false;
      $('feedback').textContent = '未确认停止：' + error.message;
      controls();
    }
  }
  })();
  await generation.stopPromise;
};
$('models').onchange = () => {requested4B = false; reset(); $('feedback').textContent = ''; sample(); refreshModelState();};
$('choose-qwen35').onclick = () => {
  $('modes').querySelector('[data-mode="chat"]').click();
  $('phone').value = splitPhone;
  $('phone').dispatchEvent(new Event('change'));
};
$('choose-qwen4b').onclick = () => {
  $('models').value = $('choose-qwen4b').value;
  $('models').dispatchEvent(new Event('change'));
  $('modes').querySelector('[data-mode="chat"]').click();
  $('load-model').scrollIntoView({block:'nearest'});
};
$('clear').onclick = () => {
  reset();
  footprint.newChat();
};
function forget() {
  $('standby').hidden = false;
  session = ''; from = null; $('screen').hidden = true; $('screen').removeAttribute('src');
  $('end').hidden = true; controls();
}
async function release() {
  const lease = session;
  forget();
  try { if (lease) await request('/device/end', {}, lease); $('screenState').textContent = ''; }
  catch (e) { $('screenState').textContent = e.message; }
}
async function frames(lease) {
  try {
    while (lease === session) {
      const frame = await request('/device/frame', {}, lease);
      if (lease !== session) return;
      $('screen').src = 'data:image/png;base64,' + frame.png;
      $('standby').hidden = true;
      $('screen').hidden = false; $('screenState').textContent = '';
      await new Promise(resolve => setTimeout(resolve, 900));
    }
  } catch (e) {
    if (lease === session) { await release(); $('screenState').textContent = e.message; }
  }
}
$('start').onclick = async () => {
  startingScreen = true; controls();
  $('start').disabled = true; $('screenState').textContent = '正在打开 App…';
  try {
    session = (await request('/device/start', {})).session;
    if (activeMode !== 'device') { await release(); return; }
    controls(); $('end').hidden = false; frames(session);
  } catch (e) { $('screenState').textContent = e.message; }
  finally { startingScreen = false; controls(); }
};
$('end').onclick = release;
const screen = $('screen');
function point(e) {
  const r = screen.getBoundingClientRect();
  return [Math.max(0, Math.min(screen.naturalWidth-1, Math.floor((e.clientX-r.left)*screen.naturalWidth/r.width))),
          Math.max(0, Math.min(screen.naturalHeight-1, Math.floor((e.clientY-r.top)*screen.naturalHeight/r.height)))];
}
screen.onpointerdown = e => {
  if (!session || !screen.naturalWidth || !e.isPrimary || e.button !== 0) return;
  from = point(e); screen.setPointerCapture(e.pointerId);
};
screen.onpointercancel = () => { from = null; };
screen.onpointerup = async e => {
  if (!from || !session || !e.isPrimary) return;
  const to = point(e), swipe = Math.hypot(to[0]-from[0], to[1]-from[1]) > 12;
  const body = {gesture:swipe?'swipe':'click',points:swipe?[...from,...to]:to};
  from = null;
  try { await request('/device/input', body, session); }
  catch (error) { $('screenState').textContent = error.message; }
};
for (const button of $('modes').querySelectorAll('button')) button.onclick = () => {
  activeMode = button.dataset.mode;
  for (const item of $('modes').querySelectorAll('button')) {
    const selected = item.dataset.mode === activeMode;
    $(item.dataset.mode).hidden = !selected;
    item.setAttribute('aria-pressed', selected);
  }
  if (session && activeMode !== 'device') release();
};
const selectedPhone = new URLSearchParams(location.search).get('phone') || (hosted ? splitPhone : '');
if (Array.from($('phone').options).some(option => option.value === selectedPhone)) $('phone').value = selectedPhone;
sample();
loadModels();
