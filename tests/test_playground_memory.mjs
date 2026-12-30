import test from 'node:test';
import assert from 'node:assert/strict';
import {memoryPanel} from '../kanban/static/playground-memory.mjs';

const model = {preload:true, memory:true};
const sample = {phase:'ready', rss_kib:2 ** 22, peak_kib:5 * 2 ** 20, slab_bytes:2 ** 30,
                experts:6400, prime_bytes:4968153088, missing_bytes:0};
const ready = {state:'ready', expires_in:80, loading:[100, 200], memory:sample};

function setup(t, load) {
  const elements = new Map();
  const $ = id => {
    if (!elements.has(id)) elements.set(id, {dataset:{}, setAttribute(k,v) { this[k] = v; }});
    return elements.get(id);
  };
  globalThis.document = {hidden:false, addEventListener(name, fn) { this[name] = fn; }};
  const panel = memoryPanel($, load);
  t.after(() => { panel.connect(null); delete globalThis.document; });
  return {panel, $};
}

test('launch and next turn prime experts without sending messages', async t => {
  const calls = [];
  const {panel, $} = setup(t, async width => { calls.push(width); return ready; });
  panel.connect(model);
  await Promise.resolve();
  assert.deepEqual(calls, [0]);
  assert.equal($('experts').textContent, '6,400');
  assert.match($('memory-note').textContent, /缺页 0/);
  panel.begin();
  panel.sample(sample);
  panel.sample({...sample, phase:'decode', rss_kib:2 ** 20});
  assert.equal($('rss').textContent, '1.00 GiB');
  assert.equal($('rss-peak').textContent, '5.00 GiB');
  assert.equal($('slabs').textContent, '1.00 GiB');
  assert.equal($('memory-phase').textContent, '解码');
  assert.match($('rss-line').d, /^M.* L/);
  panel.finish({next_blocks:3});
  await Promise.resolve();
  assert.deepEqual(calls, [0, 3]);
  assert.equal($('memory-source').textContent, '下一轮预加载');
});

test('legacy catalog keeps the measurement separate from actual replies', t => {
  const {panel, $} = setup(t, () => assert.fail('unexpected load'));
  panel.connect({id:'Qwen3.5-35B-A3B'});
  panel.begin();
  panel.finish({load_ms:4500});
  assert.match($('memory-source').textContent, /非实时/);
  assert.match($('memory-note').textContent, /样例/);
  assert.equal($('footprint').dataset.live, 'false');
});

test('a late preload cannot overwrite active telemetry or change devices', async t => {
  let complete;
  const {panel, $} = setup(t, () => new Promise(resolve => { complete = resolve; }));
  panel.connect(model);
  panel.begin();
  panel.sample({...sample, phase:'prefill'});
  complete(ready);
  await Promise.resolve();
  assert.equal($('memory-phase').textContent, '预填充');
  panel.finish({next_blocks:0});
  panel.connect(null);
  complete(ready);
  await Promise.resolve();
  assert.equal($('footprint').hidden, true);
});

test('hidden tabs defer preload and partial cache residency is labeled', async t => {
  let count = 0;
  const {panel, $} = setup(t, async () => {
    count++;
    return {...ready, memory:{...sample, missing_bytes:258048}};
  });
  document.hidden = true;
  panel.connect(model);
  assert.equal(count, 0);
  document.hidden = false;
  document.visibilitychange();
  await Promise.resolve();
  assert.equal(count, 1);
  assert.match($('memory-note').textContent, /252 KiB 未驻留/);
  assert.match($('preload-state').textContent, /部分驻留/);
});

test('streamed experts are not shown as a primed cache', async t => {
  const ring = {rss_kib:1740708, peak_kib:1791732, phase:'ready', experts:0, streaming:true, native_slots:800};
  const {panel, $} = setup(t, async () => ({...ready, memory:ring}));
  panel.connect(model);
  await Promise.resolve();
  assert.match($('preload-state').textContent, /模型已就绪.*按需读取/);
  assert.match($('memory-note').textContent, /800/);
  assert.doesNotMatch($('memory-note').textContent, /缺页/);
  panel.begin();
  panel.sample({...ring, phase:'prefill'});
  assert.equal($('experts').textContent, '按需读取');
  assert.match($('memory-note').textContent, /800/);
  assert.equal($('memory-phase').textContent, '预填充');
});

test('short standby and next-turn memory are labeled independently', async t => {
  const ring = {rss_kib:1643704, peak_kib:1696548, phase:'ready', experts:0, streaming:true, native_slots:1248};
  const {panel, $} = setup(t, async width => width === 0 ? {...ready, memory:ring} : ready);
  panel.connect(model);
  await Promise.resolve();
  assert.match($('memory-note').textContent, /1248/);
  assert.doesNotMatch($('memory-note').textContent, /长提示词/);
  panel.begin();
  panel.sample({...ring, phase:'done', peak_kib:2008148});
  assert.equal($('rss-peak').textContent, '1.92 GiB');
  document.hidden = true;
  panel.finish({next_blocks:1});
  assert.equal($('memory-source').textContent, '本轮结束');
  document.hidden = false;
  document.visibilitychange();
  await Promise.resolve();
  assert.equal($('memory-source').textContent, '下一轮预加载');
  assert.equal($('experts').textContent, '6,400');
  panel.newChat();
  await Promise.resolve();
  assert.equal($('memory-source').textContent, '预加载采样');
  assert.match($('memory-note').textContent, /1248/);
  assert.equal($('experts').textContent, '按需读取');
});
