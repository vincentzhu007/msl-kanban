import {logicalTraffic} from './traffic.mjs';

// Fixed dashboard references in decimal GB/s, shared across shapes and read/write mixes.
const platformBandwidth = new Map([
  ['kirin9030', 64],
  ['kirin9050', 72],
]);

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
