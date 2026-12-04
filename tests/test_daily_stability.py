"""Regressions from the 2026-12-04 daily failures."""
import hashlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from daily_ci.safe_transport import SafeSession
from recipe_ci.execution import DeviceBusyError, device_lease
from recipe_ci.sha256sum_deploy import ensure_sha256sum


class DailyStabilityTests(unittest.TestCase):
    def test_sha_tool_readback_through_real_safe_session(self):
        payload = b'verified tool'
        digest = hashlib.sha256(payload).hexdigest()
        session = SafeSession('127.0.0.1:2000', 19147, None, None)
        def pull(port, name, destination, **kwargs):
            self.assertEqual(name, 'sha256sum')
            Path(destination).write_bytes(payload)
            return {'identity': False, 'bytes': len(payload)}
        with tempfile.TemporaryDirectory() as tmp, \
                patch('daily_ci.safe_transport.pull_file', side_effect=pull), \
                patch('recipe_ci.sha256sum_deploy.OFFICIAL_SHA256SUM_SHA256', digest), \
                patch.object(session, 'push_host') as push:
            self.assertEqual(ensure_sha256sum({'output_root': tmp}, transport=session), digest)
            push.assert_not_called()

    def test_safe_pull_supports_cli_paths_and_plain_log_names(self):
        session = SafeSession('127.0.0.1:2000', 19147, None, None)
        for path in ('@/sha256sum', '@/bin/sha256sum', 'sha256sum'):
            with self.subTest(path=path), patch('daily_ci.safe_transport.pull_file',
                    return_value={'identity': False, 'bytes': 12}) as pull:
                self.assertEqual(session.invoke(['pull', path, '/tmp/result'], 60).returncode, 0)
                self.assertEqual(pull.call_args.args[1], 'sha256sum')

    def test_unsafe_sandbox_paths_never_reach_socket(self):
        session = SafeSession('127.0.0.1:2000', 19147, None, None)
        for path in ('@/../secret', '@/bin/../secret', '@/subdir/file', '@/'):
            with self.subTest(path=path), patch('daily_ci.safe_transport.pull_file') as pull:
                self.assertNotEqual(session.invoke(['pull', path, '/tmp/result'], 60).returncode, 0)
                pull.assert_not_called()

    def test_waiting_lease_acquires_after_owner_releases(self):
        acquired = threading.Event()
        errors = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def waiter():
                try:
                    with device_lease(root, 'phone', wait_seconds=2):
                        acquired.set()
                except Exception as error:
                    errors.append(error)
            with device_lease(root, 'phone'):
                thread = threading.Thread(target=waiter)
                thread.start()
                self.assertFalse(acquired.wait(.05))
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertTrue(acquired.is_set())

    def test_wait_timeout_preserves_owner_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with device_lease(root, 'phone'):
                with self.assertRaises(DeviceBusyError):
                    with device_lease(root, 'phone', wait_seconds=.02):
                        self.fail('must not acquire')
                with self.assertRaises(DeviceBusyError):
                    with device_lease(root, 'phone'):
                        self.fail('owner must still hold lock')

    def test_invalid_wait_budget_fails_before_acquisition(self):
        with tempfile.TemporaryDirectory() as tmp:
            for budget in (-1, float('nan'), float('inf'), 1801, True, '300'):
                with self.subTest(budget=budget), self.assertRaises(ValueError):
                    with device_lease(Path(tmp), 'phone', wait_seconds=budget):
                        pass
