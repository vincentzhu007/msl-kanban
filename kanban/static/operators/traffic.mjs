// Logical GM traffic for one call. Count each required value once, without
// storage padding, temporary buffers, tile reloads or unchanged cache entries.
const widths = {INT4: 0.5, INT8: 1, FP16: 2, INT32: 4, UINT32: 4, FP32: 4, '64-bit': 8};
const positive = value => Number.isSafeInteger(value) && value > 0;
const product = shape => shape.reduce((a, b) => a * b, 1);
const validShape = shape => Array.isArray(shape) && shape.length > 0 && shape.every(positive);
const equalShape = (a, b) => a.length === b?.length && a.every((n, i) => n === b[i]);

function tensor(name, type, shape = [1]) {
  return {name, type, shape, bytes: product(shape) * widths[type]};
}

const half = (name, shape) => tensor(name, 'FP16', shape);

function projection(operator, spec, params) {
  const {M, K, N} = spec.dimensions ?? {};
  if (![M, K, N].every(positive)) return null;
  const x = tensor('x', 'INT8', [M, K]);
  const y = half('y', [M, N]);
  if (operator === 'MsMatmulS8S8') {
    // Preserve the original S8S8 matrix-only baseline across all releases.
    return {
      dimensions: {M, K, N},
      accounting: '沿用 S8S8 的矩阵口径。INT8 输入 X 和权重 W 各读一次，FP16 输出 Y 写一次。省略 scale 和 bias。',
      reads: [x, tensor('w', 'INT8', [K, N])],
      writes: [y],
      readFormula: '(M × K + K × N) × 1 B',
      writeFormula: 'M × N × 2 B',
    };
  }
  const R = params.record_bytes;
  if (![2, 8].includes(R) || spec.attrs?.group_size !== K) return null;
  return {
    dimensions: {M, K, N, R},
    accounting: 'W 为压缩 INT4。每个输出通道读一个 INT32 偏置和 R 字节的 scale，另读一个 FP16 激活系数。',
    reads: [x, half('x_scale'), tensor('w', 'INT4', [K, N]), tensor('bias', 'INT32', [N]),
      tensor('w_scale', R === 2 ? 'FP16' : '64-bit', [N])],
    writes: [y],
    readFormula: '(MK + KN/2 + (4 + R)N + 2) B',
    writeFormula: 'M × N × 2 B',
  };
}

function groupedProjection(operator, attrs, {x, w}) {
  const lm = operator === 'MsLMHeadS16S4';
  if (lm && attrs.skip === 1) {
    return {
      dimensions: {skip: 1}, accounting: '跳过投影时只读 skip_flag，不读取权重也不写回 logits。',
      reads: [tensor('skip_flag', 'INT32')], writes: [], readFormula: '1 × 4 B', writeFormula: '0 B',
    };
  }
  if ((lm && attrs.skip !== 0) || !validShape(x) || !validShape(w) || w.length !== 2) return null;
  const [K, N] = w;
  if (x.at(-1) !== K || !positive(attrs.group_size) || K % attrs.group_size) return null;
  const M = product(x.slice(0, -1));
  const G = K / attrs.group_size;
  const reads = [half('x', x), half('x_scale'), tensor('w', 'INT4', w), half('bias', [N]), half('w_scale', [G, N])];
  if (lm) reads.push(tensor('skip_flag', 'INT32'));
  return {
    dimensions: {M, K, N, G},
    accounting: `W 为压缩 INT4，沿 K 每 ${attrs.group_size} 个元素一组，共 G 组。激活系数、偏置和分组 scale 均为 FP16。` +
      (lm ? '另读 4 字节的 skip_flag。' : ''),
    reads, writes: [half('y', [...x.slice(0, -1), N])],
    readFormula: '(2MK + KN/2 + 2N + 2GN + 2' + (lm ? ' + 4' : '') + ') B',
    writeFormula: 'M × N × 2 B',
  };
}

function rows(operator, attrs, inputs) {
  const x = operator === 'MsSwiGlu' ? inputs.gate : inputs.x;
  if (!validShape(x)) return null;
  const M = product(x.slice(0, -1));
  const D = x.at(-1);
  const dimensions = {M, D};
  const writes = [half('y', x)];
  const writeFormula = 'M × D × 2 B';
  switch (operator) {
    case 'MsAddRmsNorm':
      if (!equalShape(x, inputs.y) || !equalShape([D], inputs.gamma)) return null;
      return {
        dimensions, accounting: '前导维合并为 M 行。输入和残差各读一次，所有行共用 gamma。写回归一化结果与残差和。',
        reads: [half('x', x), half('residual', x), half('gamma', [D])],
        writes: [...writes, half('sum', x)],
        readFormula: '(2MD + D) × 2 B', writeFormula: '2 × M × D × 2 B',
      };
    case 'MsRmsNorm':
      if (!equalShape([D], inputs.w)) return null;
      return {
        dimensions, accounting: '前导维合并为 M 行，D 为每行元素数。FP16 权重 w 在所有行间共享，只计一次。',
        reads: [half('x', x), half('w', [D])], writes,
        readFormula: '(MD + D) × 2 B', writeFormula,
      };
    case 'MsSwiGlu':
      return {
        dimensions, accounting: 'gate 和 up 各读一个 M × D 的 FP16 张量，写回一个同形 FP16 结果。',
        reads: [half('gate', x), half('up', x)], writes,
        readFormula: '2 × M × D × 2 B', writeFormula,
      };
    case 'MsStaticQuant': {
      if (!['int8', 'int16'].includes(attrs.quant_type)) return null;
      const split = attrs.quant_type === 'int16';
      return {
        dimensions, accounting: '读取 FP16 输入、一个 scale 和一个 offset。' +
          (split ? 'INT16 结果分高低两个 INT8 平面写回。' : '每个元素写回一个 INT8 量化值。'),
        reads: [half('x', x), half('scale'), half('offset')],
        writes: [tensor('y', 'INT8', split ? [2, ...x] : x)],
        readFormula: '(MD + 2) × 2 B', writeFormula: split ? '2 × M × D × 1 B' : 'M × D × 1 B',
      };
    }
    case 'MsTopK': {
      const K = attrs.k;
      if (!positive(K) || K > D) return null;
      const shape = [...x.slice(0, -1), K];
      return {
        dimensions: {M, D, K}, accounting: '每行读取 D 个 FP16 值，写回 K 个 FP16 分数和 K 个 UINT32 索引。',
        reads: [half('x', x)], writes: [half('scores', shape), tensor('index', 'UINT32', shape)],
        readFormula: 'M × D × 2 B', writeFormula: 'M × K × (2 + 4) B',
      };
    }
    default: return null;
  }
}

function causalConv({seq: S, hidden: H}) {
  if (![S, H].every(positive)) return null;
  // Width 4, three historical rows. Speculative decode returns a state per token.
  const T = S > 1 && S <= 16 ? S : 1;
  return {
    dimensions: {S, H, T},
    accounting: 'S 个位置、H 个通道。读取 3 行历史状态与 4 行卷积权重，写回结果和 T 份新状态。均为 FP16。',
    reads: [half('x', [1, S, H]), half('conv_state', [1, 3, H]), half('weight', [4, H])],
    writes: [half('y', [1, S, H]), half('new_state', [T, 3, H])],
    readFormula: '(S + 3 + 4) × H × 2 B', writeFormula: '(S + 3T) × H × 2 B',
  };
}

function deltaRule({seq: S, key_heads: Hk, value_heads: Hv, head_dim: D}) {
  if (![S, Hk, Hv, D].every(positive)) return null;
  const T = S > 1 && S % 64 !== 0 ? S : 1;
  const qk = [1, S, Hk, D], v = [1, S, Hv, D], gates = [1, S, Hv];
  const state = [1, Hv, D, D];
  return {
    dimensions: {S, Hk, Hv, D, T},
    accounting: 'Q/K 共用 Hk 个头，V 和门控使用 Hv 个头。每头系数与状态按 FP32 计，其余为 FP16。写回 core 和 T 份状态。',
    reads: [half('q', qk), half('k', qk), half('v', v), half('a', gates), half('b', gates),
      tensor('neg_exp_a_log', 'FP32', [Hv]), tensor('state', 'FP32', state)],
    writes: [half('core', v), tensor('new_state', 'FP32', T === 1 ? state : [1, T, Hv, D, D])],
    readFormula: '(2S(2Hk·D + Hv·D + 2Hv) + 4Hv(1 + D²)) B',
    writeFormula: '(2S·Hv·D + 4T·Hv·D²) B',
  };
}

function attention({heads: Hq, kv_heads: Hk, chunk: S, head_dim: D, kv_len, skip, use_mask}, platform) {
  if (![Hq, Hk, S, D, kv_len].every(positive) || !Number.isSafeInteger(skip) || skip < 0 ||
      skip + S > kv_len || typeof use_mask !== 'boolean') return null;
  const cached = kv_len - skip - S;
  // Count the semantic prefix, not masked padding introduced by DMA alignment.
  const L = platform === 'kirin9050' && cached === 0 ? kv_len : cached + S;
  const q = [1, Hq, S, D], kv = [1, Hk, L, D];
  const reads = [half('q', q), half('k', kv), half('v', kv)];
  if (use_mask) reads.push(half('mask', [S, L]));
  reads.push(half('mul_weight'), tensor('config', 'INT32'));
  return {
    dimensions: {S, L, Hq, Hk, D},
    accounting: `S 为查询长度，L 为有效 KV 长度（容量 ${kv_len}）。每个 KV 头只读一次。` +
      (use_mask ? '各头共享一份有效 mask。' : '未启用 mask，忽略占位输入。') + '另读缩放系数和配置。',
    reads, writes: [half('attn_out', q)],
    readFormula: '(2(S·Hq·D + 2L·Hk·D' + (use_mask ? ' + SL' : '') + ') + 6) B',
    writeFormula: 'S × Hq × D × 2 B',
  };
}

function transRope({batch: B, seq_len: S, query_heads: Hq, kv_heads: Hk, head_dim: D, rd: R, idx, kv_len}) {
  if (![B, S, Hq, Hk, D, R, kv_len].every(positive) || R > D || !Number.isSafeInteger(idx) ||
      idx < 0 || idx + S > kv_len) return null;
  const kv = [B, S, Hk, D], table = [1, S, R], updated = [B, Hk, S, D];
  return {
    dimensions: {B, S, Hq, Hk, D, R},
    accounting: `R 为旋转维度。读取 Q/K/V、共享的 cos、sin 和起始索引。写回 rope_q，原地更新 K/V 的 [${idx}, ${idx + S})，不计其余缓存。`,
    reads: [half('q', [B, S, Hq, D]), half('k', kv), half('v', kv), half('cos', table), half('sin', table),
      tensor('indices', 'INT32')],
    writes: [half('rope_q', [B, Hq, S, D]), half('kcache 更新区', updated), half('vcache 更新区', updated)],
    readFormula: '(2B·S·D(Hq + 2Hk) + 4SR + 4) B', writeFormula: '2B·S·D(Hq + 2Hk) B',
  };
}

export function logicalTraffic(operator, item, platform) {
  const {spec, ut_params: params = {}} = item;
  if (!spec) return null;
  const attrs = spec.attrs ?? {};
  const inputs = Object.fromEntries((spec.inputs ?? []).map(t => [t.name, t.shape]));
  switch (operator) {
    case 'MsMatmulS8S8':
    case 'MsMatmulS8S4': return projection(operator, spec, params);
    case 'MsMatmulS16S4':
    case 'MsLMHeadS16S4': return groupedProjection(operator, attrs, inputs);
    case 'MsCausalConv1d': return causalConv(attrs);
    case 'MsGatedDeltaRule': return deltaRule(attrs);
    case 'MsAttention': return attention(attrs, platform);
    case 'MsTransRopeScatterNDUpdate': return transRope(attrs);
    default: return rows(operator, attrs, inputs);
  }
}
