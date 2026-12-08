import codecs
import json


def resident_events(source):
    # Runtime token fragments are bytes, not necessarily complete UTF-8 characters.
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    for raw in source:
        event = json.loads(raw)
        content = decoder.decode(bytes.fromhex(event.pop('content_hex', '')),
                                 final=bool(event.get('done')))
        if content:
            event['content'] = content
        yield event


def lifecycle(path, key, resident, generations, slot):
    if path == '/v1/chat/cancel':
        result = generations.cancel(key)
        if resident.loading_id == key:
            resident.cancel(key)
        return 200, result
    if path == '/v1/model/status':
        return 200, resident.status()
    if path == '/v1/model/load':
        if not key:
            raise ValueError('Missing request_id')
        with generations.track(key, resident.device, lambda: resident.cancel(key)) as operation:
            result = operation.submit(lambda: resident.load(key))
        return 200, result
    if path == '/v1/model/unload':
        if not slot.acquire(blocking=False):
            return 409, {'error':{'message':'请先停止当前生成，再卸载模型。'}}
        try:
            if resident.status()['state'] in ('generating', 'loading'):
                return 409, {'error':{'message':'模型正在使用，请稍后卸载。'}}
            resident.stop()
            return 200, resident.status()
        finally:
            slot.release()
    raise ValueError('Unknown model operation')
