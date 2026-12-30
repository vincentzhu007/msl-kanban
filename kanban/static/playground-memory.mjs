// Measured 2026-12-30 on CMM-AL10 with the 258aa99209 MSL and streaming prefill.
// Fallback data for a gateway without live telemetry. Keep this separate from live turns.
const reference = {
  rss_kib: 3127364, peak_kib: 3955696, slab_bytes: 1676594688, streaming: true, native_slots: 800, phase: 'done',
  trace: [
    160764, 651016, 651020, 651008, 1642540, 1740708, 1740844, 1697572, 1725896, 1738552,
    1750468, 1763148, 1775076, 1787356, 1781356, 1464376, 1260328, 1721872, 1712716, 1686436,
    1998072, 2112884, 2223248, 2576288, 2771440, 2679892, 2355208, 2461736, 2523060, 2794872,
    3007728, 3203156, 2801948, 3334072, 2964764, 3011460, 3037424, 3345000, 3574568, 3557396,
    3523036, 3156492, 3127364,
  ],
};
const phases = {load:'加载模型', ready:'预加载完成', prefill:'预填充', decode:'解码', done:'生成结束'};
const unitNote = '进程 RSS 与 NPU 共享缓冲区可能重叠，请勿相加。';
const gib = bytes => Number.isFinite(bytes) && bytes > 0 ? (bytes / 2 ** 30).toFixed(2) + ' GiB' : '—';

export function memoryPanel($, load) {
  let supported = false, trace = [], epoch = 0, timer, blocks = 0, deferred = false, nextTurn = false;
  function streamingNote(sample) {
    return `按需读取专家，使用 ${sample.native_slots} 个缓存槽位。` + unitNote;
  }
  function paint(sample, source) {
    $('memory-source').textContent = source;
    $('rss-label').textContent = sample?.phase === 'done' ? '结束时 RSS' : '进程 RSS';
    $('rss').textContent = gib(sample?.rss_kib * 1024);
    $('rss-peak').textContent = gib(sample?.peak_kib * 1024);
    $('slabs').textContent = gib(sample?.slab_bytes);
    $('experts').textContent = sample?.streaming ? '按需读取'
      : Number.isInteger(sample?.experts) ? sample.experts.toLocaleString('en-US') : '—';
    $('memory-phase').textContent = phases[sample?.phase] || '等待采样';
    const peak = Math.max(...trace, sample?.peak_kib || 1);
    const points = trace.map((v, i) => (220 * i / Math.max(1, trace.length - 1)).toFixed(1) + ' ' + (41 - 38 * v / peak).toFixed(1));
    const line = points.length > 1 ? 'M' + points.join(' L') : '';
    $('rss-line').setAttribute('d', line);
    $('rss-area').setAttribute('d', line ? line + ' L220 42 L0 42 Z' : '');
  }
  function invalidate() {
    clearTimeout(timer);
    deferred = false;
    $('warm-again').hidden = true;
    return ++epoch;
  }
  function retry(message) {
    $('preload-state').textContent = message;
    $('warm-again').hidden = false;
  }
  async function warm() {
    if (!supported) return;
    const run = invalidate();
    if (document.hidden) {
      deferred = true;
      return;
    }
    $('preload-state').textContent = '正在准备模型…';
    try {
      const result = await load(blocks);
      if (run !== epoch) return;
      if (result.state !== 'ready' || !(result.expires_in > 0)) throw Error();
      $('preload-state').textContent = '模型和专家已就绪';
      trace = (result.loading || []).filter(Number.isFinite).slice(-180);
      if (result.memory?.rss_kib) trace.push(result.memory.rss_kib);
      paint(result.memory, nextTurn ? '下一轮预加载' : '预加载采样');
      if (result.memory?.streaming) {
        $('preload-state').textContent = '模型已就绪 · 专家按需读取';
        $('memory-note').textContent = streamingNote(result.memory);
      } else if (result.memory?.prime_bytes) {
        const missing = result.memory.missing_bytes;
        const coverage = missing ? `${(missing / 1024).toLocaleString('zh-CN')} KiB 未驻留` : '缺页 0';
        if (missing) $('preload-state').textContent = '模型已就绪 · 专家缓存部分驻留';
        $('memory-note').textContent = `已检查 ${gib(result.memory.prime_bytes)} 专家缓存，${coverage}。空闲约 90 秒后释放。` + unitNote;
      }
      timer = setTimeout(() => {
        if (run !== epoch) return;
        retry('预加载已过期 · 仍可发送');
        $('memory-source').textContent = '上次采样';
      }, result.expires_in * 1000);
    } catch {
      if (run === epoch) retry('预加载暂不可用 · 仍可发送');
    }
  }
  $('warm-again').onclick = warm;
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && deferred) warm();
  });
  function newChat() {
    if (!supported) return;
    blocks = 0;
    nextTurn = false;
    trace = [];
    $('memory-note').textContent = '每轮结束后预加载下一轮，空闲约 90 秒后释放。' + unitNote;
    paint(null, '真机采样');
    warm();
  }
  return {
    newChat,
    connect(model) {
      invalidate();
      supported = !!(model?.preload && model.memory);
      $('footprint').hidden = !model;
      $('footprint').dataset.live = String(supported);
      if (!model) return;
      if (supported) {
        newChat();
      } else {
        $('preload-state').textContent = '当前网关按需加载';
        $('memory-note').textContent = '网关暂未提供预加载和实时内存。图中为 9050 Pro 按需读取专家的实测样例（4,096 输入 / 512 输出），与本轮对话无关。' + unitNote;
        trace = reference.trace;
        paint(reference, '实测样例 · 非实时');
      }
    },
    begin() {
      if (!supported) return;
      invalidate();
      trace = [];
      $('memory-note').textContent = '加载、预填充和解码期间采集 RSS，折线按采样顺序显示。' + unitNote;
      $('preload-state').textContent = '正在处理本轮请求…';
      paint(null, '本轮采样');
    },
    sample(data) {
      if (!supported || !Number.isFinite(data?.rss_kib)) return;
      trace.push(data.rss_kib);
      if (trace.length > 360) trace = trace.filter((_, i) => i % 2 === 0);
      paint(data, data.phase === 'done' ? '本轮结束' : '本轮采样');
      if (data.streaming) $('memory-note').textContent = streamingNote(data);
      $('preload-state').textContent = phases[data.phase] || '正在生成';
    },
    finish(metrics) {
      if (!supported) return;
      if (metrics) {
        blocks = metrics.next_blocks || 0;
        nextTurn = true;
        warm();
      } else {
        retry('本轮已中断');
      }
    },
  };
}
