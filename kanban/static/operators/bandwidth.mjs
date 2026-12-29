import {logicalTraffic} from './traffic.mjs';

// Large continuous GM transfers, decimal GB/s. Keep the same numerator and
// reference across historical and new runs. See mslite_internal issue 62.
const platformBandwidth = new Map([
  ['kirin9030', 68],
  ['kirin9050', 72],
]);

// Only direct dense projections match the measured integer CUBE instructions.
// In particular S16S4 decomposes its input and cannot use the S8S4 denominator.
const cubeRates = new Map([
  ['kirin9030', {MsMatmulS8S8: 9.83, MsMatmulS8S4: 9.83}],
  ['kirin9050', {MsMatmulS8S8: 81.92, MsMatmulS8S4: 163.84}],
]);

export function cubeUtilization(item, sdkUs) {
  const reference = cubeRates.get(item.record.platform)?.[item.record.operator];
  if (!Number.isFinite(reference) || !Number.isFinite(sdkUs) || sdkUs <= 0) return null;
  const profile = bandwidthProfile(item);
  if (!profile) return null;
  const {M, K, N} = profile.dimensions;
  const operations = 2 * M * K * N;
  if (!Number.isSafeInteger(operations) || operations <= 0) return null;
  const effective = operations / (sdkUs * 1e6);
  return {effective, reference, percent: 100 * effective / reference};
}

// Legacy Daily records stored the UT verdict only in the summary.
const legacyPass = new Set([
  '该 UT 的设备输出通过仓库中的参考值校验。',
  'rope_q 与更新后的 K/V 缓存通过设备 UT 校验。',
]);

const totalBytes = tensors => tensors.reduce((total, tensor) => total + tensor.bytes, 0);

export function bandwidthProfile({record, case: item}) {
  const passed = item.accuracy?.passed ?? legacyPass.has(item.accuracy?.summary);
  const reference = platformBandwidth.get(record.platform);
  if (passed !== true || !reference) return null;
  const traffic = logicalTraffic(record.operator, item, record.platform);
  if (!traffic) return null;
  const readBytes = totalBytes(traffic.reads);
  const writeBytes = totalBytes(traffic.writes);
  if (!Number.isSafeInteger(readBytes + writeBytes) || readBytes <= 0 || writeBytes < 0) return null;
  return {...traffic, readBytes, writeBytes, reference};
}

export function bandwidth(profile, sdkUs) {
  if (!profile || !Number.isFinite(sdkUs) || sdkUs <= 0) return null;
  const bytes = profile.readBytes + profile.writeBytes;
  const effective = bytes / (1000 * sdkUs);
  return {bytes, effective, percent: 100 * effective / profile.reference};
}

// Each size/time pair has the same quotient in GB/s. Round only for display.
const transferUnits = [
  {bytes: 1e9, size: 'GB', time: 's'},
  {bytes: 1e6, size: 'MB', time: 'ms'},
  {bytes: 1e3, size: 'KB', time: 'µs'},
  {bytes: 1, size: 'B', time: 'ns'},
];
const unitFor = bytes => transferUnits.find(unit => bytes >= unit.bytes) ?? transferUnits.at(-1);
export function sizeLabel(bytes) {
  const unit = unitFor(bytes);
  return Number((bytes / unit.bytes).toFixed(3)) + ' ' + unit.size;
}

export function bandwidthBreakdown({readBytes, writeBytes}, sdkUs) {
  const bytes = readBytes + writeBytes;
  const unit = unitFor(bytes);
  const time = (sdkUs * 1000 / unit.bytes).toLocaleString('zh-CN', {maximumFractionDigits: 9});
  return {
    read: sizeLabel(readBytes),
    write: sizeLabel(writeBytes),
    total: sizeLabel(bytes),
    time: time + ' ' + unit.time,
  };
}
