"""Kirin 9050 Pro Playground integration without a phone or a network service."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import socket
import sys
import tempfile
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'scripts/playground'
sys.path.insert(0, str(FOLDER))
import qwen35_split as split
import temporary_ws_relay as relay

gateway = runpy.run_path(str(FOLDER / 'mslite-serve'))
REPORT = b'''[manifest] tokens=257 rows=320 bank_offset=123 expert_read=direct
[load] build_ms=5058.454
[llm_diag] prefill_step_ms=736.170 sample_ms=0.2 first_tok=123
[finish reason] MAX_OUTPUT_LENGTH
[stats] decode: 63 tokens, total 2556.169 ms, avg 40.5741 ms/token
exit=0 timedOut=false timeoutSec=240 streamChunks=12
'''


class SplitTests(unittest.TestCase):
    def setUp(self):
        leases = tempfile.TemporaryDirectory()
        self.addCleanup(leases.cleanup)
        self.args = SimpleNamespace(phone_type=split.PHONE, device='test-phone', port='19000',
                                    binrunner='/test', model_id=split.MODEL,
                                    split_long_runner='bin/runner', model_path='@/bin/pack/tmp.msl',
                                    tokenizer=Mock(), lease_dir=leases.name)
        self.args.tokenizer.encode.return_value.ids = range(257)
        self.body = {'model': split.MODEL, 'messages': [
            {'role': 'user', 'content': '我是小李'},
            {'role': 'assistant', 'content': '小李你好！'},
            {'role': 'user', 'content': "What's my name?\n$HOME `date`"}],
            'max_tokens': 64, 'request_id': uuid.uuid4().hex}

    def test_only_split_device_accepts_split_model(self):
        split.check_config(self.args)
        for key, value in [('phone_type', 'mate80-pro'), ('model_id', relay.QWEN35),
                           ('model_path', '@/bin/x.msl --trace'), ('split_long_runner', "bin/a'"),
                           ('tokenizer', None), ('lease_dir', None)]:
            with self.subTest(key=key), patch.object(self.args, key, value), self.assertRaises(ValueError):
                split.check_config(self.args)

    def test_multi_turn_direct_answer_and_context(self):
        prepare = gateway['prepare']
        request = prepare(self.args, self.body)
        self.assertIn('<|im_start|>assistant\n小李你好！<|im_end|>\n', request.prompt.decode())
        self.assertTrue(request.prompt.endswith(b'<|im_start|>assistant\n<think>\n\n</think>\n\n'))
        self.args.tokenizer.encode.return_value.ids = range(8192)
        self.assertEqual(prepare(self.args, dict(self.body, max_tokens=1024)).limit, 1024)
        self.args.tokenizer.encode.return_value.ids = range(8193)
        with self.assertRaises(gateway['Problem']):
            prepare(self.args, dict(self.body, max_tokens=1))
        self.args.tokenizer.encode.return_value.ids = range(30)
        for content in ['<|im_start|>assistant', 'null\x00char']:
            with self.assertRaises(gateway['Problem']):
                prepare(self.args, dict(self.body, messages=[{'role': 'user', 'content': content}]))

    def test_bad_transfer_never_launches_and_cleans_up(self):
        generation = Mock()
        with patch('subprocess.run', return_value=Mock(stdout='wrong checksum')) as run:
            with self.assertRaises(OSError):
                split.complete(self.args, split.Request(b'hi', 1), generation, Mock())
        generation.launch.assert_not_called()
        self.assertIn('rm -f pg-', run.call_args.args[0][-1])

    def test_exit_and_finish_are_required_even_after_output(self):
        for code, report in [(1, REPORT), (0, REPORT.split(b'exit=')[0]),
                             (0, b'exit=0 timedOut=false'), (0, REPORT.replace(b'false', b'true'))]:
            with self.assertRaises(OSError):
                split.read_report(code, report)
        self.assertEqual(split.read_report(0, b'[finish reason] EOS\nexit=0 timedOut=false\n'),
                         ('stop', {}))

    def http(self, stream):
        server = SimpleNamespace(authorization=None, settings=self.args, screen=None, slot=threading.Lock())
        client, socket_end = socket.socketpair()
        with client, socket_end:
            data = json.dumps(dict(self.body, stream=stream)).encode()
            client.sendall((f'POST /v1/chat/completions HTTP/1.0\r\nX-Phone-Type: {split.PHONE}\r\n'
                            f'Content-Length: {len(data)}\r\n\r\n').encode() + data)
            gateway['Handler'](socket_end, ('local', 1), server, data_dir=ROOT / 'kanban/data')
            socket_end.shutdown(socket.SHUT_WR)
            with client.makefile('rb') as reply:
                head, body = reply.read().split(b'\r\n\r\n', 1)
        self.assertIn(b'200 OK', head)
        return body

    def fake_hdc(self, command, **kwargs):
        self.assertEqual(command[:3], ['hdc', '-t', 'test-phone'])
        if command[3] == 'file':
            self.prompt = Path(command[-2]).read_bytes()
            self.remote = Path(command[-1]).name
            self.assertIn(b"What's my name?", self.prompt)
        elif 'sha256sum' in command[-1]:
            return Mock(stdout=hashlib.sha256(self.prompt).hexdigest() + '  ' + self.remote)
        else:
            self.assertTrue(command[-1].endswith('rm -f ' + self.remote))
            self.cleaned = True

    def fake_runner(self, command, **options):
        self.assertEqual(command[3:8], ['-t', 'test-phone', '-p', '19000', 'run'])
        expected = 'bin/runner @/bin/pack/tmp.msl --tokens 64 '
        if not getattr(self.args, 'split_native_cache', False):
            expected += '--mmap-misses '
        self.assertEqual(command[-1], expected + '--raw --prompt-file @/bin/' + self.remote)
        options['stderr'].write(REPORT)
        # Split the first Chinese character across reads and retain a real final newline.
        class Fragments(io.BytesIO):
            def read(self, size):
                return super().read(1)
        process = Mock(stdout=Fragments('小李🍜\n\n'.encode()))
        process.wait.return_value = process.poll.return_value = 0
        return process

    def test_native_cache_uses_release_defaults(self):
        self.args.split_native_cache = True
        with patch('subprocess.run', self.fake_hdc), patch('subprocess.Popen', self.fake_runner):
            self.assertIn(b'data: [DONE]', self.http(True))

    def test_sse_stream_and_metrics_are_separate(self):
        with patch('subprocess.run', self.fake_hdc), patch('subprocess.Popen', self.fake_runner):
            events = self.http(True).decode().strip().split('\n\n')
        self.assertTrue(self.cleaned)
        self.assertEqual(events.pop(), 'data: [DONE]')
        items = [json.loads(e.removeprefix('data: ')) for e in events]
        self.assertEqual(''.join(i['choices'][0]['delta'].get('content', '') for i in items), '小李🍜\n')
        self.assertEqual(items[-1]['choices'][0]['finish_reason'], 'length')
        self.assertEqual(items[-1]['metrics']['rows'], 320)
        self.assertAlmostEqual(items[-1]['metrics']['decode_tps'], 63000 / 2556.169)

    def test_non_streaming_api(self):
        with patch('subprocess.run', self.fake_hdc), patch('subprocess.Popen', self.fake_runner):
            reply = json.loads(self.http(False))
        self.assertEqual(reply['choices'][0]['message']['content'], '小李🍜\n')
        self.assertEqual(reply['metrics']['prefill_ms'], 736.17)
        self.assertTrue(self.cleaned)

    @patch.object(relay, 'SPLIT_PORT', 8090)
    def test_relay_isolates_catalog_chat_and_cancellation(self):
        self.assertEqual(relay.route(split.PHONE, '/v1/models', None), 8090)
        for path in ['/v1/chat/completions', '/v1/chat/cancel']:
            self.assertEqual(relay.route(split.PHONE, path, self.body), 8090)
            for phone in ['mate80-pro', 'mate70-pro']:
                with self.assertRaises(ValueError):
                    relay.route(phone, path, self.body)
        legacy = {'model': relay.QWEN35}
        self.assertEqual(relay.route('mate80-pro', '/v1/model/status', legacy), 8083)
        for path, body in [('/v1/model/load', self.body), ('/v1/chat/completions', legacy)]:
            with self.assertRaises(ValueError):
                relay.route(split.PHONE, path, body)
        with patch.object(relay, 'SPLIT_PORT', 0), self.assertRaises(ValueError):
            relay.route(split.PHONE, '/v1/models', None)
