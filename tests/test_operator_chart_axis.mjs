import assert from 'node:assert/strict';
import test from 'node:test';
import {scaleTicks} from '../kanban/static/operators/chart-axis.mjs';

function checkGrid(scale, data) {
  const {ticks, position} = scale;
  assert.ok(ticks.length >= 2 && ticks.length <= 6);
  assert.equal(new Set(ticks.map(tick => tick.label)).size, ticks.length);
  for (let i = 1; i < ticks.length; i++) assert.ok(ticks[i - 1].value < ticks[i].value);
  assert.equal(position(ticks[0].value), 0);
  assert.equal(position(ticks.at(-1).value), 1);
  for (const value of data) assert.ok(position(value) >= -1e-9 && position(value) <= 1 + 1e-9);
}

test('linear latency grids use whole numbers when possible and readable decimals for sub-microsecond readings', () => {
  for (const data of [[20, 30], [1710.35, 2366.92], [0.2, 0.87], [0.000025, 0.000046], [205.1, 205.4]]) {
    const scale = scaleTicks(data);
    assert.equal(scale.kind, 'linear');
    assert.ok(scale.ticks.length >= 4);
    checkGrid(scale, data);
  }
  assert.ok(scaleTicks([20, 30]).ticks.every(t => Number.isInteger(t.value)));
  assert.ok(scaleTicks([0.2, 0.87]).ticks.every(t => t.label.length <= 4));
});

test('a 10× spread switches to a logarithmic grid and equal ratios take equal vertical space', () => {
  const data = [10, 100, 1000, 10000];
  const scale = scaleTicks(data);
  assert.equal(scale.kind, 'log');
  checkGrid(scale, data);
  const decade = scale.position(100) - scale.position(10);
  assert.ok(Math.abs(scale.position(1000) - scale.position(100) - decade) < 1e-9);
  assert.ok(scale.position(100) - scale.position(10) >
    scaleTicks(data, 'linear').position(100) - scaleTicks(data, 'linear').position(10));
  assert.equal(scaleTicks([10, 99]).kind, 'linear');
  assert.equal(scaleTicks([10, 100]).kind, 'log');
  assert.equal(scaleTicks(data, 'linear').kind, 'linear');
  assert.equal(scaleTicks([240, 244], 'log').kind, 'log');
  checkGrid(scaleTicks([240, 244], 'log'), [240, 244]);
});

test('fixed, empty and invalid series still produce finite, distinct ticks', () => {
  for (const data of [[0], [311], [0.08], [], [NaN, null, Infinity], [0, 102], [-1, 9]]) {
    for (const mode of ['linear', 'auto', 'log']) {
      const scale = scaleTicks(data, mode);
      checkGrid(scale, data.filter(Number.isFinite));
      if (!data.filter(Number.isFinite).length || data.some(v => Number.isFinite(v) && v <= 0)) {
        assert.equal(scale.kind, 'linear');
      }
    }
  }
});

test('logarithmic grids keep their end bounds and remain sparse across several decades', () => {
  for (const data of [[30, 3000], [0.000031, 14], [0.000001, 0.00001], [1, 1e10]]) {
    const scale = scaleTicks(data);
    assert.equal(scale.kind, 'log');
    checkGrid(scale, data);
    for (const {value} of scale.ticks) {
      const factor = value / 10 ** Math.floor(Math.log10(value));
      assert.ok([1, 2, 5].some(n => Math.abs(n - factor) < 1e-9));
    }
  }
});
