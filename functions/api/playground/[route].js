// Keep both ends on the Pages hostname. The Worker validates the connector key and visitor origin.
export function onRequest({request, params}) {
  if (request.method !== 'GET' || request.headers.get('Upgrade')?.toLowerCase() !== 'websocket')
    return new Response('WebSocket required', {status:426});
  const split = params.route.endsWith('-9050');
  const route = split ? params.route.slice(0, -5) : params.route;
  if (!['connect', 'playground'].includes(route))
    return new Response('Unknown endpoint', {status:404});
  const headers = new Headers({'Upgrade':'websocket'});
  for (const name of (route === 'connect' ? ['Authorization'] : ['Origin'])) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  // Each host has a separate connector key and a single independent relay.
  const worker = split ? 'msl-kanban-playground-9050' : 'msl-kanban-playground-relay';
  return fetch(`https://${worker}.vincentzhu007.workers.dev/${route}`,
    {headers, redirect:'manual'});
}
