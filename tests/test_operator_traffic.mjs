import assert from 'node:assert/strict';
import test from 'node:test';
import {bandwidthProfile} from '../kanban/static/operators/bandwidth.mjs';

function profile(operator, shapes, attrs = {}, dimensions, params = {}) {
  const inputs = Object.entries(shapes).map(([name, shape]) => ({name, shape}));
  return bandwidthProfile({
    record: {operator, platform: 'kirin9030'},
    case: {spec: {inputs, attrs, dimensions}, ut_params: params, accuracy: {passed: true}},
  });
}

function check(value, read, write) {
  assert.deepEqual([value.readBytes, value.writeBytes], [read, write]);
  assert.ok(value.readFormula && value.writeFormula && Object.keys(value.dimensions).length);
}

test('shared normalization weights, residual output, SwiGLU and mixed-width TopK outputs', () => {
  const x = [1, 64, 2560];
  check(profile('MsRmsNorm', {x: [1, 64, 8, 128], w: [128]}), 131328, 131072);
  check(profile('MsAddRmsNorm', {x, y: x, gamma: [2560]}), 660480, 655360);
  check(profile('MsSwiGlu', {gate: [64, 512]}), 131072, 65536);
  check(profile('MsTopK', {x: [64, 256]}, {k: 8}), 32768, 3072);
  check(profile('MsStaticQuant', {x: [1, 1024, 768]}, {quant_type: 'int8'}), 1572868, 786432);
});

test('INT4 payload, scale records, bias and optional LM skip switch', () => {
  const inputs = {x: [1, 1, 2560], w: [2560, 1024]};
  check(profile('MsMatmulS16S4', inputs, {group_size: 128}), 1358850, 2048);
  check(profile('MsLMHeadS16S4', inputs, {group_size: 128, skip: 0}), 1358854, 2048);
  check(profile('MsLMHeadS16S4', inputs, {group_size: 128, skip: 1}), 4, 0);
  const s8s4 = bytes => profile('MsMatmulS8S4', {}, {group_size: 64}, {M: 4096, K: 64, N: 3360},
    {record_bytes: bytes});
  check(s8s4(2), 389826, 27525120);
  check(s8s4(8), 389826 + 6 * 3360, 27525120);
  assert.equal(s8s4(undefined), null);
  assert.equal(profile('MsMatmulS16S4', inputs, {group_size: 127}), null);
});

test('attention reads the logical prefix once per KV head and one shared mask', () => {
  const attrs = {heads: 32, kv_heads: 8, chunk: 1, head_dim: 128, kv_len: 2048, skip: 1023, use_mask: true};
  const decode = profile('MsAttention', {}, attrs);
  assert.equal(decode.dimensions.L, 1025);
  check(decode, 4208648, 8192);
  check(profile('MsAttention', {}, {...attrs, use_mask: false}), 4208648 - 2050, 8192);
  assert.equal(profile('MsAttention', {}, {...attrs, skip: 2048}), null);
});

test('in-place RoPE charges only the written K/V slices and never the old cache', () => {
  const attrs = {batch: 1, seq_len: 1, query_heads: 32, kv_heads: 8, head_dim: 128, rd: 128, idx: 1024, kv_len: 2048};
  check(profile('MsTransRopeScatterNDUpdate', {}, attrs), 12804, 12288);
  check(profile('MsTransRopeScatterNDUpdate', {}, {...attrs, kv_len: 4096}), 12804, 12288);
  check(profile('MsTransRopeScatterNDUpdate', {}, {...attrs, seq_len: 64}), 819204, 786432);
  assert.equal(profile('MsTransRopeScatterNDUpdate', {}, {...attrs, idx: 2048}), null);
});

test('stateful operators read old state once and write the required snapshots', () => {
  check(profile('MsCausalConv1d', {}, {seq: 64, hidden: 8192}), 1163264, 1097728);
  check(profile('MsCausalConv1d', {}, {seq: 4, hidden: 128}), 2816, 4096);
  const delta = seq => profile('MsGatedDeltaRule', {}, {seq, key_heads: 16, value_heads: 32, head_dim: 128});
  check(delta(1), 2113792, 2105344);
  check(delta(64), 3154048, 2621440);
  assert.equal(delta(4).writeBytes, 4 * delta(1).writeBytes);
});
