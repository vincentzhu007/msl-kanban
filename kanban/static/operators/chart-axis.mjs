// The latency unit is shown once on the axis. Grid labels reflect the chosen step.
const tickFormat = new Intl.NumberFormat('zh-CN', {maximumSignificantDigits: 12});
function tick(value) {
  const clean = Number(value.toPrecision(12));
  const magnitude = Math.abs(clean);
  const label = magnitude > 0 && (magnitude < 0.0001 || magnitude >= 1e12)
    ? clean.toExponential() : tickFormat.format(clean);
  return {value: clean, label};
}

function linearGrid(low, high) {
  const magnitude = Math.max(Math.abs(low), Math.abs(high));
  // A constant series still needs a visible interval. Avoid ticks several decimals
  // apart for almost identical readings while retaining the full sample precision.
  const minimumSpread = low === high ? magnitude * 0.1 : 0.004 * 10 ** Math.floor(Math.log10(magnitude));
  const spread = Math.max(high - low, minimumSpread) || 1;
  const excess = (spread - (high - low)) / 2;
  const min = low >= 0 ? Math.max(0, low - excess) : low - excess;
  const max = high + excess;
  const exponent = Math.floor(Math.log10((max - min) / 4));
  const order = 10 ** exponent;
  let best;
  for (const multiplier of [1, 2, 2.5, 5, 10]) {
    const step = multiplier * order;
    const first = Math.floor(min / step);
    const last = Math.ceil(max / step);
    const count = last - first + 1;
    // Among grids with 4–6 labels, prefer whole numbers or fewer decimal places.
    const decimals = Math.max(0, -exponent + (multiplier === 2.5 ? 1 : 0) - (multiplier === 10 ? 1 : 0));
    const slack = ((last - first) * step - (max - min)) / (max - min);
    const score = (count < 4 || count > 6 ? 20 : 0) + decimals + Math.abs(count - 5) * 0.2 + slack * 0.1;
    if (!best || score < best.score) best = {first, count, step, score};
  }
  return Array.from({length: best.count}, (_, i) => (best.first + i) * best.step);
}

function logGrid(low, high) {
  // For a manually requested logarithmic axis with close values, keep useful
  // local labels and position them on the same logarithmic scale.
  if (high / low < 2) return linearGrid(low, high);
  const candidates = [];
  for (let exponent = Math.floor(Math.log10(low)) - 1; exponent <= Math.ceil(Math.log10(high)); exponent++) {
    for (const factor of [1, 2, 5]) candidates.push({factor, value: Number(`${factor}e${exponent}`)});
  }
  const start = candidates.findLastIndex(tick => tick.value <= low);
  const end = candidates.findIndex(tick => tick.value >= high);
  const grid = candidates.slice(start, end + 1);
  let values;
  for (const keep of [[1, 2, 5], [1, 5], [1]]) {
    values = grid.filter((entry, i) => i === 0 || i === grid.length - 1 || keep.includes(entry.factor))
      .map(entry => entry.value);
    if (values.length <= 6) return values;
  }
  return Array.from({length: 6}, (_, i) => values[Math.round(i * (values.length - 1) / 5)]);
}

export function scaleTicks(values, mode = 'auto') {
  let low = Infinity, high = -Infinity;
  for (const value of values) {
    if (!Number.isFinite(value)) continue;
    low = Math.min(low, value);
    high = Math.max(high, value);
  }
  if (low === Infinity) [low, high] = [0, 1];
  const log = low > 0 && (mode === 'log' || (mode === 'auto' && high / low >= 10));
  const ticks = (log ? logGrid(low, high) : linearGrid(low, high)).map(tick);
  const transform = log ? Math.log : value => value;
  const min = transform(ticks[0].value), max = transform(ticks.at(-1).value);
  return {
    kind: log ? 'log' : 'linear',
    ticks,
    position: value => (transform(value) - min) / (max - min),
  };
}
