"""Forward each Playground request to the loopback-only relay on the device host."""
import asyncio
import json
import os
import random
from websockets.asyncio.client import connect

ORIGINS = {'https://msl-kanban.pages.dev', 'https://msl-kanban.vercel.app'}
EDGE = 'wss://msl-kanban.pages.dev/api/playground/connect'
SPLIT = os.environ.get('PLAYGROUND_PHONE') == 'kirin9050-pro'
if SPLIT:
    EDGE += '-9050'
LOCAL = 'ws://127.0.0.1:18083'
SPLIT_LOCAL = 'ws://127.0.0.1:' + str(int(os.environ.get('PLAYGROUND_SPLIT_RELAY_PORT', '18083')))


async def forward(edge, message):
    request_id = message['id']

    async def send(event):
        await edge.send(json.dumps({'id': request_id, 'event': event}, ensure_ascii=False))

    try:
        is_split = json.loads(message['request']).get('phone') == 'kirin9050-pro'
        if SPLIT and not is_split:
            raise ValueError('Wrong relay')
        async with connect(SPLIT_LOCAL if is_split else LOCAL, origin=message['origin'], proxy=None, max_size=8 << 20) as ws:
            await ws.send(message['request'])
            async for event in ws:
                await send(event)
                obj = json.loads(event)
                if obj.get('end') or obj.get('error'):
                    return
    except (OSError, ValueError, TimeoutError):
        pass
    except Exception as exc:
        print('local relay:', type(exc).__name__, flush=True)
    await send(json.dumps({'error': '模型中继连接中断，请重试。'}, ensure_ascii=False))


async def run():
    delay = 1
    key = os.environ['CONNECTOR_KEY']
    while True:
        jobs = {}

        def finished(task):
            if not task.cancelled():
                task.exception()
            jobs.pop(task.get_name(), None)

        try:
            async with connect(EDGE, additional_headers={'Authorization': 'Bearer ' + key},
                               open_timeout=15, ping_interval=20, ping_timeout=35) as edge:
                print('Cloudflare connector online', flush=True)
                delay = 1
                async for raw in edge:
                    msg = json.loads(raw)
                    request_id = msg['id']
                    if msg.get('cancel'):
                        if request_id in jobs:
                            jobs[request_id].cancel()
                    elif msg.get('origin') in ORIGINS and request_id not in jobs:
                        task = asyncio.create_task(forward(edge, msg), name=request_id)
                        jobs[request_id] = task
                        task.add_done_callback(finished)
        except Exception as exc:
            print('Cloudflare connection:', type(exc).__name__, flush=True)
        finally:
            tasks = list(jobs.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(delay + random.random())
        delay = min(30, delay * 2)


if __name__ == '__main__':
    asyncio.run(run())
