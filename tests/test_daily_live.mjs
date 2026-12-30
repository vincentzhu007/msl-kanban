import test from 'node:test';
import assert from 'node:assert/strict';
import {workflowJobs, mergeJobs, statusLabel, jobLoader} from '../kanban/static/daily-live.mjs';
import {dailyTaskSummary} from '../kanban/static/summary-model.mjs';

const run = {id: 123, run_attempt: 1, status: 'queued', run_started_at: '2026-12-29T20:00:00Z'};
const archive = {id:'daily-20261230-a-123-1',recipe_id:'a',date:'20261230',
  status:'BLOCKED',stage:'ENV_CHECK',started_at:'2026-12-29T20:01:00Z'};
const read = (jobs, current=run) => url => url.includes('/workflows/')
  ? {workflow_runs:[current]} : {jobs};

test('an outage keeps the last queue snapshot until the archive replaces it', async t => {
  const snapshot = await workflowJobs(read([{name:'a',status:'queued'}]));
  let published = [];
  const load = jobLoader(async () => Response.json(published));
  const request = t.mock.method(globalThis, 'fetch', async url =>
    url === '/api/daily-live' ? Response.json(snapshot) : new Response(null, {status:403}));
  assert.equal((await load()).jobs[0].stage, 'QUEUED');
  request.mock.mockImplementation(async () => { throw Error('offline'); });
  const cached = await load();
  assert.equal(cached.stale, true);
  assert.equal(cached.jobs[0].stage, 'QUEUED');
  published = [archive];
  assert.deepEqual((await load()).jobs, [archive]);
});

test('public Actions API supplies execution status even when the edge quota is exhausted', async t => {
  const request = t.mock.method(globalThis, 'fetch', async url => {
    assert.ok(url.startsWith('https://api.github.com/repos/vincentzhu007/msl-kanban/actions/'));
    return Response.json(read([{name:'a',status:'in_progress'}])(url));
  });
  const load = jobLoader(async () => Response.json([]));
  assert.equal((await load()).jobs[0].stage, 'IN_PROGRESS');
  assert.equal((await load()).stale, false);
  assert.equal(request.mock.callCount(), 2);
});

test('queue and execution count as running; an archived block overrides a failed action', async () => {
  const live = await workflowJobs(read([
    {name:'select', status:'completed', conclusion:'success'},
    {name:'a',status:'completed',conclusion:'failure'},
    {name:'b',status:'queued'}, {name:'c',status:'in_progress'}
  ]));
  const jobs = mergeJobs([archive],live);
  assert.equal(jobs.length, 3);
  assert.deepEqual(jobs.map(statusLabel), ['阻塞','运行中 · 排队','运行中 · 执行']);
  assert.equal(jobs[1].date,'20261230');
  const {counts} = dailyTaskSummary(jobs);
  assert.equal(counts.RUNNING,2);
  assert.equal(counts.BLOCKED,1);
});

test('an attempt only contributes new jobs; preserve historical attempts and backfill date', async () => {
  const retry = {...run,run_attempt:2,display_title:'Daily [date=20261228]'};
  const live = await workflowJobs(read([
    {name:'a',status:'in_progress'},
    {name:'b',status:'completed',conclusion:'success',completed_at:'2026-12-29T19:00:00Z'}
  ],retry));
  assert.equal(live.length,1);
  assert.equal(live[0].id,'daily-20261228-a-123-2');
  assert.equal(mergeJobs([archive],live).length,2);
  assert.equal(mergeJobs([{...archive,id:'daily-20261229-a-123-2'}],live).length,1);
});
