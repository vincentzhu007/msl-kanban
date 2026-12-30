"""One-use model and expert preload. No device or network access required."""
import io
from contextlib import contextmanager, nullcontext
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/playground'))
from cancellation import Generation
import qwen35_preload as preload
from qwen35_split import PHONE, MODEL, Request, stage_prompt
import temporary_ws_relay as relay


class PreloadTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(device='phone', port='19000', binrunner='.',
                                    model_path='@/bin/model.msl', split_long_runner='bin/runner')
        self.gen = Generation('phone')
        self.pool = preload.Preloader(self.args, nullcontext)

    @patch.object(relay, 'SPLIT_PORT', 8090)
    def test_only_model_and_bounded_block_hint_allowed(self):
        for blocks in [0, 1, 8]:
            self.assertEqual(relay.route(PHONE, '/v1/model/load', dict(model=MODEL, blocks=blocks)), 8090)
        for body in [dict(model=MODEL, blocks=n) for n in [-1, 9, True, '1']] + [
                dict(model=MODEL, prompt='private'), {}, None]:
            with self.assertRaises(ValueError):
                relay.route(PHONE, '/v1/model/load', body)
        with self.assertRaises(ValueError):
            relay.route('mate80-pro', '/v1/model/load', dict(model=MODEL))

    def test_budget_boundaries(self):
        self.assertEqual([preload.blocks(n, 1024) for n in [497, 498, 1024, 1025, 8192]], [0, 1, 1, 2, 8])
        self.assertEqual(preload.blocks(1024, 497), 0)
        self.assertEqual(preload.blocks(1024, 498), 1)

    def test_low_memory_standby_uses_actual_tokens_and_output_budget(self):
        self.args.split_low_memory_prefill = True
        self.assertEqual(preload.blocks(511, 64, True), 0)
        self.assertEqual(preload.blocks(512, 64, True), 1)
        self.assertIsNone(preload.blocks(498, 1024, True))
        for width, tokens, limit, fits in [
                (0, 497, 1024, True), (0, 511, 64, True), (0, 512, 64, False),
                (1, 498, 1024, False), (1, 512, 1024, True), (3, 3072, 1024, True),
                (4, 3073, 1024, False), (4, 3584, 1024, True), (5, 4097, 1024, True)]:
            with self.subTest(width=width, tokens=tokens):
                run = Mock(width=width, ready_at=None)
                run.finished.is_set.return_value = False
                self.pool.standby = run
                request = Request(b'full history', limit, tokens)
                with patch.object(self.pool, 'start') as start, patch.object(preload, 'stage_prompt') as stage:
                    self.pool.complete(request, self.gen, Mock())
                    if fits:
                        stage.assert_called_once()
                        run.retire.assert_not_called()
                        start.assert_not_called()
                    else:
                        run.retire.assert_called_once_with('phone')
                        stage.assert_not_called()
                        start.assert_called_once_with(None, request, self.gen)

    def test_new_chat_releases_previous_large_standby(self):
        run = Mock(width=2, ready_at=time.monotonic())
        run.finished.is_set.side_effect = [False, True]
        self.pool.standby = run
        with patch.object(self.pool, 'start') as start:
            self.pool.load(0)
            run.retire.assert_called_once_with('phone')
            start.assert_called_once_with(0)

    def test_low_memory_runner_flag_for_standby_and_cold(self):
        for enabled in (False, True):
            self.args.split_low_memory_prefill = enabled
            with patch('subprocess.Popen') as launch, patch.object(preload, 'stage_prompt'), patch('threading.Thread'):
                lease = MagicMock()
                preload.Runner(self.args, lease, 0)
                generation = Mock()
                preload.Runner(self.args, lease, None, Request(b'hello', 1024, 8), generation)
                for call in (launch, generation.launch):
                    command = call.call_args.args[0][-1]
                    self.assertEqual('--low-memory-prefill' in command, enabled)
                    self.assertIn('--mmap-misses', command)

    def test_lease_spans_standby_and_generation(self):
        leased = threading.Event()
        consume = threading.Event()
        @contextmanager
        def lease():
            leased.set()
            try:
                yield
            finally:
                leased.clear()
        @contextmanager
        def diagnostics():
            def lines():
                yield b'[pg-slabs] bytes=1684407808\n'
                yield b'[manifest] tokens=1024 rows=1024\n'
                yield b'[pg-memory] load 1000 1000\n'
                yield b'[pg-experts] records=6400\n'
                yield b'[prime] bytes=4968153088 missing_before=4096 missing_after=0 refresh_ms=65.0\n'
                yield b'[pg-memory] ready 4000 4100\n'
                yield b'[pg-ready] rows=1024\n'
                consume.wait(5)
                yield b'[pg-consumed]\n'
                yield b'[pg-input] tokens=36\n'
                yield b'[pg-memory] prefill 3900 4200\n'
                yield b'[pg-memory] decode 2100 4200\n'
                yield b'[pg-memory] done 2000 4200\n'
                yield b'[finish reason] EOS\n'
                yield b'exit=0 timedOut=false\n'
            yield lines()
        @contextmanager
        def submit(device, payload, job, consumed):
            self.assertEqual(payload, b'32\nhello')
            self.assertRegex(job, r'^pg-[a-f0-9]{32}\.job$')
            self.assertTrue(leased.is_set())
            consume.set()
            yield
            self.assertTrue(consumed())
        proc = Mock(stderr=diagnostics(), stdout=io.BytesIO('回答\n'.encode()), returncode=0)
        pool = preload.Preloader(self.args, lease)
        with patch('subprocess.Popen', return_value=proc) as start, patch.object(preload, 'stage_prompt', submit):
            run = pool.load()
            self.assertIs(pool.load(), run)
            state = run.status()
            self.assertTrue(leased.is_set())
            self.assertEqual(state['memory']['experts'], 6400)
            self.assertEqual(state['memory']['missing_bytes'], 0)
            self.assertEqual(state['loading'], [1000])
            self.assertIn('--playground-wait', start.call_args.args[0][-1])
            self.assertNotIn('hello', start.call_args.args[0][-1])
            text, samples = [], []
            reason, metrics = pool.complete(Request(b'hello', 32, 36), self.gen, text.append, samples.append)
            self.assertEqual(reason, 'stop')
            self.assertTrue(metrics['preloaded'])
            self.assertEqual(metrics['input_tokens'], 36)
            self.assertEqual(metrics['memory']['peak_kib'], 4200)
            self.assertEqual([s['phase'] for s in samples], ['load', 'ready', 'prefill', 'decode', 'done'])
            self.assertEqual(''.join(text), '回答')
            self.assertFalse(leased.is_set())
            self.assertIsNone(pool.standby)
            self.assertIs(self.gen.process, proc)
            start.assert_called_once()

    def test_mismatch_and_expiry_retire_before_cold_launch(self):
        for tokens, age, width in [(498, 0, 0), (25, 82, 0), (3583, 0, 4), (8192, 0, 8)]:
            run = Mock(width=width, ready_at=time.monotonic() - age)
            run.finished.is_set.return_value = False
            self.pool.standby = run
            request = Request(b'full history', 1024, tokens)
            with patch.object(self.pool, 'start') as start, patch.object(preload, 'stage_prompt') as stage:
                self.pool.complete(request, self.gen, Mock())
                run.retire.assert_called_once_with('phone')
                stage.assert_not_called()
                start.assert_called_once_with(None, request, self.gen)

    def test_streaming_standby_needs_no_prime_and_respects_cache_policy(self):
        for native in (True, False):
            with self.subTest(native=native):
                self.args.split_native_cache = native
                stop = threading.Event()

                @contextmanager
                def diagnostics():
                    def lines():
                        yield b'[prefill] preload=0 ring_blocks=12 native_slots=800\n'
                        yield b'[pg-memory] ready 1740708 1791732\n'
                        yield b'[pg-ready] rows=4096\n'
                        stop.wait(5)
                    yield lines()

                proc = Mock(stderr=diagnostics(), stdout=io.BytesIO(b''), returncode=0)
                with patch('subprocess.Popen', return_value=proc) as start:
                    run = self.pool.load(4)
                    try:
                        mem = run.status()['memory']
                        self.assertTrue(mem['streaming'])
                        self.assertEqual((mem['experts'], mem['ring_blocks'], mem['native_slots']), (0, 12, 800))
                        self.assertNotIn('prime_bytes', mem)
                        self.assertEqual('--mmap-misses' in start.call_args.args[0][-1], not native)
                    finally:
                        stop.set()
                        self.assertTrue(run.finished.wait(5))

    def test_streaming_boundary_and_manifest(self):
        for n in (3584, 4096):
            run = Mock(width=4, ready_at=None)
            run.finished.is_set.return_value = False
            self.pool.standby = run
            with patch.object(preload, 'stage_prompt') as stage:
                self.pool.complete(Request(b'prompt', 512, n), self.gen, Mock())
                stage.assert_called_once()
                run.retire.assert_not_called()
        log = (b'[wide] valid=4096 width=4096 chunks=1 expert_rows=32768\n'
               b'[manifest] tokens=4096 rows=1024 bank_offset=123\n[pg-input] tokens=3584\n'
               b'[finish reason] EOS\nexit=0 timedOut=false timeoutSec=240\n')
        reason, metrics = preload.read_report(0, log)
        self.assertEqual((metrics['input_tokens'], metrics['rows']), (3584, 4096))

    def test_failed_checksum_does_not_publish_job(self):
        job = 'pg-' + 'e' * 32 + '.job'
        with patch('subprocess.run', return_value=Mock(stdout='FAILED')) as run:
            with self.assertRaises(OSError), stage_prompt('phone', b'private', job):
                self.fail('unexpected handoff')
            check = run.call_args_list[1].args[0][-1]
            self.assertIn('sha256sum -c - && touch', check)
            self.assertNotIn('private', check)
            self.assertIn('rm -f ' + job + '.go ' + job, run.call_args.args[0][-1])

    def test_failed_launch_releases_lease(self):
        lease = MagicMock()
        self.pool.lease = lambda: lease
        with patch.object(preload, 'Runner', side_effect=OSError), self.assertRaises(OSError):
            self.pool.load()
        lease.__exit__.assert_called_once()
        self.assertIsNone(self.pool.standby)
