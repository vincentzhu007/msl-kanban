// A v100 cold run on CMM-AL10, 26 input tokens, 64 rows, 2026-12-29.
// These are samples from one request, never substituted for live telemetry.
const reference = {
  rss_kib: 1223584, peak_kib: 5580184, slab_bytes: 1684407808, experts: 6400, phase: 'done',
  trace: [168624, 168980, 1124920, 1191740, 2521288, 3839248, 4995064, 5518784,
          5526728, 5527256, 5529592, 2019876, 1530696, 1223584],
};
const phases = {load:'加载模型', ready:'预加载完成', prefill:'预填充', decode:'解码', done:'生成结束'};
const unitNote = '进程 RSS 与 NPU 共享缓冲区可能重叠，请勿相加。';
const gib = bytes => Number.isFinite(bytes) && bytes > 0 ? (bytes / 2 ** 30).toFixed(2) + ' GiB' : '—';

export function memoryPanel($, load) {
  let supported = false, trace = [], epoch = 0, timer, blocks = 0, deferred = false;
  function paint(sample, source) {
    $('memory-source').textContent = source;
    $('rss-label').textContent = sample?.phase === 'done' ? '结束时 RSS' : '进程 RSS';
    $('rss').textContent = gib(sample?.rss_kib * 1024);
    $('rss-peak').textContent = gib(sample?.peak_kib * 1024);
    $('slabs').textContent = gib(sample?.slab_bytes);
    $('experts').textContent = Number.isInteger(sample?.experts) ? sample.experts.toLocaleString('en-US') : '—';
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
    $('preload-state').textContent = '正在预加载模型和专家…';
    try {
      const result = await load(blocks);
      if (run !== epoch) return;
      if (result.state !== 'ready' || !(result.expires_in > 0)) throw Error();
      $('preload-state').textContent = '模型和专家已就绪';
      trace = (result.loading || []).filter(Number.isFinite).slice(-180);
      if (result.memory?.rss_kib) trace.push(result.memory.rss_kib);
      paint(result.memory, '预加载采样');
      if (result.memory?.prime_bytes) {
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
  return {
    connect(model) {
      invalidate();
      blocks = 0;
      trace = [];
      supported = !!(model?.preload && model.memory);
      $('footprint').hidden = !model;
      $('footprint').dataset.live = String(supported);
      if (!model) return;
      if (supported) {
        $('memory-note').textContent = '每轮结束后预加载下一轮，空闲约 90 秒后释放。' + unitNote;
        paint(null, '真机采样');
        warm();
      } else {
        $('preload-state').textContent = '当前网关按需加载';
        $('memory-note').textContent = '网关暂未提供预加载和实时内存。图中为 9050 Pro 实测样例（26 个输入 token），与本轮对话无关。' + unitNote;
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
      $('preload-state').textContent = phases[data.phase] || '正在生成';
    },
    finish(metrics) {
      if (!supported) return;
      if (metrics) {
        blocks = metrics.next_blocks || 0;
        warm();
      } else {
        retry('本轮已中断');
      }
    },
  };
}
