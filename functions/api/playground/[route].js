// Keep both ends on the Pages hostname. The Worker validates the connector key and visitor origin.
export async function onRequest({request, params}) {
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
  const forward = worker => fetch(`https://${worker}.vincentzhu007.workers.dev/${route}`,
    {headers, redirect:'manual'});
  if (split) {
    // Only fall back before a visitor socket opens. Never replay a chat request
    // or forward a connector's secret to a different worker.
    try {
      const response = await forward('msl-kanban-playground-9050');
      if (route === 'connect' || response.status === 101) return response;
    } catch (error) {
      if (route === 'connect') throw error;
    }
  }
  return forward('msl-kanban-playground-relay');
}
