import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {selectModelStep} from '../kanban/static/operators/model-view.mjs';

const directory = new URL('../kanban/operator-data/', import.meta.url);
const read = path => JSON.parse(readFileSync(new URL(path, directory), 'utf8'));

test('each mapped operator case exists on its declared platform', () => {
  const {operators, latest_daily: daily, scope} = read('catalog.json');
  const mapped = new Set();
  const recorded = new Set();
  for (const [operator, platforms] of Object.entries(operators)) {
    for (const [platform, files] of Object.entries(platforms)) {
      for (const file of files) {
        for (const item of read(file).cases) recorded.add(JSON.stringify([operator, platform, item.id]));
      }
    }
  }
  for (const model of read('models.json').models) {
    const steps = model.stages.flatMap(stage => stage.steps);
    assert.equal(new Set(steps.map(step => step.id)).size, steps.length, `Duplicate step in ${model.name}`);
    for (const step of steps) {
      for (const {operator, cases} of step.operators) {
        for (const [platform, ids] of Object.entries(cases ?? {})) {
          for (const id of ids) {
            const key = JSON.stringify([operator, platform, id]);
            mapped.add(key);
            if (daily?.platform_status?.[platform]) continue;
            assert.ok(recorded.has(key),
              `${model.name} / ${step.id}: missing ${platform} / ${operator} / ${id}`);
          }
        }
      }
    }
  }
  if (scope === 'model-daily') for (const key of recorded) assert.ok(mapped.has(key), key);
});

const model = {stages: [{steps: [
  {id: 'input', operators: []},
  {id: 'projection', operators: [{operator: 'Matmul', kind: 'primary', cases: {chipA: ['a'], chipB: ['b']}}]},
]}]};
const previous = {operator: 'Matmul', caseId: 'a'};

test('explicitly choosing an unmeasured step clears the previous case', () => {
  assert.deepEqual(selectModelStep(model, 'chipA', () => ({}), 'input', previous), {stepId: 'input', selection: null});
});

test('changing platform uses only measurements bound to that step on the new platform', () => {
  assert.deepEqual(selectModelStep(model, 'chipB', () => ({}), 'projection', previous), {
    stepId: 'projection', selection: {operator: 'Matmul', caseId: 'b'},
  });
  assert.deepEqual(selectModelStep(model, 'chipB', () => null, 'projection', previous), {
    stepId: 'projection', selection: null,
  });
});
