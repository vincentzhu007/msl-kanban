const origins = new Set(['https://msl-kanban.pages.dev', 'https://msl-kanban.vercel.app']);
const paths = new Set(['/v1/models', '/v1/model/status', '/v1/model/load', '/v1/model/unload', '/v1/chat/completions', '/v1/chat/cancel', '/device/start', '/device/end', '/device/input', '/device/frame']);
const fail = (status, message) => new Response(message, {status, headers:{'Cache-Control':'no-store'}});

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (!['/connect', '/playground'].includes(path)) return fail(404, 'Unknown endpoint');
    if (request.headers.get('Upgrade')?.toLowerCase() !== 'websocket') return fail(426, 'WebSocket required');
    if (path === '/connect') {
      if (!env.CONNECTOR_KEY || request.headers.get('Authorization') !== 'Bearer ' + env.CONNECTOR_KEY) return fail(403, 'Forbidden');
    } else if (!origins.has(request.headers.get('Origin'))) return fail(403, 'Origin denied');
    return env.RELAY.get(env.RELAY.idFromName('dog')).fetch(request);
  }
};

export class Relay {
  constructor(ctx) { this.ctx = ctx; }
  fetch(request) {
    const [client, socket] = Object.values(new WebSocketPair());
    if (new URL(request.url).pathname === '/connect') {
      const old = this.ctx.getWebSockets('dog');
      if (old.some(s => s.readyState === WebSocket.OPEN)) return fail(409, 'Connector already online');
      this.ctx.acceptWebSocket(socket, ['dog']);
    } else {
      if (!this.ctx.getWebSockets('dog').some(s => s.readyState === WebSocket.OPEN)) return fail(503, 'Model relay offline');
      if (this.ctx.getWebSockets('visitor').length >= 64) return fail(503, 'Busy');
      const id = crypto.randomUUID();
      this.ctx.acceptWebSocket(socket, ['visitor', id]);
      socket.serializeAttachment({id, origin:request.headers.get('Origin'), started:false});
    }
    return new Response(null, {status:101, webSocket:client});
  }
  webSocketMessage(socket, data) {
    const state = socket.deserializeAttachment();
    try {
      if (typeof data !== 'string') throw Error();
      if (!state) {
        const {id, event} = JSON.parse(data);
        if (typeof id !== 'string' || id.length !== 36 || typeof event !== 'string') throw Error();
        const visitor = this.ctx.getWebSockets(id)[0];
        if (visitor?.readyState === WebSocket.OPEN) visitor.send(event);
        return;
      }
      if (state.started || data.length > 65536 || !paths.has(JSON.parse(data)?.path)) throw Error();
      state.started = true;
      socket.serializeAttachment(state);
      const dog = this.ctx.getWebSockets('dog')[0];
      if (!dog || dog.readyState !== WebSocket.OPEN) throw Error();
      dog.send(JSON.stringify({id:state.id, origin:state.origin, request:data}));
    } catch {
      socket.close(1008, 'Invalid request or unavailable connection');
    }
  }
  webSocketClose(socket) {
    const state = socket.deserializeAttachment();
    if (!state && !this.ctx.getWebSockets('dog').some(s => s !== socket && s.readyState === WebSocket.OPEN)) {
      for (const visitor of this.ctx.getWebSockets('visitor')) visitor.close(1011, 'Model relay disconnected');
    } else if (state?.started) {
      const dog = this.ctx.getWebSockets('dog')[0];
      if (dog?.readyState === WebSocket.OPEN) dog.send(JSON.stringify({id:state.id, cancel:true}));
    }
    if (socket.readyState < WebSocket.CLOSING) socket.close(1000, 'Closed');
  }
  webSocketError(socket) { this.webSocketClose(socket); }
}
