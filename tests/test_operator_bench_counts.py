from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from operator_bench import import_results, read, write


class OperatorCountsTests(unittest.TestCase):
    def test_public_daily_requires_a_packaged_platform_and_local_history_remains_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daily = {'release_date': '2026-12-06', 'commit': 'b' * 40, 'platform_status': {'chipB': 'missing'}}
            write(root / 'catalog.json', dict(schema_version=1, scope='model-daily', latest_daily=daily,
                                              platforms={'chipA': 'A', 'chipB': 'B'}, operators={'Matmul': {}}))
            bindings = [{'operator': name, 'cases': {'chipB': ['model']}} for name in ('Matmul', 'Hidden')]
            write(root / 'models.json', {'models': [{'stages': [{'steps': [{'operators': bindings}]}]}]})
            case = dict(id='model', label='model', group='ViT', spec={'M': 32},
                        runs=[dict(round=1, warmup=3, hot=[['01:23:45', 12, None]])])
            result = dict(schema_version=1, id='archived', operator='Matmul', platform='chipB', date='2026-12-08',
                          commit='a' * 40, statistic='hot-samples-median', device='B', system='1',
                          protocol='test', mode='normal', cases=[case])
            with self.assertRaises(ValueError):
                import_results([(result, root)], root)
            with self.assertRaises(ValueError):
                import_results([(result, root)], root, history=True)
            release = dict(release_date=result['date'], commit=result['commit'], archive_sha256='1' * 64,
                           run_sha256='2' * 64, archive_url='https://repo.mindspore.cn/daily/', packaged_platforms=['chipA'])
            with self.assertRaises(ValueError):
                import_results([({**result, 'daily': release}, root)], root)
            release['packaged_platforms'].append('chipB')
            public = {**result, 'id': 'packaged', 'daily': release}
            import_results([(public, root)], root)
            catalog = read(root / 'catalog.json')
            self.assertEqual(catalog['counts']['Matmul']['chipB']['records'], 1)
            self.assertEqual(read(root / catalog['operators']['Matmul']['chipB'][0]), public)

            catalog['scope'] = 'model-local'
            write(root / 'catalog.json', catalog)
            for change in ({'operator': 'Hidden'}, {'cases': [{**case, 'id': 'unbound'}]}, {'daily': daily}):
                with self.assertRaises(ValueError):
                    import_results([({**result, **change}, root)], root, history=True)
            import_results([(result, root)], root, history=True)
            catalog = read(root / 'catalog.json')
            self.assertEqual(catalog['latest_daily']['commit'], release['commit'])
            self.assertEqual(catalog['counts']['Matmul']['chipB']['records'], 2)
            self.assertEqual(read(root / catalog['operators']['Matmul']['chipB'][-1]), result)

    def test_legacy_backfill_import_retry_and_reindex(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / 'catalog.json'
            historical = 'runs/Matmul/chip/first.json'
            unrelated = 'runs/Attention/chip/standalone.json'
            operators = {'Matmul': {'chip': [historical]}, 'Attention': {'chip': [unrelated]}}
            write(catalog_path, {'schema_version': 1, 'platforms': {'chip': 'Chip'}, 'operators': operators})
            write(root / historical, {
                'cases': [
                    {'id': 'small', 'runs': [
                        {'round': 1, 'warmup': 50, 'hot': [['01:23:45', 1, 2], ['01:23:45', None, 3]]},
                        {'round': 2, 'hot': [['01:23:46', 1, None]]}]},
                    {'id': 'unmeasured', 'runs': [{'hot': []}, {'hot': [['01:23:45', None, None]]}]},
                ],
                'simulations': [{'id': 'large', 'trace': {'cycles': 950}}],
            })
            write(root / unrelated, {'simulations': [{'id': 'sim'}]})

            new = dict(schema_version=1, id='second', operator='Matmul', platform='chip', date='2026-12-09',
                       commit='0' * 40, statistic='hot-samples-median', device='chip', system='1',
                       protocol='test', mode='normal', cases=[
                           dict(id=name, label=name, group='test', spec={'M': 1}, runs=[
                               dict(round=1, warmup=3, hot=[['01:23:45', 12, None]])])
                           for name in ('small', 'large')])
            import_results([(new, root)], root)
            updated = read(catalog_path)
            self.assertEqual(updated['operators']['Matmul']['chip'], [historical, 'runs/Matmul/chip/second.json'])
            self.assertEqual(updated['counts'], {
                'Matmul': {'chip': dict(specs=2, records=3, rounds=4, samples=5)},
                'Attention': {'chip': dict(specs=0, records=0, rounds=0, samples=0)},
            })
            import_results([(new, root)], root)
            self.assertEqual(read(catalog_path), updated)

            del updated['counts']
            write(catalog_path, updated)
            subprocess.run([sys.executable, str(SCRIPTS / 'operator_bench.py'), '--output', str(root), 'reindex'],
                           check=True)
            rebuilt = read(catalog_path)
            self.assertEqual(rebuilt['counts']['Matmul']['chip']['records'], 3)
            del rebuilt['counts']
            self.assertEqual(rebuilt, updated)
