import assert from 'node:assert/strict';
import test from 'node:test';
import {bandwidth, bandwidthBreakdown, bandwidthProfile} from '../kanban/static/operators/bandwidth.mjs';
import {measurement, samplePoints} from '../kanban/static/operators/trends.mjs';

const record = {
  platform: 'kirin9030', operator: 'MsMatmulS8S8', device: 'Mate 80 Pro · SGT-AL00',
  mode: 'EXTREME', statistic: 'hot-samples-median', date: '2026-12-06', commit: 'a'.repeat(40),
};
const item = {
  record,
  case: {
    accuracy: {passed: true}, spec: {dimensions: {M: 1024, K: 768, N: 768}},
    runs: [{hot: [['08:00:00', 300, 480], ['08:00:01', 350, 500]]}],
  },
};

test('bandwidth uses the platform reference and SDK median, with individual run values', () => {
  const profile = bandwidthProfile(item);
  const result = bandwidth(profile, 325);
  assert.equal(result.bytes, 2949120);
  assert.equal(result.effective.toFixed(2), '9.07');
  assert.equal(profile.reference, 68);
  assert.equal(result.percent.toFixed(2), '13.34');
  for (const axis of ['day', 'version']) {
    assert.equal(samplePoints([item], axis, 'bandwidth')[0].value, result.percent);
  }
  assert.deepEqual(samplePoints([item], 'run', 'bandwidth').map(p => p.value),
    [300, 350].map(us => bandwidth(profile, us).percent));
  assert.ok(bandwidth(profile, 40).percent > 100);
  assert.equal(measurement(item, 2), 490);
});

test('the reference is fixed per platform across shapes, devices and read/write mixes', () => {
  for (const [platform, reference] of [['kirin9030', 68], ['kirin9050', 72]]) {
    for (const [M, K, N] of [[1024, 768, 768], [4096, 64, 3360], [1, 768, 768]]) {
      const candidate = {
        record: {...record, platform, device: 'test device'},
        case: {...item.case, spec: {dimensions: {M, K, N}}},
      };
      assert.equal(bandwidthProfile(candidate).reference, reference);
      const bytes = M * K + K * N + 2 * M * N;
      assert.equal(measurement(candidate, 'bandwidth'), 100 * (bytes / 325000) / reference);
      const points = samplePoints([candidate], 'run', 'bandwidth');
      assert.deepEqual(points.map(p => p.value), [300, 350].map(us => 100 * (bytes / (1000 * us)) / reference));
    }
  }
});

test('the read, write and combined volumes choose decimal units independently', () => {
  assert.deepEqual(bandwidthBreakdown(bandwidthProfile(item), 314), {
    read: '1.376 MB', write: '1.573 MB', total: '2.949 MB', time: '0.314 ms',
  });
  const patch = bandwidthProfile({...item, case: {...item.case, spec: {dimensions: {M: 4096, K: 64, N: 3360}}}});
  assert.deepEqual(bandwidthBreakdown(patch, 2205.5), {
    read: '477.184 KB', write: '27.525 MB', total: '28.002 MB', time: '2.2055 ms',
  });
});

test('the divisor uses a matching time unit to give GB/s across unit boundaries', () => {
  for (const [size, total, time] of [
    [999, '999 B', '500 ns'], [1000, '1 KB', '0.5 µs'],
    [1e6, '1 MB', '0.0005 ms'], [1e9, '1 GB', '0.0000005 s'],
  ]) {
    const display = bandwidthBreakdown({readBytes: size - 1, writeBytes: 1}, 0.5);
    assert.equal(display.total, total);
    assert.equal(display.time, time);
  }
});

test('missing SDK time, failed accuracy and invalid or unsupported cases cannot receive a percentage', () => {
  for (const changed of [
    {runs: [{hot: [['08:00:00', null, 250]]}]},
    {accuracy: {passed: false}},
    {spec: {dimensions: {M: 0, K: 768, N: 768}}},
    {spec: {dimensions: {M: 1024, K: 768}}},
    {spec: {dimensions: {M: 1024, K: 768, N: 0.5}}},
  ]) {
    const candidate = {record, case: {...item.case, ...changed}};
    assert.equal(measurement(candidate, 'bandwidth'), null);
    assert.deepEqual(samplePoints([candidate], 'run', 'bandwidth'), []);
  }
  for (const change of [{platform: 'kirin9020'}, {operator: 'UnknownOp'}]) {
    assert.equal(bandwidthProfile({...item, record: {...record, ...change}}), null);
  }
});

test('CUBE uses SDK medians, only for direct projections with measured rates', () => {
  for (const [platform, reference] of [['kirin9030', 9.83], ['kirin9050', 81.92]]) {
    const entry = {...item, record: {...record, platform}};
    const expected = us => 100 * (2 * 1024 * 768 * 768 / (us * 1e6)) / reference;
    assert.equal(measurement(entry, 'cube'), expected(325));
    assert.deepEqual(samplePoints([entry], 'run', 'cube').map(p => p.value), [expected(300), expected(350)]);
    assert.equal(measurement({...entry, record: {...entry.record, operator: 'MsMatmulS16S4'}}, 'cube'), null);
    const packed = {record: {...entry.record, operator: 'MsMatmulS8S4'}, case: {
      ...item.case, ut_params: {record_bytes: 2}, spec: {...item.case.spec, attrs: {group_size: 768}},
    }};
    const peak = platform === 'kirin9030' ? 9.83 : 163.84;
    assert.equal(measurement(packed, 'cube'), 100 * (2 * 1024 * 768 * 768 / (325 * 1e6)) / peak);
  }
});
