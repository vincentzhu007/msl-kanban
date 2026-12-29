import {bandwidth, bandwidthProfile, cubeUtilization} from './bandwidth.mjs';

export function versionKey(record) {
  return record.commit ?? record.source_sha256;
}

export function versionLabel(record) {
  const prefix = record.commit ? '' : '快照 ';
  return prefix + versionKey(record).slice(0, 7);
}

// Series are ordered by archive date. Use the newest official baseline where one exists.
export function baselineItem(items) {
  return items.findLast(item => item.record.daily) ?? items.at(-1);
}

function median(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

export const isPercentMetric = metric => metric === 'bandwidth' || metric === 'cube';

function metricValue(item, metric, value) {
  if (metric === 'cube') return cubeUtilization(item, value)?.percent ?? null;
  if (metric === 'bandwidth') return bandwidth(bandwidthProfile(item), value)?.percent ?? null;
  return value;
}

export function measurement(item, metric) {
  const column = isPercentMetric(metric) ? 1 : metric;
  const rounds = item.case.runs;
  const samples = rounds.map(run => run.hot.map(sample => sample[column]));
  const value = median(item.record.statistic === 'hot-samples-median' ? samples.flat() : samples.map(median));
  return metricValue(item, metric, value);
}

export function samplePoints(items, axis, metric) {
  if (axis === 'run') {
    const column = isPercentMetric(metric) ? 1 : metric;
    return items.flatMap(item => item.case.runs.flatMap(run => run.hot.map((sample, index) => ({
      value: metricValue(item, metric, sample[column]), item, run, sample, index
    })))).filter(point => Number.isFinite(point.value)).sort((a, b) => (
      a.item.record.date.localeCompare(b.item.record.date) ||
      (a.item.record.measured_date ?? a.item.record.date).localeCompare(b.item.record.measured_date ?? b.item.record.date) ||
      a.sample[0].localeCompare(b.sample[0])
    ));
  }
  const latest = new Map();
  for (const item of items) {
    const value = measurement(item, metric);
    if (value === null) continue;
    const key = axis === 'day' ? item.record.date : versionKey(item.record);
    latest.set(key, {value, item});
  }
  return [...latest.values()].sort((a, b) => (
    a.item.record.date.localeCompare(b.item.record.date) || a.item.order - b.item.order
  ));
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
}

export function seriesKey({record, case: item}) {
  // Connect revisions for the same device and shape, with run settings recorded in the details.
  return JSON.stringify(canonical([record.platform, record.device, item.spec]));
}

export function dimensions(spec) {
  const values = Object.entries(spec.dimensions ?? {}).map(([name, size]) => name + '=' + size);
  for (const item of spec.inputs ?? []) {
    values.push([item.name, Array.isArray(item.shape) ? '[' + item.shape.join(', ') + ']' : '',
      item.dtype, item.layout].filter(Boolean).join(' '));
  }
  for (const [name, value] of Object.entries(spec.attrs ?? {})) {
    values.push(name + '=' + (typeof value === 'object' ? JSON.stringify(value) : value));
  }
  return values.join(' · ');
}

export function measuredDates(items) {
  return [...new Set(items.map(item => item.record.date))].sort().reverse();
}

const recentDays = new Map([['recent-3', 3], ['recent-2', 2]]);

export function dateChoices(dates) {
  const recent = [...recentDays].filter(([, count]) => dates.length > count)
    .map(([id, count]) => [id, `最近 ${count} 个归档日`]);
  return [['', '全部日期'], ...recent, ...dates.map(date => [date, date])];
}

export function itemsByDate(items, choice) {
  if (!choice) return items;
  const count = recentDays.get(choice);
  if (!count) return items.filter(item => item.record.date === choice);
  const dates = new Set(measuredDates(items).slice(0, count));
  return items.filter(item => dates.has(item.record.date));
}

// Observation dates, versions and individual samples are all categorical on the x-axis.
export function pointX(index, count, left, right) {
  return count === 1 ? (left + right) / 2 : left + (right - left) * index / (count - 1);
}

export function horizontalLabels(widths, left, right, chartWidth, gap = 14) {
  if (!widths.length) return new Map();
  const minWidth = widths.reduce((a, b) => Math.min(a, b));
  const capacity = Math.max(1, Math.floor((chartWidth + gap) / (minWidth + gap)));
  // Spread labels evenly while reserving room for the first and most recent observations.
  for (let count = Math.min(capacity, widths.length); count >= 1; count--) {
    const labels = new Map();
    let previousEnd = -Infinity;
    for (let i = 0; i < count; i++) {
      const index = count === 1 ? widths.length - 1 : Math.round(i * (widths.length - 1) / (count - 1));
      const half = widths[index] / 2;
      const x = Math.max(half + 1, Math.min(chartWidth - half - 1, pointX(index, widths.length, left, right)));
      if (x - half < previousEnd + gap) break;
      labels.set(index, x);
      previousEnd = x + half;
    }
    if (labels.size === count) return labels;
  }
  return new Map();
}
