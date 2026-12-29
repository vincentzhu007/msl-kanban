import {bindAutoRefresh} from '../visible-refresh.mjs';
import {baselineItem, dimensions, seriesKey, isPercentMetric, measurement, samplePoints, versionKey, versionLabel,
  measuredDates, dateChoices, itemsByDate, pointX, horizontalLabels} from './trends.mjs';
import {scaleTicks} from './chart-axis.mjs';
import {renderModelView, selectModelStep} from './model-view.mjs';
import {createTraceViewer} from './perfetto.mjs';
import {createOperatorPicker} from './operator-picker.mjs';
import {bandwidth, bandwidthBreakdown, bandwidthProfile, cubeUtilization, sizeLabel} from './bandwidth.mjs';
import {countLabel, filterOperators, platformCounts} from './directory.mjs';

const $ = id => document.getElementById(id);
const escape = value => String(value ?? '—').replace(/[&<>"']/g,
  character => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[character]);
const number = value => Number.isFinite(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: 3}) : '—';
const latency = value => Number.isFinite(value) ? number(value) + ' µs' : '—';
const rate = value => value.toFixed(2) + ' GB/s';
const percent = value => Number.isFinite(value) ? value.toFixed(2) + '%' : '—';
const pointLabel = value => isPercentMetric($('metric').value) ? percent(value) : latency(value);
const source = '/operator-data/';
const query = new URLSearchParams(location.search);
const initial = Object.fromEntries(query);
initial.record = query.get('run');
const viewSelections = {};
const jsonCache = new Map();
let view = initial.view === 'model' ? 'model' : 'operator';
let activeModel;
let modelStep;
let modelCase;
let modelSeries = new Map();
let summaries = new Map();
const viewer = createTraceViewer($, source, escape);
const picker = createOperatorPicker($);
const chart = $('operator-chart');
const tooltip = $('operator-point-tooltip');
const chartText = document.createElement('canvas').getContext('2d');
let drawnWidth = 0;
let catalog;
let operatorItems = [];
let request = 0;
let axis = ['version', 'run'].includes(initial.axis) ? initial.axis : 'day';
let preferredMetric = initial.metric || $('metric').value;
for (const button of $('axes').children) button.setAttribute('aria-pressed', button.dataset.axis === axis);
let selectedItem;
let selectedPoint;
let points = [];
let stateItems = [];
let caseItems = [];

function json(path) {
  if (!jsonCache.has(path)) {
    const pending = fetch(source + path, {cache: 'no-cache'}).then(response => {
      if (!response.ok) throw new Error('HTTP ' + response.status + ' · ' + path);
      return response.json();
    }).catch(error => {
      if (jsonCache.get(path) === pending) jsonCache.delete(path);
      throw error;
    });
    jsonCache.set(path, pending);
  }
  return jsonCache.get(path);
}

async function loadSeries(files = []) {
  const runs = await Promise.all(files.map(json));
  return runs.flatMap((record, order) => record.cases.map(item => ({record, case: item, order})))
    .sort((a, b) => a.record.date.localeCompare(b.record.date) || a.order - b.order);
}

function options(select, entries, wanted) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
  if (entries.some(([value]) => value === wanted)) select.value = wanted;
  select.disabled = !entries.length;
}

function selection() {
  const shared = {platform: $('platform').value, date: $('date').value, record: $('record').value};
  if (view === 'model') return {...shared, view, model: $('model').value, step: modelStep,
    operator: modelCase?.operator, case: modelCase?.caseId};
  return {...shared, operator: $('operator').value, group: $('group').value, case: $('case').value};
}

function updateQuery() {
  const current = new URL(location.href);
  const wanted = selection();
  if (axis === 'day') current.searchParams.delete('axis');
  else current.searchParams.set('axis', axis);
  if ($('metric').value && $('metric').value !== '1') current.searchParams.set('metric', $('metric').value);
  else current.searchParams.delete('metric');
  for (const key of ['view', 'model', 'step', 'operator', 'platform', 'group', 'case', 'date', 'run']) {
    const value = wanted[key === 'run' ? 'record' : key];
    if (value) current.searchParams.set(key, value);
    else current.searchParams.delete(key);
  }
  history.replaceState(null, '', current);
}

function clearDetails() {
  for (const id of ['trend', 'detail', 'trace']) $(id).hidden = true;
  stateItems = [];
  caseItems = [];
  selectedItem = selectedPoint = undefined;
  options($('date'), []);
  options($('record'), []);
  viewer.show(null);
}

async function loadView(wanted, refreshing = false) {
  const token = ++request;
  const byModel = view === 'model';
  for (const button of $('browse-modes').children) button.setAttribute('aria-pressed', String(button.dataset.view === view));
  $('operator-filters').hidden = byModel;
  $('model-filters').hidden = !byModel;
  if (!refreshing) {
    $('model-view').hidden = true;
    clearDetails();
  }
  $('refresh').disabled = true;
  $('error').textContent = '';
  $('status').textContent = '正在加载…';
  try {
    const [next, index] = await Promise.all([json('catalog.json'), byModel ? json('models.json') : null]);
    if (token !== request) return;
    catalog = next;
    const names = Object.keys(next.operators);
    const operator = names.includes(wanted.operator) ? wanted.operator : names[0];
    const available = next.operators[operator] ?? {};
    const platforms = Object.keys(next.platforms);
    const platform = platforms.includes(wanted.platform) ? wanted.platform :
      (byModel ? platforms[0] : Object.keys(available)[0] ?? platforms[0]);
    options($('platform'), Object.entries(next.platforms), platform);
    const daily = next.latest_daily;
    const banner = $('daily-source');
    banner.hidden = !daily;
    let unavailable;
    if (daily) {
      const link = document.createElement('a');
      link.href = daily.archive_url;
      link.textContent = daily.commit.slice(0, 12);
      link.target = '_blank';
      link.rel = 'noopener';
      unavailable = daily.platform_status?.[platform];
      banner.replaceChildren('基准 Daily · ' + daily.release_date + ' · ', link);
      if (unavailable) {
        banner.append(' · ' + unavailable);
        if (Object.values(next.operators).some(platforms => platforms[platform]?.length)) banner.append(' · 可查看历史实测');
      }
    }
    if (!byModel) {
      const counts = await platformCounts(next, platform, json);
      if (token !== request) return;
      options($('operator'), filterOperators(next.operators).map(name => [name, name]), operator);
      picker.update(next.operators, counts, next.platforms[platform]);
      const files = available[platform] ?? [];
      const data = await loadSeries(files);
      if (token !== request) return;
      operatorItems = data;
      renderFilters(refreshing ? selection() : wanted);
      $('status').textContent = counts[operator]?.specs
        ? next.platforms[platform] + ' · ' + countLabel(counts[operator]) : (unavailable ?? '当前平台暂无该算子的实测');
      return;
    }
    options($('model'), index.models.map(model => [model.id, model.name]), wanted.model);
    const model = index.models.find(item => item.id === $('model').value);
    if (!model) {
      modelStep = modelCase = undefined;
      $('model-view').hidden = true;
      clearDetails();
      $('status').textContent = '暂无模型结构';
      updateQuery();
      return;
    }
    const bindings = model.stages.flatMap(stage => stage.steps.flatMap(step => step.operators));
    const operators = [...new Set(bindings.filter(op => op.cases?.[platform]?.length).map(op => op.operator))];
    const series = await Promise.all(operators.map(async op =>
      [op, await loadSeries(next.operators[op]?.[platform])]));
    if (token !== request) return;
    activeModel = model;
    modelSeries = new Map(series);
    summaries = new Map(series.map(([op, items]) => {
      const byCase = new Map();
      for (const item of items) {
        if (!byCase.has(item.case.id)) byCase.set(item.case.id, []);
        byCase.get(item.case.id).push(item);
      }
      return [op, new Map([...byCase].map(([id, series]) => {
        const item = baselineItem(series);
        return [id, {label: item.case.label, us: measurement(item, 1), dimensions: dimensions(item.case.spec)}];
      }))];
    }));
    $('model-view').hidden = false;
    const focus = refreshing ? selection() : wanted;
    chooseStep(focus.step, {operator: focus.operator, caseId: focus.case}, focus);
    const measured = new Set();
    const comparisons = new Set();
    const measuredOperators = new Set();
    for (const op of bindings) {
      for (const id of op.cases?.[platform] ?? []) {
        if (!lookup(op.operator, id)) continue;
        const key = op.operator + '/' + id;
        if (op.kind === 'benchmark') {
          comparisons.add(key);
        } else {
          measured.add(key);
          measuredOperators.add(op.operator);
        }
      }
    }
    const comparisonCount = [...comparisons].filter(key => !measured.has(key)).length;
    const totals = [next.platforms[platform], measuredOperators.size + ' 个有实测的算子', measured.size + ' 个实测规格'];
    if (comparisonCount) totals.push('另有 ' + comparisonCount + ' 项同形对照');
    $('status').textContent = totals.join(' · ');
  } catch (error) {
    if (token === request) {
      $('status').textContent = '';
      $('error').textContent = '加载失败。' + error.message;
    }
  } finally {
    if (token === request) $('refresh').disabled = false;
  }
}

function refresh() {
  jsonCache.clear();
  return loadView(selection(), true);
}

function lookup(operator, caseId) {
  return summaries.get(operator)?.get(caseId);
}

function chooseStep(stepId, requested, wanted = {}) {
  const platform = $('platform').value;
  const next = selectModelStep(activeModel, platform, lookup, stepId, requested);
  modelStep = next.stepId;
  modelCase = next.selection;
  renderModelView($('model-view'), {
    missingPackage: catalog.latest_daily?.platform_status?.[platform],
    model: activeModel, platform, stepId: modelStep, selection: modelCase, lookup,
    onStep: id => chooseStep(id),
    onCase: item => {
      chooseStep(modelStep, item);
      if (!$('trend').hidden) {
        $('trend-heading').focus({preventScroll: true});
        $('trend').scrollIntoView({block: 'start'});
      }
    }
  });
  const items = modelCase ? modelSeries.get(modelCase.operator) ?? [] : [];
  setCase(items.filter(item => item.case.id === modelCase?.caseId), wanted);
}

function renderFilters(wanted = {}) {
  const groups = [...new Set(operatorItems.map(item => item.case.group))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
  const linked = operatorItems.find(item => item.case.id === wanted.case);
  options($('group'), groups.map(group => [group, group]), wanted.group || linked?.case.group);
  const cases = operatorItems.filter(item => item.case.group === $('group').value);
  options($('case'), [...new Map(cases.map(({case: item}) => [item.id, item.label])).entries()], wanted.case);
  setCase(cases.filter(item => item.case.id === $('case').value), wanted);
}

function setCase(items, wanted) {
  caseItems = items;
  options($('date'), dateChoices(measuredDates(items)), wanted.date);
  selectDate(wanted.record);
}

function selectDate(recordId) {
  stateItems = itemsByDate(caseItems, $('date').value);
  const metric = $('metric');
  const choices = [...metric.options];
  for (const option of choices) {
    option.disabled = !stateItems.some(item => Number.isFinite(measurement(item, option.value)));
    if (isPercentMetric(option.value)) option.hidden = option.disabled;
  }
  const available = choices.filter(option => !option.disabled);
  metric.disabled = !available.length;
  metric.value = available.find(option => option.value === preferredMetric)?.value ?? available[0]?.value ?? '';
  for (const id of ['trend', 'detail', 'trace']) $(id).hidden = !stateItems.length;
  selectedItem = stateItems.find(item => item.record.id === recordId) ?? baselineItem(stateItems);
  selectedPoint = undefined;
  if (selectedItem) render();
  else {
    options($('record'), []);
    viewer.show(null);
    updateQuery();
  }
}

function render() {
  const operatorName = view === 'model' ? modelCase.operator : $('operator').value;
  $('trend-context').textContent = operatorName + ' · ' + selectedItem.case.label + ' · ' + catalog.platforms[$('platform').value];
  const metric = $('metric').value;
  points = metric ? samplePoints(stateItems, axis, metric) : [];
  $('trend-heading').textContent = isPercentMetric(metric) ? $('metric').selectedOptions[0].textContent + '趋势' : '耗时趋势';
  chart.setAttribute('aria-label', ($('metric').selectedOptions[0]?.textContent ?? '性能') + '折线图');
  $('trend-note').textContent = {
    day: catalog.scope === 'model-daily' ? '按 Daily 发布日排列。同一天显示最后导入的有效实测。' :
      'Daily 按发布日、源码实测按归档日排列。同一天显示最后导入的有效实测。',
    version: '每个版本显示最近一次归档的实测。',
    run: '按采样时间显示每次热运行。'
  }[axis];
  options($('record'), [...stateItems].reverse().map(({record}) => [
    record.id, record.daily && record.measured_date
      ? `${record.measured_date} 实测 · Daily ${versionLabel(record)}`
      : record.date + ' · ' + (record.daily ? 'Daily' : '源码实测') + ' · ' + versionLabel(record) + ' · ' + record.id
  ]), selectedItem.record.id);
  drawChart();
  renderDetail();
  updateQuery();
}

function drawChart() {
  tooltip.hidden = true;
  if (!points.length) {
    chart.textContent = '当前规格未采集该指标。';
    return;
  }
  const width = chart.clientWidth;
  if (!width) return;
  drawnWidth = width;
  const height = width < 550 ? 255 : 290;
  chartText.font = '12px ' + getComputedStyle(chart).fontFamily;
  const textWidth = text => chartText.measureText(text).width;
  const scale = scaleTicks(points.map(point => point.value), $('y-scale').value);
  const unit = isPercentMetric($('metric').value) ? '%' : 'µs';
  const scaleLabel = scale.kind === 'log' ? '对数刻度' : '线性刻度';
  const tickLabel = label => unit === '%' ? label + '%' : label;
  const left = Math.max(32, ...scale.ticks.map(tick => Math.ceil(textWidth(tickLabel(tick.label))) + 12));
  const right = width - 12, top = 27, bottom = height - (axis === 'day' ? 32 : 49);
  const y = value => bottom - (bottom - top) * scale.position(value);
  const grid = scale.ticks.map(({value, label}) => {
    const row = y(value);
    return `<line x1="${left}" x2="${right}" y1="${row}" y2="${row}" stroke="#e1eaee"/>
      <text class="y-tick" x="${left - 8}" y="${row + 4}" text-anchor="end">${escape(tickLabel(label))}</text>`;
  }).join('');
  const labels = points.map((point, index) => {
    const record = point.item.record;
    if (axis === 'day') return [record.date];
    const version = versionLabel(record);
    if (axis === 'run') return ['#' + (index + 1) + ' · ' + version, record.measured_date ?? record.date];
    return [version, record.date];
  });
  const labelWidths = labels.map(lines => Math.ceil(Math.max(...lines.map(textWidth))));
  const visible = horizontalLabels(labelWidths, left, right, width);
  const axisLabels = Array.from(visible, ([index, x]) => labels[index].map((line, row) =>
    `<text class="x-tick" x="${x}" y="${bottom + 20 + row * 16}" text-anchor="middle">${escape(line)}</text>`
  ).join('')).join('');
  const marks = points.map((point, index) => {
    const record = point.item.record;
    const active = selectedPoint ? selectedPoint === point : point.item === selectedItem;
    const cx = pointX(index, points.length, left, right), cy = y(point.value);
    const title = [record.date, versionLabel(record), point.run && ('第 ' + point.run.round + ' 轮 · 热样本 ' + (point.index + 1)),
      pointLabel(point.value), record.device].filter(Boolean).join(' · ');
    return `<g role="button" tabindex="0" class="operator-point" data-index="${index}" aria-label="${escape(title)}">
      <circle cx="${cx}" cy="${cy}" r="13" fill="transparent"/>
      <circle cx="${cx}" cy="${cy}" r="${active ? 6 : 3.5}" fill="${active ? '#168b80' : 'currentColor'}"/>
      ${points.length === 1 ? `<text x="${cx}" y="${cy - 12}" text-anchor="middle" font-weight="600">${pointLabel(point.value)}</text>` : ''}
      </g>`;
  }).join('');
  const segments = [];
  let previousSeries;
  points.forEach((point, index) => {
    const series = seriesKey(point.item);
    if (series !== previousSeries) segments.push([]);
    segments.at(-1).push(pointX(index, points.length, left, right) + ',' + y(point.value));
    previousSeries = series;
  });
  const paths = segments.filter(segment => segment.length > 1).map(segment =>
    `<polyline fill="none" stroke="currentColor" stroke-width="2.5" points="${segment.join(' ')}"/>`
  ).join('');
  chart.innerHTML = `<svg viewBox="0 0 ${width} ${height}" data-scale="${scale.kind}" aria-label="${unit}，${scaleLabel}">
    ${grid}<text x="${left}" y="14">${unit === '%' ? '利用率' : unit} · ${scaleLabel}</text>${paths}${marks}${axisLabels}</svg>`;
}

function renderTraffic(profile) {
  $('bw-tensors').open = false;
  const rows = $('bw-tensor-rows');
  rows.replaceChildren();
  for (const [label, tensors, color] of [['读', profile.reads, 'bw-in'], ['写', profile.writes, 'bw-out']]) {
    for (const tensor of tensors) {
      const row = rows.insertRow();
      const name = row.insertCell();
      name.className = color;
      name.textContent = label + ' · ' + tensor.name;
      row.insertCell().textContent = tensor.type;
      row.insertCell().textContent = tensor.shape.join(' × ');
      row.insertCell().textContent = sizeLabel(tensor.bytes);
    }
  }
}

function showBandwidth(profile, stats, sdkUs, sample) {
  const {record, case: item} = selectedItem;
  $('bw-case').textContent = [record.operator, item.label].join(' · ');
  $('bw-effective').textContent = rate(stats.effective);
  $('bw-reference').textContent = profile.reference + ' GB/s';
  $('bw-percent').textContent = percent(stats.percent);
  const max = Math.max(stats.effective, profile.reference);
  $('bw-fill').style.width = 100 * stats.effective / max + '%';
  $('bw-full').style.width = 100 * profile.reference / max + '%';
  $('bw-dimensions').replaceChildren(...Object.entries(profile.dimensions).map(([name, value]) => {
    const label = document.createElement('span');
    label.textContent = name + ' = ' + value;
    return label;
  }));
  const amounts = bandwidthBreakdown(profile, sdkUs);
  $('bw-accounting').textContent = profile.accounting;
  $('bw-read-formula').textContent = profile.readFormula;
  $('bw-write-formula').textContent = profile.writeFormula;
  $('bw-read').textContent = amounts.read;
  $('bw-write').textContent = amounts.write;
  renderTraffic(profile);
  $('bw-timing-label').textContent = sample ? '所选样本 NPU 耗时' : 'NPU 耗时中位数';
  $('bw-timing').textContent = latency(sdkUs);
  $('bw-time-converted').textContent = amounts.time;
  $('bw-division').textContent = amounts.total + ' ÷ ' + amounts.time;
  $('bw-rate').textContent = '≈ ' + rate(stats.effective);
  const l311 = record.platform === 'kirin9030';
  const calibration = l311 ? '单核连续读 68.04 GB/s，连续写 62.12 GB/s。' : '连续读约 72 GB/s。';
  $('bw-calibration').href = 'https://gitcode.com/mindspore/mslite_internal/issues/62' + (l311 ? '#note_215222004' : '');
  $('bw-source').textContent = calibration + `${catalog.platforms[record.platform]} 各规格统一以 ${profile.reference} GB/s 为 100%，不随读写比例变化。利用率按必要读写量估算，无法直接反映总线忙碌时间。`;
  $('bandwidth-dialog').showModal();
  $('bandwidth-dialog').scrollTop = 0;
}

function renderDetail() {
  const {record, case: item} = selectedItem;
  const sample = selectedPoint?.sample;
  const summary = sample ? '选中热样本' : '本次中位数';
  const sdkUs = sample ? sample[1] : measurement(selectedItem, 1);
  const profile = bandwidthProfile(selectedItem);
  const stats = bandwidth(profile, sdkUs);
  const cube = cubeUtilization(selectedItem, sdkUs);
  $('detail-heading').textContent = record.date + ' · ' + versionLabel(record) + ' · ' + item.label;
  const tiles = [
    ['NPU 算子耗时', latency(sdkUs), summary],
    ['RunSync 墙钟耗时', latency(sample ? sample[2] : measurement(selectedItem, 2)), summary],
    [item.trace?.engine === 'pipesim' ? 'PipeSim 预测' : item.trace ? 'CAModel' : '流水', item.trace ? number(item.trace.cycles) : '—',
      item.trace ? (item.trace.scope === 'full' ? '完整仿真 · cycles' : '起始窗口 · cycles') : '暂无同规格流水']
  ];
  $('timing').innerHTML = tiles.map(([name, value, sub]) => (
    `<div class="card"><div class="label">${escape(name)}</div><div class="value">${escape(value)}</div>
    <div class="sub">${escape(sub)}</div></div>`
  )).join('');
  $('timing').classList.toggle('has-bandwidth', !!stats);
  if (stats) {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'card bw-card';
    card.setAttribute('aria-haspopup', 'dialog');
    card.setAttribute('aria-controls', 'bandwidth-dialog');
    card.innerHTML = `<span class="label">有效带宽利用率
      <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="M10 9v5m0-8v.5"/></svg></span>
      <span class="value">${percent(stats.percent)}</span>
      <span class="sub">有效 ${stats.effective.toFixed(2)} / 参考 ${profile.reference} GB/s</span>`;
    card.onclick = () => showBandwidth(profile, stats, sdkUs, sample);
    $('timing').firstElementChild.after(card);
  }
  const accuracy = item.accuracy;
  let check = '暂无校验摘要';
  if (accuracy) {
    check = accuracy.summary ?? [
      Number.isFinite(accuracy.max_ulp) && '最大 ' + number(accuracy.max_ulp) + ' ULP',
      Number.isFinite(accuracy.over) && '严格阈值超差 ' + number(accuracy.over) + ' / ' + number(accuracy.elements)
    ].filter(Boolean).join(' · ');
  } else if (item.golden) {
    check = '归档参考 SHA-256 · ' + item.golden;
  }
  const fields = [
    ['规格', dimensions(item.spec) || item.label],
    ['有效算力利用率 · 2MNK', cube && percent(cube.percent) + ' · ' + cube.effective.toFixed(2) +
      ' / ' + cube.reference + ' TOPS'],
    ['仿真版本', item.trace?.engine === 'pipesim' && 'PipeSim · ' + item.trace.model_sha256.slice(0, 12)],
    ['设备 / 系统', record.device + ' · ' + record.system],
    ['运行模式 / 协议', record.mode + ' · ' + record.protocol], [record.daily ? 'Daily 版本' : '算子源码版本', versionKey(record)],
    ['实测日期', record.measured_date],
    ['统计口径', record.statistic === 'hot-samples-median' ? '全部热样本取中位数' : '各轮中位数再取中位数'],
    ['输出校验', check], ['DDK / 运行库', [record.environment?.ddk, record.environment?.runtime].filter(Boolean).join(' · ')]
  ];
  $('metadata').innerHTML = fields.filter(([, value]) => value).map(([label, value]) =>
    `<div>${escape(label)}<b>${escape(value)}</b></div>`).join('');
  $('run-note').textContent = item.note ?? record.note ?? '';
  const count = item.runs.reduce((sum, run) => sum + run.hot.length, 0);
  $('sample-count').textContent = '（' + count + ' 个热样本）';
  $('sample-bandwidth').hidden = !profile;
  $('samples').innerHTML = item.runs.flatMap(run => run.hot.map(row =>
    `<tr${row === sample ? ' aria-current="true"' : ''}>
      <td>第 ${escape(run.round)} 轮 · ${escape(run.warmup)} 次预热</td>
      <td>${escape(row[0])}</td><td>${number(row[1])}</td><td>${number(row[2])}</td>
      ${profile ? '<td>' + percent(bandwidth(profile, row[1])?.percent) + '</td>' : ''}
    </tr>`)).join('');
  viewer.show(item.trace, catalog.platforms, item.label);
}

function pointMarker(target) {
  return target instanceof Element ? target.closest('.operator-point') : null;
}

function showPoint(marker) {
  if (!marker && selectedPoint) {
    marker = chart.querySelector(`[data-index="${points.indexOf(selectedPoint)}"]`);
  }
  if (!marker) {
    tooltip.hidden = true;
    return;
  }
  const point = points[Number(marker.dataset.index)];
  const {record} = point.item;
  const markerRect = marker.getBoundingClientRect();
  const area = chart.getBoundingClientRect();
  const x = (markerRect.left + markerRect.right) / 2 - area.left;
  if (x < 0 || x > area.width) {
    tooltip.hidden = true;
    return;
  }
  const run = point.run;
  const lines = [record.date + ' · ' + versionLabel(record), pointLabel(point.value)];
  if (record.measured_date && record.measured_date !== record.date) lines.push('实测于 ' + record.measured_date);
  if ($('metric').value === 'bandwidth') {
    const sdk = point.sample ? point.sample[1] : measurement(point.item, 1);
    const profile = bandwidthProfile(point.item);
    lines.push(rate(bandwidth(profile, sdk).effective) + ' / 参考 ' + profile.reference + ' GB/s', 'NPU ' + latency(sdk));
  }
  if ($('metric').value === 'cube') {
    const sdk = point.sample ? point.sample[1] : measurement(point.item, 1);
    const cube = cubeUtilization(point.item, sdk);
    lines.push('2MNK ÷ NPU 耗时', cube.effective.toFixed(2) + ' / ' + cube.reference + ' TOPS', latency(sdk));
  }
  if (run) lines.push(`第 ${run.round} 轮 · 第 ${point.index + 1} 个热样本 · ${point.sample[0]}`);
  tooltip.textContent = lines.join('\n');
  tooltip.hidden = false;
  const gap = 12;
  const left = x + tooltip.offsetWidth + gap <= area.width ? x + gap : x - tooltip.offsetWidth - gap;
  const above = markerRect.top - area.top - tooltip.offsetHeight - gap;
  tooltip.style.left = Math.max(0, left) + 'px';
  tooltip.style.top = (above >= 0 ? above : markerRect.bottom - area.top + gap) + 'px';
}

function selectPoint(event) {
  const marker = pointMarker(event.target);
  if (!marker) return;
  selectedPoint = points[Number(marker.dataset.index)];
  selectedItem = selectedPoint.item;
  $('record').value = selectedItem.record.id;
  drawChart();
  const updatedMarker = chart.querySelector(`[data-index="${marker.dataset.index}"]`);
  updatedMarker.focus({preventScroll: true});
  showPoint(updatedMarker);
  renderDetail();
  updateQuery();
}

$('browse-modes').onclick = event => {
  const mode = event.target.closest('button')?.dataset.view;
  if (!mode || mode === view) return;
  viewSelections[view] = selection();
  view = mode;
  loadView({...viewSelections[view], platform: $('platform').value});
};
$('platform').onchange = () => loadView({...selection(), date: '', record: ''});
$('operator').onchange = () => loadView({operator: $('operator').value, platform: $('platform').value});
$('model').onchange = () => loadView({model: $('model').value, platform: $('platform').value});
$('group').onchange = () => renderFilters({group: $('group').value});
$('case').onchange = () => renderFilters({group: $('group').value, case: $('case').value});
$('date').onchange = () => selectDate($('record').value);
$('metric').onchange = () => {
  preferredMetric = $('metric').value;
  selectedPoint = undefined;
  render();
};
$('y-scale').onchange = drawChart;
$('axes').onclick = event => {
  if (!event.target.dataset.axis) return;
  axis = event.target.dataset.axis;
  for (const button of $('axes').children) button.setAttribute('aria-pressed', button.dataset.axis === axis);
  selectedPoint = undefined;
  render();
};
$('record').onchange = () => {
  selectedItem = stateItems.find(item => item.record.id === $('record').value);
  selectedPoint = undefined;
  drawChart();
  renderDetail();
  updateQuery();
};
chart.onpointerover = event => {
  const marker = pointMarker(event.target);
  if (marker) showPoint(marker);
};
chart.onpointerout = event => {
  if (pointMarker(event.target) && !pointMarker(event.relatedTarget)) showPoint();
};
chart.addEventListener('focusin', event => showPoint(pointMarker(event.target)));
chart.addEventListener('focusout', event => showPoint(pointMarker(event.relatedTarget)));
chart.onscroll = () => showPoint();
new ResizeObserver(() => {
  if (!$('trend').hidden && chart.clientWidth && chart.clientWidth !== drawnWidth) {
    const focusedIndex = pointMarker(document.activeElement)?.dataset.index;
    drawChart();
    if (focusedIndex !== undefined) chart.querySelector(`[data-index="${focusedIndex}"]`)?.focus({preventScroll: true});
    showPoint();
  }
}).observe(chart);
chart.onclick = selectPoint;
chart.onkeydown = event => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    selectPoint(event);
  }
};
$('refresh').onclick = () => refresh();
$('bandwidth-close').onclick = () => $('bandwidth-dialog').close();
$('bandwidth-dialog').onclick = event => {
  if (event.target === event.currentTarget) event.currentTarget.close();
};
loadView(initial).then(() => {
  if (location.hash === '#trend' || location.hash === '#detail') {
    $(location.hash.slice(1)).scrollIntoView({block: 'start'});
  }
});
bindAutoRefresh(refresh);
