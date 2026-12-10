import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {countLabel, families, familyOf, filterOperators, platformCounts} from '../kanban/static/operators/directory.mjs';

const catalog = {
  MsQuant4N0Group128: {kirin9030: ['1', '2']},
  SpectralOp: {kirin9050: ['1']},
  MsQuant4N0Group32: {kirin9030: ['1'], kirin9050: ['1']},
  MsDynQuant: {},
};

test('names sort naturally, including operators without the Ms prefix', () => {
  const names = ['MsDynQuant', 'MsQuant4N0Group32', 'MsQuant4N0Group128', 'SpectralOp'];
  assert.deepEqual(filterOperators(catalog), names);
  assert.deepEqual(filterOperators(catalog, {sort: 'desc'}), [...names].reverse());
  assert.deepEqual(filterOperators({Zeta: {}, MsZoo: {}}), ['Zeta', 'MsZoo']);
});

test('category, search and platform filters combine without hiding unmeasured entries by default', () => {
  const family = familyOf('MsQuant4N0Group32');
  const counts = {MsQuant4N0Group32: {specs: 1, rounds: 3}};
  assert.equal(family, '矩阵乘与投影');
  assert.equal(familyOf('SpectralOp'), '其他');
  assert.ok(families.includes('其他'));
  assert.deepEqual(filterOperators(catalog, {family, query: 'QUANT4 n0_group', counts}),
    ['MsQuant4N0Group32', 'MsQuant4N0Group128']);
  assert.deepEqual(filterOperators(catalog, {family, query: 'quant4-n0', counts, onlyMeasured: true}),
    ['MsQuant4N0Group32']);
  assert.deepEqual(filterOperators(catalog, {query: '类型转换'}), ['MsDynQuant']);
  assert.deepEqual(filterOperators(catalog, {family: '其他'}), ['SpectralOp']);
});

test('sort by distinct specifications, using natural name order for ties', () => {
  const counts = {
    MsQuant4N0Group32: {specs: 2, rounds: 6},
    MsQuant4N0Group128: {specs: 1, rounds: 30},
    SpectralOp: {specs: 2, rounds: 20},
  };
  assert.deepEqual(filterOperators(catalog, {counts, sort: 'specs'}),
    ['MsQuant4N0Group32', 'SpectralOp', 'MsQuant4N0Group128', 'MsDynQuant']);
});

test('legacy catalogs count repeated specs, measured rounds and hot samples separately', async () => {
  const index = {operators: {Matmul: {chip: ['a', 'b'], other: ['ignore']}, Sim: {chip: ['sim']}}};
  const run = {warmup: 3, hot: [['12:00:00', null, 2], ['12:00:01', 1, 2], ['12:00:02', null, null]]};
  const a = {cases: [{id: 'x', runs: [run, run]}, {id: 'y', runs: [run]}]};
  const b = {cases: [{id: 'x', runs: [run]}, {id: 'empty', runs: [{warmup: 5, hot: []}]}]};
  const sim = {simulations: [{id: 'x', trace: {cycles: 5000}}]};
  const counts = await platformCounts(index, 'chip', path => ({a, b, sim})[path]);
  assert.deepEqual(counts.Matmul, {specs: 2, records: 3, rounds: 4, samples: 8});
  assert.deepEqual(counts.Sim, {specs: 0, records: 0, rounds: 0, samples: 0});
  assert.equal(countLabel(counts.Matmul), '2 个规格');
  assert.equal(countLabel(counts.Sim), '暂无实测');
  assert.equal(countLabel(undefined), '暂无实测');
});

test('all published directory totals agree with the underlying records on each platform', async () => {
  const root = new URL('../kanban/operator-data/', import.meta.url);
  const read = path => JSON.parse(readFileSync(new URL(path, root), 'utf8'));
  const index = read('catalog.json');
  for (const platform of Object.keys(index.platforms)) {
    const expected = await platformCounts({operators: index.operators}, platform, read);
    assert.deepEqual(await platformCounts(index, platform, () => assert.fail('index should include counts')), expected);
  }
});
