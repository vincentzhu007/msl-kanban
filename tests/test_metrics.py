"""Regression coverage against original device evidence, without phone access."""
import copy
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import shutil
import unittest
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from bench_common.metrics import validate_rows, read_memory, summarize, initialization

CASES = [
    ("scripts/edge_slm_bench/summarize_2k.py", "reports/edge-slm/20261026-qwen25-05b-w4a16-9020/context2048-input1024-output128"),
    ("scripts/edge_slm_bench/summarize_qwen3.py", "reports/qwen3-9030-daily-20261026/pr-validation/results-aligned"),
    ("scripts/edge_llama_bench/summarize.py", "reports/edge-slm/20261026-llama-q40-cpu9020"),
]


class MeasurementTests(unittest.TestCase):
    def test_archived_results_are_unchanged(self):
        for script, fixture in CASES:
            with self.subTest(script=script), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "results"
                shutil.copytree(ROOT / fixture, target)
                expected = json.loads((target / "benchmark.json").read_text())
                subprocess.run([sys.executable, str(ROOT / script), str(target)], check=True, stdout=subprocess.DEVNULL)
                actual = json.loads((target / "benchmark.json").read_text())
                self.assertEqual(expected, actual)

    def test_rejects_duplicate_or_failed_runs_even_under_optimization(self):
        rows = json.loads((ROOT / CASES[1][1] / "samples.json").read_text())
        for field, value in (("run", 1), ("status", 1), ("output_callbacks", 127), ("ttft_ms", float('nan'))):
            invalid = copy.deepcopy(rows)
            invalid[1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_rows(invalid)

    def test_excludes_process_exit_samples_but_not_other_errors(self):
        wall = 1700000000000
        log = f"WALL_MS {wall} MONOTONIC_MS 0\nPHASE inference run=1 monotonic_ms=0\nPHASE end run=1 monotonic_ms=1000"
        rows = [{'run': 1, 'ttft_ms': 100}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'memory-0001.txt'
            def write_sample(start):
                path.write_text(f"PID 123\n{start * 1000000}\nhidumper: No such process: 123\n{(start + 10) * 1000000}\n")
            write_sample(wall + 1001)
            with self.assertWarnsRegex(UserWarning, 'excluded terminal sample'):
                self.assertEqual(read_memory(Path(tmp), log, rows), [])
            write_sample(wall + 999)
            with self.assertWarnsRegex(UserWarning, 'excluded terminal sample'):
                self.assertEqual(read_memory(Path(tmp), log, rows), [])
            path.write_text(f"PID 123\n{(wall + 1001) * 1000000}\nother error\n{(wall + 1011) * 1000000}\n")
            with self.assertRaisesRegex(ValueError, 'Incomplete memory'):
                read_memory(Path(tmp), log, rows)

    def test_non_positive_pss_total_is_ignored(self):
        # 2026-12-13 rule: an all-zero PSS table is invalid data and is ignored, not a failure.
        wall = 1_700_000_000_000
        log = (
            f'WALL_MS {wall} MONOTONIC_MS 0\n'
            'PHASE inference run=1 monotonic_ms=0\nPHASE end run=1 monotonic_ms=5000\n'
            'PHASE inference run=2 monotonic_ms=5000\nPHASE end run=2 monotonic_ms=9000\n'
        )
        rows = [
            {'run': 1, 'status': 0, 'output_callbacks': 128, 'finish_reason': 3,
             'ttft_ms': 10, 'decode_ms': 10, 'total_ms': 20, 'decode_tps': 1},
            {'run': 2, 'status': 0, 'output_callbacks': 128, 'finish_reason': 3,
             'ttft_ms': 10, 'decode_ms': 10, 'total_ms': 20, 'decode_tps': 1},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for index, start in enumerate((wall + 1000, wall + 6000)):
                (directory / f'memory-{index:04d}.txt').write_text(
                    f'PID 9\n{start * 1000000}\n  Graph 1\n  Total 0\n{(start + 10) * 1000000}\n')
            with self.assertWarnsRegex(UserWarning, 'Non-positive PSS Total'):
                self.assertEqual(read_memory(directory, log, rows), [])
            (directory / 'memory-0000.txt').write_text(
                f'PID 9\n{(wall + 1000) * 1000000}\nhidumper failed\n{(wall + 1010) * 1000000}\n')
            with self.assertRaisesRegex(ValueError, 'Incomplete memory'):
                read_memory(directory, log, rows)
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, [
                {'stable_decode': True, 'fully_in_inference': True, 'graph_kib': 1,
                 'total_pss_kib': 0, 'start_epoch_ms': 1},
                {'stable_decode': True, 'fully_in_inference': True, 'graph_kib': 1,
                 'total_pss_kib': 0, 'start_epoch_ms': 2},
            ])
        failed = [dict(row, status=1) for row in rows]
        with self.assertRaises(ValueError):
            validate_rows(failed, count=2)

    def test_ten_runs_p90_and_count_validation(self):
        rows = [dict(run=i, status=0, output_callbacks=128, input_tokens=1024,
                     eog_tokens=0, ttft_ms=i, decode_ms=i, total_ms=i*2, decode_tps=i)
                for i in range(1, 11)]
        validate_rows(rows, backend="llama", count=10)
        with self.assertRaises(ValueError):
            validate_rows(rows[:5], backend="llama", count=10)
        memory = [dict(stable_decode=True, fully_in_inference=True,
                       graph_kib=10, total_pss_kib=20, start_epoch_ms=i) for i in range(1, 6)]
        timing, _ = summarize(rows, memory)
        self.assertEqual(timing['decode_ms']['p90'], 9)

    def test_optional_stage_timings(self):
        self.assertIsNone(initialization('BUILD ms=123'))
        self.assertEqual(initialization('INIT {"model_init_ms": 123}')['samples'], 1)
        for log in ['INIT {"model_init_ms": -1}', 'INIT {"model_init_ms": true}',
                    'INIT {"model_init_ms": 1}\nINIT {"model_init_ms": 2}']:
            with self.assertRaises(ValueError):
                initialization(log)
        rows = [dict(prefill_ms=i, ttft_ms=i+1, decode_ms=2, total_ms=i+3, decode_tps=10)
                for i in range(1, 11)]
        memory = [dict(stable_decode=True, fully_in_inference=True, graph_kib=1,
                       total_pss_kib=2, start_epoch_ms=i) for i in range(1, 6)]
        self.assertEqual(summarize(rows, memory)[0]['prefill_ms']['p90'], 9)
        rows[0]['prefill_ms'] = 100
        with self.assertRaises(ValueError):
            summarize(rows, memory)
        rows[0].pop('prefill_ms')
        with self.assertRaises(ValueError):
            summarize(rows, memory)

    def test_requires_device_clock_alignment(self):
        with self.assertRaisesRegex(ValueError, "clock alignment"):
            read_memory(Path("."), "", [])


if __name__ == "__main__":
    unittest.main()

class BaselinePssTests(unittest.TestCase):
    def samples(self):
        values = [100, 102, 98, 200, 210, 220, 210, 210]
        return [dict(stable_decode=i>=3, fully_in_inference=i>=3 and i < 8,
                     graph_kib=0 if i<3 else 50, total_pss_kib=v,
                     start_epoch_ms=i*1000, baseline_sample=i<3, pid=12,
                     baseline_scope='before_model_create')
                for i,v in enumerate(values)]

    def test_subtracts_median_and_preserves_raw(self):
        _, stats=summarize([dict(ttft_ms=1,decode_ms=1,total_ms=2,decode_tps=1)],self.samples())
        self.assertEqual(stats['baseline_pss_kib']['median'],100)
        self.assertEqual(stats['total_pss_kib']['stable_median'],210)
        self.assertEqual(stats['net_pss_kib']['stable_median'],110)
        self.assertEqual(stats['net_pss_kib']['sampled_peak'],120)

    def test_requires_enough_baseline_samples(self):
        samples=self.samples();samples[0]['baseline_sample']=False
        with self.assertRaisesRegex(ValueError,'three complete'):
            summarize([dict(ttft_ms=1,decode_ms=1,total_ms=2,decode_tps=1)],samples)

    def test_rejects_negative_net_values(self):
        samples=self.samples()
        for s in samples[3:]:s['total_pss_kib']=90
        with self.assertRaisesRegex(ValueError,'Negative'):
            summarize([dict(ttft_ms=1,decode_ms=1,total_ms=2,decode_tps=1)],samples)

    def test_baseline_scope_describes_model_create(self):
        _, stats=summarize([dict(ttft_ms=1,decode_ms=1,total_ms=2,decode_tps=1)],self.samples())
        self.assertIn('MSLLMCreateModel', stats['baseline_pss_kib']['scope'])
        self.assertNotIn('dlopen', stats['baseline_pss_kib']['scope'])

    def test_reads_before_model_create_baseline_from_log(self):
        wall = 1700000000000.0
        log = (
            f"WALL_MS {wall} MONOTONIC_MS 0\n"
            "MEMORY_BASELINE scope=before_model_create pid=42\n"
            "PHASE baseline_start monotonic_ms=0\n"
            "PHASE baseline_end monotonic_ms=20000\n"
            "PHASE inference run=1 monotonic_ms=21000\n"
            "PHASE end run=1 monotonic_ms=22000\n"
            "PHASE inference run=2 monotonic_ms=23000\n"
            "PHASE end run=2 monotonic_ms=25000\n"
        )
        rows = [dict(run=1, ttft_ms=100), dict(run=2, ttft_ms=200)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # three baseline samples inside (start+2s, end] = (2000, 20000] wall-aligned
            for i, (start, total) in enumerate([(3000, 100), (8000, 102), (15000, 98)]):
                (root / f'memory-{i:04d}.txt').write_text(
                    f"PID 42\n{int((wall+start)*1e6)}\n  Total  {total}\n{int((wall+start+10)*1e6)}\n")
            # one stable decode sample in run 2 decode window: start>=23000+200 and end<=25000
            (root / 'memory-0003.txt').write_text(
                f"PID 42\n{int((wall+23250)*1e6)}\n  Graph  50\n  Total  210\n{int((wall+23260)*1e6)}\n")
            memory = read_memory(root, log, rows)
            self.assertTrue(any(s.get('baseline_sample') for s in memory))
            self.assertEqual(sum(1 for s in memory if s.get('baseline_sample')), 3)

    def write_log(self, root, scope):
        wall = 1700000000000.0
        log = (f"WALL_MS {wall} MONOTONIC_MS 0\n"
               f"MEMORY_BASELINE scope={scope} pid=42\n"
               "PHASE baseline_start monotonic_ms=0\nPHASE baseline_end monotonic_ms=20000\n"
               "PHASE inference run=1 monotonic_ms=21000\nPHASE end run=1 monotonic_ms=22000\n"
               "PHASE inference run=2 monotonic_ms=23000\nPHASE end run=2 monotonic_ms=25000\n")
        for i, (start, total) in enumerate([(3000, 100), (8000, 102), (15000, 98)]):
            (root / f'memory-{i:04d}.txt').write_text(
                f"PID 42\n{int((wall+start)*1e6)}\n  Total  {total}\n{int((wall+start+10)*1e6)}\n")
        for index, start in enumerate((21100, 21200, 21300, 21400), start=3):
            (root / f'memory-{index:04d}.txt').write_text(
                f"PID 42\n{int((wall+start)*1e6)}\n  Graph  50\n  Total  200\n{int((wall+start+10)*1e6)}\n")
        (root / 'memory-0007.txt').write_text(
            f"PID 42\n{int((wall+23250)*1e6)}\n  Graph  50\n  Total  210\n{int((wall+23260)*1e6)}\n")
        return log

    def stats_for(self, scope):
        rows = [dict(run=1, ttft_ms=100, decode_ms=1, total_ms=2, decode_tps=1),
                dict(run=2, ttft_ms=200, decode_ms=1, total_ms=2, decode_tps=1)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            return summarize(rows, read_memory(root, self.write_log(root, scope), rows))[1]

    def test_methods_are_versioned_per_scope(self):
        new = self.stats_for('before_model_create')
        old = self.stats_for('before_runtime_load')
        self.assertEqual(new['ram_method'], 'pre-model-create-pss-v1')
        # Legacy logs keep their baseline under the old method id.
        self.assertEqual(old['ram_method'], 'pre-runtime-pss-v1')
        self.assertEqual(old['net_pss_kib']['stable_median'], 110)
        self.assertIn('dlopen', old['baseline_pss_kib']['scope'])

    def test_declared_baseline_is_enforced_without_marker(self):
        from recipe_ci.results import require_declared_baseline
        lock = {'ram_baseline': 'pre-model-create-pss-v1', 'environment': {'artifacts': {}}}
        with self.assertRaisesRegex(Exception, 'missing from probe log'):
            require_declared_baseline(lock, {})
        with self.assertRaisesRegex(Exception, 'method mismatch'):
            require_declared_baseline(lock, {'net_pss_kib': {}, 'ram_method': 'pre-runtime-pss-v1'})
        require_declared_baseline(lock, self.stats_for('before_model_create'))
        legacy = {'environment': {'artifacts': {'runtime_so': {}}}}
        with self.assertRaisesRegex(Exception, 'missing from probe log'):
            require_declared_baseline(legacy, {})
        require_declared_baseline({'environment': {'artifacts': {}}}, {})

    def rows(self):
        return [dict(ttft_ms=1, decode_ms=1, total_ms=2, decode_tps=1)]

    def floor_memory(self, floor, stable_total=500000):
        samples = [dict(stable_decode=False, fully_in_inference=False, graph_kib=0,
                        total_pss_kib=value, start_epoch_ms=i * 1000, baseline_sample=True,
                        pid=12, baseline_scope='before_model_create')
                   for i, value in enumerate(floor)]
        for extra in range(1, 6):
            samples.append(dict(stable_decode=True, fully_in_inference=True, graph_kib=50,
                                total_pss_kib=stable_total, start_epoch_ms=(len(floor) + extra) * 1000,
                                baseline_sample=False, pid=12, baseline_scope='before_model_create'))
        return samples

    def test_complete_but_unstable_baseline_warns_and_keeps_samples(self):
        # Published totals from the 2026-11-19 report. Not a hidumper reparse.
        floor = [76680, 85528, 89836, 89838, 89902]
        with self.assertWarnsRegex(UserWarning, 'PSS baseline is unstable'):
            _, stats = summarize(self.rows(), self.floor_memory(floor, stable_total=500000))
        warning = stats['quality']['warnings'][0]
        self.assertEqual(warning['code'], 'pss_baseline_unstable')
        self.assertEqual(warning['net_pss_kib'], 'not_calculated')
        self.assertEqual(warning['observed_method'], 'pre-model-create-pss-v1')
        self.assertEqual(warning['sample_kib'], floor)
        self.assertEqual(warning['samples'], 5)
        self.assertEqual(warning['range_kib'], max(floor) - min(floor))
        limit = max(2048, stats['baseline_pss_kib']['median'] * .1)
        self.assertEqual(warning['stability_limit_kib'], limit)
        self.assertGreater(warning['range_kib'], limit)
        self.assertEqual(stats['baseline_pss_kib']['median'], 89836)
        self.assertEqual(stats['baseline_pss_kib']['min'], 76680)
        self.assertEqual(stats['baseline_pss_kib']['max'], 89902)
        self.assertEqual(stats['baseline_pss_kib']['samples'], 5)
        self.assertIs(stats['baseline_pss_kib']['accepted'], False)
        self.assertEqual(stats['total_pss_kib']['stable_median'], 500000)
        self.assertNotIn('net_pss_kib', stats)
        self.assertNotIn('ram_method', stats)
        self.assertNotIn(0, warning['sample_kib'])
        encoded = json.dumps(stats, allow_nan=False)
        self.assertEqual(json.loads(encoded)['quality']['warnings'][0]['net_pss_kib'], 'not_calculated')
        self.assertNotIn('"net_pss_kib": 0', encoded)
        self.assertNotIn('"net_pss_kib": {', encoded)

    def test_stable_baseline_adds_no_warning(self):
        import warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            _, stats = summarize(self.rows(), self.samples())
        self.assertFalse(any('unstable' in str(item.message) for item in caught))
        self.assertNotIn('quality', stats)
        self.assertNotIn('sample_kib', stats['baseline_pss_kib'])
        _, equal = summarize(self.rows(), self.floor_memory([28500, 30000, 31500]))
        self.assertNotIn('quality', equal)
        self.assertEqual(equal['baseline_pss_kib']['max'] - equal['baseline_pss_kib']['min'],
                         max(2048, equal['baseline_pss_kib']['median'] * .1))
        _, at_floor = summarize(self.rows(), self.floor_memory([100, 100, 2148]))
        self.assertNotIn('quality', at_floor)
        self.assertEqual(at_floor['baseline_pss_kib']['max'] - at_floor['baseline_pss_kib']['min'], 2048)

    def test_invalid_baseline_inputs_still_fail(self):
        short = self.floor_memory([100, 102, 98])
        short[0]['baseline_sample'] = False
        short[1]['baseline_sample'] = False
        with self.assertRaisesRegex(ValueError, 'three complete'):
            summarize(self.rows(), short)
        negative = self.floor_memory([76680, 85528, 89836, 89838, 89902], stable_total=100)
        with self.assertRaisesRegex(ValueError, 'Negative'):
            summarize(self.rows(), negative)
        missing = self.samples()
        del missing[0]['total_pss_kib']
        with self.assertRaises(KeyError):
            summarize(self.rows(), missing)
        non_finite = self.floor_memory([100, 102, float('nan')])
        with self.assertRaisesRegex(ValueError, 'not finite'):
            summarize(self.rows(), non_finite)
        idle = self.floor_memory([100, 102, 98])
        for sample in idle:
            sample['stable_decode'] = False
            sample['fully_in_inference'] = False
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(self.rows(), idle)
        bare = [dict(stable_decode=True, fully_in_inference=True, graph_kib=10,
                     total_pss_kib=20, start_epoch_ms=i) for i in range(1, 6)]
        _, stats = summarize(self.rows(), bare)
        self.assertNotIn('net_pss_kib', stats)
        self.assertNotIn('baseline_pss_kib', stats)
        self.assertNotIn('quality', stats)

    def test_unstable_quality_survives_public_result(self):
        from daily_ci.pipeline import public_result
        floor = [76680, 85528, 89836, 89838, 89902]
        with self.assertWarnsRegex(UserWarning, 'PSS baseline is unstable'):
            _, stats = summarize(self.rows(), self.floor_memory(floor))
        result = {'model': {'name': 'Qwen'}, 'spec': {'consecutive_runs': 10}, 'samples': [],
                  'memory': stats, 'framework': 'MSL-LLM NPU'}
        public = public_result(result, 'run', {}, 'c' * 40, 'device', None)
        raw = json.loads(json.dumps(public, allow_nan=False))
        self.assertEqual(raw['memory']['quality']['warnings'][0]['code'], 'pss_baseline_unstable')
        self.assertEqual(raw['memory']['quality']['warnings'][0]['sample_kib'], floor)
        self.assertIn('净 PSS 未计算', raw['protocol_note'])
        self.assertNotIn('RAM已扣除', raw['protocol_note'])
        self.assertNotIn('net_pss_kib', raw['memory'])
        self.assertNotIn('ram_method', raw['memory'])
        self.assertEqual(raw['memory']['total_pss_kib']['stable_median'], 500000)
        self.assertEqual(raw['memory']['baseline_pss_kib']['samples'], 5)
        stable = public_result({'model': {}, 'spec': {}, 'memory': summarize(self.rows(), self.samples())[1]},
                               'run', {}, 'c' * 40, 'device', None)
        self.assertIn('RAM已扣除同PID创建模型前的PSS中位数；原始总PSS保留。初始化包含模型创建。',
                      stable['protocol_note'])
        self.assertNotIn('quality', stable['memory'])

    def test_declared_baseline_exception_is_only_this_warning(self):
        from recipe_ci.results import require_declared_baseline
        floor = [76680, 85528, 89836, 89838, 89902]
        with self.assertWarnsRegex(UserWarning, 'PSS baseline is unstable'):
            _, stats = summarize(self.rows(), self.floor_memory(floor))
        lock = {'ram_baseline': 'pre-model-create-pss-v1'}
        require_declared_baseline(lock, stats)
        with self.assertRaisesRegex(Exception, 'missing from probe log'):
            require_declared_baseline(lock, {'baseline_pss_kib': {'median': 1}})
        forged = json.loads(json.dumps(stats))
        forged['net_pss_kib'] = {key: 0 for key in
                                 ('sampled_peak', 'inference_sampled_peak', 'stable_median', 'stable_min', 'stable_max')}
        with self.assertRaisesRegex(Exception, 'must not publish net PSS'):
            require_declared_baseline(lock, forged)
        mismatched = json.loads(json.dumps(stats))
        mismatched['quality']['warnings'][0]['observed_method'] = 'pre-runtime-pss-v1'
        with self.assertRaisesRegex(Exception, 'method mismatch'):
            require_declared_baseline(lock, mismatched)

class MemorySamplingRuleTests(unittest.TestCase):
    """2026-12-13 memory sampling rule and real 1.5B Q3_0 regression fixtures."""

    def test_real_15b_q30_fixture_falls_back_to_inference_samples(self):
        fixture = ROOT / 'tests/fixtures/qwen25-15b-msl-q30-kirin9020-20261212'
        rows = json.loads((fixture / 'samples.json').read_text())
        log = (fixture / 'inference.log').read_text()
        memory = read_memory(fixture, log, rows)
        self.assertEqual(len(memory), 16)
        inference = [sample for sample in memory if sample['fully_in_inference']]
        baseline = [sample for sample in memory if sample.get('baseline_sample')]
        self.assertEqual(len(inference), 10)
        self.assertEqual(len(baseline), 5)
        self.assertFalse(any(sample['stable_decode'] for sample in memory))
        _, stats = summarize(rows, memory)
        self.assertEqual(stats['stable_window_fallback'], 'inference_samples')
        self.assertEqual(stats['stable_samples'], 0)
        totals = [sample['total_pss_kib'] for sample in inference]
        graphs = [sample['graph_kib'] for sample in inference]
        for key, values in (('total_pss_kib', totals), ('graph_kib', graphs)):
            self.assertEqual(stats[key]['stable_median'], statistics.median(values))
            self.assertEqual(stats[key]['stable_min'], min(values))
            self.assertEqual(stats[key]['stable_max'], max(values))
            self.assertEqual(stats[key]['inference_sampled_peak'], max(values))
        baseline_median = statistics.median(sample['total_pss_kib'] for sample in baseline)
        self.assertEqual(stats['baseline_pss_kib']['median'], baseline_median)
        self.assertEqual(stats['net_pss_kib']['stable_median'],
                         statistics.median(totals) - baseline_median)

    def test_real_zero_pss_terminal_fixture_is_ignored(self):
        fixture = ROOT / 'tests/fixtures/qwen25-05b-msl-w4a16-kirin9020-zero-pss-2c7af0642eaf'
        rows = json.loads((fixture / 'samples.json').read_text())
        log = (fixture / 'inference.log').read_text()
        with self.assertWarnsRegex(UserWarning, 'Non-positive PSS Total'):
            memory = read_memory(fixture, log, rows)
        self.assertNotIn('memory-0014.txt', [sample['file'] for sample in memory])
        self.assertTrue(all(sample['total_pss_kib'] > 0 for sample in memory))
        _, stats = summarize(rows, memory)
        self.assertEqual(stats['samples'], len(memory))
        self.assertGreaterEqual(stats['stable_samples'], 1)
        self.assertNotIn('Non-positive PSS Total', json.dumps(stats))

    def test_read_memory_and_summarize_ignore_zero_and_exited_samples(self):
        wall = 1700000000000.0
        log = (
            f'WALL_MS {wall} MONOTONIC_MS 0\n'
            'MEMORY_BASELINE scope=before_model_create pid=42\n'
            'PHASE baseline_start monotonic_ms=0\n'
            'PHASE baseline_end monotonic_ms=20000\n'
            'PHASE inference run=1 monotonic_ms=21000\nPHASE end run=1 monotonic_ms=22000\n'
            'PHASE inference run=2 monotonic_ms=23000\nPHASE end run=2 monotonic_ms=25000\n'
        )
        rows = [
            {'run': 1, 'ttft_ms': 100, 'decode_ms': 1, 'total_ms': 2, 'decode_tps': 1},
            {'run': 2, 'ttft_ms': 200, 'decode_ms': 1, 'total_ms': 2, 'decode_tps': 1},
        ]

        def complete_sample(start, total, graph=50):
            return (f'PID 42\n{int((wall + start) * 1e6)}\n  Graph  {graph}\n'
                    f'  Total  {total}\n{int((wall + start + 10) * 1e6)}\n')

        def zero_sample(start, *, graph=True):
            body = f'PID 42\n{int((wall + start) * 1e6)}\n'
            if graph:
                body += '  Graph  0\n'
            return body + f'  Total  0\n{int((wall + start + 10) * 1e6)}\n'

        def exited_sample(start):
            return (f'PID 42\n{int((wall + start) * 1e6)}\nhidumper: No such process: 42\n'
                    f'{int((wall + start + 10) * 1e6)}\n')

        files = {
            'memory-0000.txt': complete_sample(3000, 100, graph=0),
            'memory-0001.txt': complete_sample(8000, 102, graph=0),
            'memory-0002.txt': complete_sample(15000, 98, graph=0),
            'memory-0003.txt': zero_sample(5000, graph=False),
            'memory-0004.txt': complete_sample(23250, 200),
            'memory-0005.txt': complete_sample(23500, 210),
            'memory-0006.txt': complete_sample(23600, 220),
            'memory-0007.txt': complete_sample(23700, 230),
            'memory-0008.txt': complete_sample(23800, 240),
            'memory-0009.txt': zero_sample(24000),
            'memory-0010.txt': exited_sample(23300),
            'memory-0011.txt': exited_sample(25100),
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name, text in files.items():
                (directory / name).write_text(text)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                memory = read_memory(directory, log, rows)
            messages = [str(item.message) for item in caught]
            self.assertEqual(sum('Non-positive PSS Total' in message for message in messages), 2)
            self.assertEqual(sum('excluded terminal sample' in message for message in messages), 2)
        self.assertEqual(len(memory), 8)
        self.assertEqual(sum(1 for sample in memory if sample['fully_in_inference']), 5)
        self.assertTrue(all(sample['total_pss_kib'] > 0 for sample in memory))
        _, stats = summarize(rows, memory)
        self.assertEqual(stats['samples'], 8)
        self.assertEqual(stats['stable_samples'], 5)
        self.assertEqual(stats['total_pss_kib']['sampled_peak'], 240)
        self.assertEqual(stats['total_pss_kib']['inference_sampled_peak'], 240)
        self.assertEqual(stats['total_pss_kib']['stable_median'], 220)
        self.assertEqual(stats['net_pss_kib']['stable_median'], 120)
        self.assertNotIn('stable_window_fallback', stats)
        # summarize also ignores zero Total PSS samples passed directly.
        polluted = [dict(memory[0], total_pss_kib=0),
                    dict(memory[-1], total_pss_kib=0)] + memory
        _, filtered = summarize(rows, polluted)
        self.assertEqual(filtered['samples'], 8)
        self.assertEqual(filtered['stable_samples'], 5)
        self.assertEqual(filtered['total_pss_kib']['stable_median'], 220)

    def test_requires_five_valid_inference_samples_and_not_baseline(self):
        rows = [{'ttft_ms': 1, 'decode_ms': 1, 'total_ms': 2, 'decode_tps': 1}]

        def samples(inference_count, baseline_count=0):
            result = [dict(stable_decode=False, fully_in_inference=False, graph_kib=0,
                           total_pss_kib=100 + i, start_epoch_ms=i * 1000,
                           baseline_sample=True, pid=7, baseline_scope='before_model_create')
                      for i in range(baseline_count)]
            inference = [dict(stable_decode=True, fully_in_inference=True, graph_kib=50,
                              total_pss_kib=200 + i, start_epoch_ms=(10 + i) * 1000)
                         for i in range(inference_count)]
            if baseline_count:
                for sample in inference:
                    sample.update(baseline_sample=False, pid=7,
                                  baseline_scope='before_model_create')
            result.extend(inference)
            return result

        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, samples(4))
        _, five = summarize(rows, samples(5))
        self.assertNotIn('stable_window_fallback', five)
        no_stable = samples(5)
        for sample in no_stable:
            sample['stable_decode'] = False
        _, fallback = summarize(rows, no_stable)
        self.assertEqual(fallback['stable_window_fallback'], 'inference_samples')
        _, with_baseline = summarize(rows, samples(5, baseline_count=5))
        self.assertEqual(with_baseline['samples'], 10)
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, samples(4, baseline_count=8))
        # Even if baseline rows were mislabeled as in-inference, they do not count.
        mislabeled = samples(4, baseline_count=5)
        for sample in mislabeled[:5]:
            sample['fully_in_inference'] = True
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, mislabeled)
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, [])
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, samples(1))
        zeroed = samples(5)
        for sample in zeroed[1:]:
            sample['total_pss_kib'] = 0
        with self.assertRaisesRegex(ValueError, 'Insufficient memory samples'):
            summarize(rows, zeroed)

    def test_stable_window_samples_keep_existing_behavior_without_fallback_marker(self):
        rows = [{'ttft_ms': 1, 'decode_ms': 1, 'total_ms': 2, 'decode_tps': 1}]
        memory = [
            dict(stable_decode=True, fully_in_inference=True, graph_kib=50,
                 total_pss_kib=500, start_epoch_ms=1000),
            dict(stable_decode=False, fully_in_inference=True, graph_kib=40,
                 total_pss_kib=100, start_epoch_ms=2000),
            dict(stable_decode=True, fully_in_inference=True, graph_kib=60,
                 total_pss_kib=520, start_epoch_ms=3000),
            dict(stable_decode=False, fully_in_inference=True, graph_kib=30,
                 total_pss_kib=110, start_epoch_ms=4000),
            dict(stable_decode=False, fully_in_inference=True, graph_kib=20,
                 total_pss_kib=120, start_epoch_ms=5000),
        ]
        _, stats = summarize(rows, memory)
        self.assertNotIn('stable_window_fallback', stats)
        self.assertEqual(stats['stable_samples'], 2)
        self.assertEqual(stats['total_pss_kib']['stable_median'], 510)
        self.assertEqual(stats['total_pss_kib']['stable_min'], 500)
        self.assertEqual(stats['total_pss_kib']['stable_max'], 520)
        self.assertEqual(stats['total_pss_kib']['sampled_peak'], 520)
        self.assertEqual(stats['total_pss_kib']['inference_sampled_peak'], 520)
        self.assertEqual(stats['graph_kib']['stable_median'], 55)
