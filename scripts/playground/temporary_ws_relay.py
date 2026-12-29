import asyncio, json, os, urllib.request, urllib.error
from qwen35_preload import load_request
from qwen35_split import PHONE as SPLIT_PHONE, MODEL as SPLIT_MODEL

ALLOWED = {'https://msl-kanban.pages.dev', 'https://msl-kanban.vercel.app'}
QWEN35 = 'Qwen3.5 · 3001（临时）'
QWEN4 = 'Qwen3-4B'
QWEN4_PORT = int(os.environ.get('PLAYGROUND_QWEN4B_PORT', '0'))
SPLIT_PORT = int(os.environ.get('PLAYGROUND_QWEN35_SPLIT_PORT', '0'))


def route(phone, path, body):
    model = body.get('model') if isinstance(body, dict) else None
    if phone == SPLIT_PHONE or model == SPLIT_MODEL:
        if phone != SPLIT_PHONE or not SPLIT_PORT:
            raise ValueError('Split-long service unavailable on selected phone')
        if path == '/v1/models' and body is None:
            return SPLIT_PORT
        if path == '/v1/model/load' and load_request(body, SPLIT_MODEL):
            return SPLIT_PORT
        if model == SPLIT_MODEL and path in ('/v1/chat/completions', '/v1/chat/cancel'):
            return SPLIT_PORT
        raise ValueError('Unsupported split-long request')
    if model == QWEN4:
        if not QWEN4_PORT or phone != 'mate80-pro':
            raise ValueError('Qwen3-4B unavailable on selected phone')
        return QWEN4_PORT
    return 8083 if model == QWEN35 else 8081


def qwen4_registered():
    if not QWEN4_PORT:
        return False
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{QWEN4_PORT}/v1/models', timeout=2) as reply:
            return any(item.get('id') == QWEN4 for item in json.load(reply)['data'])
    except (OSError, ValueError, KeyError, TypeError):
        return False


async def handle(ws):
    if ws.request.headers.get('Origin') not in ALLOWED:
        await ws.close(1008, 'Origin not allowed')
        return
    try:
        msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
        path = msg.get('path')
        if path not in ('/v1/models', '/v1/chat/completions', '/v1/chat/cancel', '/v1/model/load', '/v1/model/status', '/v1/model/unload'):
            raise ValueError('Unsupported path')
        body = msg.get('body')
        if path.endswith('completions') and not isinstance(body, dict):
            raise ValueError('Invalid body')
        payload = json.dumps(body).encode() if body is not None else None
        phone = msg.get('phone', 'mate80-pro')
        port = route(phone, path, body)
        req = urllib.request.Request(f'http://127.0.0.1:{port}' + path, data=payload,
            headers={'Content-Type':'application/json', 'X-Phone-Type':phone})
        queue = asyncio.Queue(maxsize=1024)
        loop = asyncio.get_running_loop()
        def put(item):
            asyncio.run_coroutine_threadsafe(queue.put(item), loop).result(timeout=10)
        def forward():
            try:
                with urllib.request.urlopen(req, timeout=930) as response:
                    put({'status':response.status, 'content_type':response.headers.get('Content-Type','')})
                    if path == '/v1/models' and phone != SPLIT_PHONE:
                        models = json.load(response)
                        models['data'].append({'object':'model', 'id':QWEN35, 'owned_by':'mslite', 'created':0})
                        if phone == 'mate80-pro' and qwen4_registered():
                            models['data'].append({'object':'model', 'id':QWEN4, 'owned_by':'mslite', 'created':0})
                        put({'data':json.dumps(models, ensure_ascii=False)})
                    else:
                        for line in response:
                            put({'data':line.decode('utf-8')})
                    put({'end':True})
                    return
            except urllib.error.HTTPError as error:
                put({'status':error.code, 'content_type':'application/json'})
                put({'data':error.read().decode('utf-8')})
                put({'end':True})
            except Exception:
                put({'error':'模型服务连接失败'})
        task = asyncio.create_task(asyncio.to_thread(forward))
        while True:
            event = await asyncio.wait_for(queue.get(), 935)
            await ws.send(json.dumps(event, ensure_ascii=False))
            if event.get('end') or event.get('error'):
                break
        await task
    except (ValueError, TypeError, json.JSONDecodeError):
        await ws.close(1008, 'Invalid request')
    except (TimeoutError, ConnectionError):
        await ws.close(1011, 'Request failed')

async def main():
    from websockets.asyncio.server import serve
    port = int(os.environ.get('PLAYGROUND_RELAY_PORT', '18083'))
    async with serve(handle, '127.0.0.1', port, max_size=65536, ping_interval=20):
        await asyncio.Future()


if __name__ == '__main__':
    asyncio.run(main())
