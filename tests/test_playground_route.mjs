import test from 'node:test';
import assert from 'node:assert/strict';
import {onRequest} from '../functions/api/playground/[route].js';

function request(route, upgrade = true) {
  const headers = new Headers({Authorization:'Bearer example', Origin:'https://msl-kanban.pages.dev'});
  if (upgrade) headers.set('Upgrade', 'websocket');
  return onRequest({request:{method:'GET', headers}, params:{route}});
}

test('Playground isolates the 9050 connector from the existing worker', t => {
  const calls = t.mock.method(globalThis, 'fetch', (url, opts) => ({url, ...opts}));
  for (const [suffix, worker] of [['', 'relay'], ['-9050', '9050']]) {
    const base = `https://msl-kanban-playground-${worker}.vincentzhu007.workers.dev/`;
    const visitor = request('playground' + suffix);
    assert.equal(visitor.url, base + 'playground');
    assert.equal(visitor.headers.get('Origin'), 'https://msl-kanban.pages.dev');
    assert.equal(visitor.headers.has('Authorization'), false);
    const connector = request('connect' + suffix);
    assert.equal(connector.url, base + 'connect');
    assert.equal(connector.headers.get('Authorization'), 'Bearer example');
    assert.equal(connector.headers.has('Origin'), false);
    assert.equal(connector.redirect, 'manual');
  }
  assert.equal(request('playground-9050', false).status, 426);
  assert.equal(request('connect-9050-9050').status, 404);
  assert.equal(request('unknown').status, 404);
  assert.equal(calls.mock.calls.length, 4);
});
