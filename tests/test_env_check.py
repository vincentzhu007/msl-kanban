import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from daily_ci.env_check import EnvironmentCheckError, env_check, repair_usb_dialog


DIALOG = 'SCBSysDialogDefault1 0 3169 16'
APP = 'binrunner0 0 35262 233'


def dialog_shell(title='USB 连接方式'):
    nodes = [{'attributes': {'text': text, 'bounds': f'[100,{y}][300,{y + 40}]'}}
             for text, y in [(title, 100), ('传输文件', 200), ('仅充电', 300), ('确定', 400)]]
    return Mock(return_value=json.dumps({'children': nodes}))


class EnvCheckTests(unittest.TestCase):
    def test_no_dialog_leaves_usb_settings_alone(self):
        shell = Mock()
        repair_usb_dialog(shell, Mock(return_value=APP))
        shell.assert_not_called()

    @patch('daily_ci.env_check.time.monotonic', side_effect=[0, 21])
    def test_reconnect_timeout_stops_before_confirmation(self, clock):
        shell = dialog_shell()
        with self.assertRaisesRegex(EnvironmentCheckError, '重新连接'):
            repair_usb_dialog(shell, Mock(return_value=DIALOG))
        shell.assert_called_with('uitest', 'uiInput', 'click', '200', '220')

    @patch('daily_ci.env_check.time.sleep', return_value=None)
    def test_reconnect_without_clicking_underlying_app(self, sleep):
        shell = dialog_shell()
        repair_usb_dialog(shell, Mock(side_effect=[DIALOG, DIALOG, '', APP]))
        clicks = [c for c in shell.call_args_list if c.args[:3] == ('uitest', 'uiInput', 'click')]
        self.assertEqual(clicks, [call('uitest', 'uiInput', 'click', '200', '220')])

    @patch('daily_ci.env_check.time.sleep', return_value=None)
    def test_confirm_only_on_same_usb_dialog(self, sleep):
        shell = dialog_shell()
        repair_usb_dialog(shell, Mock(side_effect=[DIALOG] * 4 + [APP]))
        shell.assert_called_with('uitest', 'uiInput', 'click', '200', '420')

    def test_unknown_dialog_or_changed_focus_never_clicked(self):
        for shell in [dialog_shell('其他弹窗'), dialog_shell()]:
            with self.assertRaises(EnvironmentCheckError):
                repair_usb_dialog(shell, Mock(side_effect=[DIALOG, APP]))
            self.assertFalse(any('click' in c.args for c in shell.call_args_list))

    @patch('daily_ci.env_check.awake_device')
    @patch('daily_ci.env_check.shutil.disk_usage')
    def test_space_floors_before_device_changes(self, usage, awake):
        usage.return_value.free = 39 * 1024**3
        for settings in [{'minimum_free_bytes': 64 * 1024**3},
                         {'export_environment': {'tmpdir_minimum_free_bytes': 40 * 1024**3}}]:
            with self.assertRaisesRegex(EnvironmentCheckError, '39.00 GiB'):
                env_check(Path('.'), settings, 'device', 'USB')
        awake.assert_not_called()
