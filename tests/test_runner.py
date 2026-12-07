import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from bench_common.metrics import validate_rows
from bench_common.runner import EarlyEOSError, next_sample_tick, run_profile


class RunnerTests(unittest.TestCase):
    def test_pss_sampling_keeps_one_second_ticks_and_skips_overruns(self):
        self.assertEqual(next_sample_tick(10.0, 10.66), 11.0)
        self.assertEqual(next_sample_tick(11.0, 12.2), 13.0)
        self.assertEqual(next_sample_tick(13.0, 15.0), 15.0)

    def test_pull_timeout_does_not_abort_collection(self):
        fixture = ROOT / 'reports/qwen3-9030-daily-20261026/pr-validation/results-aligned'
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'run'
            pulls = []
            profile = dict(device='test', port='1', binrunner=tmp, output=str(out),
                           binary='test', model='@/bin/model', log='result.log',
                           process='worker', backend='msl', completion='DESTROY status=0')

            def execute(command, **kwargs):
                if command[0] == 'hdc':
                    result = '123 worker\n' if command[-1].startswith('ps ') else 'memory sample\n'
                elif 'pull' in command:
                    pulls.append(1)
                    if len(pulls) == 1:
                        raise subprocess.TimeoutExpired(command, 30)
                    (out / 'inference.log').write_text((fixture / 'inference.log').read_text())
                    result = ''
                else:
                    result = 'WORKER_PID 123'
                return subprocess.CompletedProcess(command, 0, result, '')

            with patch.object(sys, 'argv', ['run', '--initial-wait', '.05', '--poll-interval', '.01']), patch('bench_common.runner.subprocess.run', side_effect=execute):
                run_profile(profile)
            self.assertEqual(len(pulls), 2)
            self.assertEqual(len(json.loads((out / 'samples.json').read_text())), 5)
            self.assertTrue(list(out.glob('memory-*.txt')))

    def test_safe_transport_pull_timeout_keeps_sampling_and_the_session(self):
        fixture = ROOT / 'reports/qwen3-9030-daily-20261026/pr-validation/results-aligned'
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'run'
            pulls = []

            class Transport:
                closed = False

                def invoke(self, args, timeout):
                    if args[0] == 'run':
                        return subprocess.CompletedProcess(args, 0, 'WORKER_PID 123\n', '')
                    pulls.append(args)
                    if len(pulls) == 1:
                        raise subprocess.TimeoutExpired(args, timeout)
                    (out / 'inference.log').write_text((fixture / 'inference.log').read_text())
                    return subprocess.CompletedProcess(args, 0, '', '')

            transport = Transport()
            profile = dict(device='test', port='19147', binrunner=tmp, output=str(out),
                           binary='test', model='@/bin/model', log='result.log',
                           process='worker', backend='msl', completion='DESTROY status=0',
                           transport=transport)

            def execute(command, **kwargs):
                self.assertNotIn('binrunner', command)
                self.assertNotIn('force-stop', ' '.join(command))
                result = '123 worker\n' if command[-1].startswith('ps ') else 'memory sample\n'
                return subprocess.CompletedProcess(command, 0, result, '')

            with patch.object(sys, 'argv', ['run', '--initial-wait', '.05', '--poll-interval', '.01']), \
                 patch('bench_common.runner.subprocess.run', side_effect=execute):
                run_profile(profile)
            self.assertGreaterEqual(len(pulls), 2)
            self.assertFalse(transport.closed)
            self.assertTrue((out / 'samples.json').exists())

    def test_q30_eos_minimum(self):
        recipe = json.loads((ROOT / 'recipes/qwen25-15b-msl-q30-kirin9020.json').read_text())
        work = recipe['workload']
        for actual, reason, accepted in [(4, 1, False), (5, 1, True), (9, 1, True),
                                         (9, 3, False), (128, 3, True), (129, 1, False)]:
            with self.subTest(actual=actual, reason=reason):
                row = dict(run=1, status=0, output_callbacks=actual, finish_reason=reason,
                           ttft_ms=1, decode_ms=1, decode_tps=1, total_ms=2)
                args = ([row], 'msl', 1, work['input_tokens'], work['output_tokens'],
                        work['min_output_tokens'])
                if accepted:
                    validate_rows(*args)
                else:
                    with self.assertRaises(ValueError):
                        validate_rows(*args)

    def test_early_eos_fails_on_first_pull_without_destroy_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'run'
            profile = dict(device='test', port='1', binrunner=tmp, output=str(out),
                           binary='probe', model='model', log='result.log',
                           process='worker', backend='msl', completion='DESTROY status=0')
            pulls = []
            def execute(command, **kwargs):
                if 'pull' in command:
                    pulls.append(command)
                    self.assertEqual(len(pulls), 1)
                    row = dict(run=1, status=0, finish_reason=1, output_callbacks=9)
                    (out / 'inference.log').write_text('RESULT ' + json.dumps(row) + '\n')
                return subprocess.CompletedProcess(command, 0, 'WORKER_PID 123', '')

            with patch('bench_common.runner.subprocess.run', side_effect=execute):
                with self.assertRaisesRegex(EarlyEOSError, '第 1 轮提前 EOS，输出回调 9/128'):
                    run_profile(profile, ['--initial-wait', '0', '--poll-interval', '.01'])
            self.assertFalse((out / 'samples.json').exists())

    def test_frozen_worker_invalidates_measurement(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'run'
            profile = dict(device='test', port='1', binrunner=tmp, output=str(out),
                           binary='test', model='model', log='result.log',
                           process='worker', backend='msl', completion='DONE', require_thawed=True)
            def execute(command, **kwargs):
                if command[0] == 'hdc':
                    result = '123 worker\n' if command[-1].startswith('ps ') else '1:freezer:/Frozen\n'
                else:
                    result = 'WORKER_PID 123'
                return subprocess.CompletedProcess(command, 0, result, '')
            with patch('bench_common.runner.subprocess.run', side_effect=execute):
                with self.assertRaisesRegex(RuntimeError, 'Memory sampler failed') as caught:
                    run_profile(profile, ['--initial-wait', '.05'])
            self.assertIn('frozen', str(caught.exception.__cause__))
            self.assertFalse((out / 'samples.json').exists())
            self.assertIn('Frozen', (out / 'memory-0000.txt').read_text())

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / 'existing.log'
            marker.write_text('keep')
            profile = dict(device='test', port='1', binrunner=tmp, output=tmp,
                           binary='test', model='model', log='result.log')
            with patch.object(sys, 'argv', ['run']), self.assertRaises(SystemExit):
                run_profile(profile)
            self.assertEqual(marker.read_text(), 'keep')
