// Keep both ends on the Pages hostname. The Worker validates the connector key and visitor origin.
export function onRequest({request, params}) {
  if (request.method !== 'GET' || request.headers.get('Upgrade')?.toLowerCase() !== 'websocket')
    return new Response('WebSocket required', {status:426});
  if (!['connect', 'playground'].includes(params.route))
    return new Response('Unknown endpoint', {status:404});
  const headers = new Headers({'Upgrade':'websocket'});
  for (const name of (params.route === 'connect' ? ['Authorization'] : ['Origin'])) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  return fetch('https://msl-kanban-playground-relay.vincentzhu007.workers.dev/' + params.route,
    {headers, redirect:'manual'});
}
