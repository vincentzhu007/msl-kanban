import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from daily_ci.pipeline import daily_device, DeviceOfflineError
from recipe_ci.execution import DeviceBusyError, device_lease


class DeviceSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.device = {'serial': '127.0.0.1:2000', 'pool': 'Kirin9020', 'os_version': 'original'}
        self.env = {'device': self.device}
        listing = ('wrong USB Connected host\nnewPhone USB Connected host\n'
                   'other TCP Connected host\nmissing USB Offline host')
        self.enter_mock('subprocess.check_output', return_value=listing)
        self.probe = self.enter_mock('device_output', side_effect=self.output)

    def enter_mock(self, name, **kwargs):
        mock = patch('daily_ci.pipeline.' + name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def output(self, env, command):
        if command[-1] == 'const.product.model':
            return 'PLR-AL00' if env['device']['serial'] == 'newPhone' else 'SGT-AL00'
        if command[-1] == 'const.ohos.fullname':
            return 'OpenHarmony-device-version'
        if command[0] == 'bm':
            return 'com.example.binrunner:'
        return 'PID COMM'

    def select(self):
        return daily_device(self.root, self.env, 0, True)

    def test_matching_usb_holds_lease_and_records_actual_os(self):
        with self.select() as selected:
            self.assertEqual(selected, 'USB')
            self.assertEqual(self.device['serial'], 'newPhone')
            self.assertEqual(self.device['os_version'], 'OpenHarmony-device-version')
            with self.assertRaises(DeviceBusyError), device_lease(self.root, 'newPhone'):
                pass

    def test_busy_usb_and_wrong_model_use_configured_remote(self):
        with device_lease(self.root, 'newPhone'), self.select() as selected:
            self.assertEqual(selected, 'configured')
            self.assertEqual(self.device['serial'], '127.0.0.1:2000')
            self.assertEqual(self.device['os_version'], 'original')

    def test_disconnected_usb_falls_back_but_job_errors_propagate(self):
        self.probe.side_effect = DeviceOfflineError('disconnected')
        with self.select() as selected:
            self.assertEqual(selected, 'configured')
        self.probe.side_effect = self.output
        with self.assertRaises(DeviceOfflineError), self.select():
            raise DeviceOfflineError('worker lost after selection')
