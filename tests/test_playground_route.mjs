import test from 'node:test';
import assert from 'node:assert/strict';
import {onRequest} from '../functions/api/playground/[route].js';

function request(route, upgrade = true) {
  const headers = new Headers({Authorization:'Bearer example', Origin:'https://msl-kanban.pages.dev'});
  if (upgrade) headers.set('Upgrade', 'websocket');
  return onRequest({request:{method:'GET', headers}, params:{route}});
}

test('Playground isolates the 9050 connector from the existing worker', async t => {
  const calls = t.mock.method(globalThis, 'fetch', (url, opts) => ({url, status:101, ...opts}));
  for (const [suffix, worker] of [['', 'relay'], ['-9050', '9050']]) {
    const base = `https://msl-kanban-playground-${worker}.vincentzhu007.workers.dev/`;
    const visitor = await request('playground' + suffix);
    assert.equal(visitor.url, base + 'playground');
    assert.equal(visitor.headers.get('Origin'), 'https://msl-kanban.pages.dev');
    assert.equal(visitor.headers.has('Authorization'), false);
    const connector = await request('connect' + suffix);
    assert.equal(connector.url, base + 'connect');
    assert.equal(connector.headers.get('Authorization'), 'Bearer example');
    assert.equal(connector.headers.has('Origin'), false);
    assert.equal(connector.redirect, 'manual');
  }
  assert.equal((await request('playground-9050', false)).status, 426);
  assert.equal((await request('connect-9050-9050')).status, 404);
  assert.equal((await request('unknown')).status, 404);
  assert.equal(calls.mock.calls.length, 4);
});

test('a shared 9050 gateway remains discoverable before a dedicated connector is live', async t => {
  const calls = t.mock.method(globalThis, 'fetch', url => ({url, status:url.includes('-9050.') ? 503 : 101}));
  const visitor = await request('playground-9050');
  assert.match(visitor.url, /playground-relay\.vincentzhu007\.workers\.dev\/playground$/);
  assert.equal(visitor.status, 101);
  assert.equal((await request('connect-9050')).status, 503);
  assert.equal(calls.mock.calls.length, 3);
});
