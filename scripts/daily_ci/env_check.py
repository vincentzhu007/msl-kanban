"""Daily preflight under the selected device's lease, before creating forwards."""
import json
import re
import shutil
import subprocess
import time
import uuid

from recipe_ci.device_ready import awake_device


class EnvironmentCheckError(RuntimeError):
    """Only include diagnostics suitable for the public Daily status."""


def check_space(path, minimum, label):
    free = shutil.disk_usage(path).free
    if free < minimum:
        raise EnvironmentCheckError(
            f'{label}可用空间不足，剩余 {free / 2**30:.2f} GiB，需要 {minimum / 2**30:g} GiB。')


def dialog_controls(shell):
    path = f'/data/local/tmp/daily-usb-{uuid.uuid4().hex}.json'
    try:
        shell('uitest', 'dumpLayout', '-p', path)
        nodes = [json.loads(shell('cat', path))]
    finally:
        shell('rm', '-f', path)
    controls = {}
    while nodes:
        node = nodes.pop()
        nodes.extend(node.get('children') or [])
        attr = node.get('attributes', {})
        text = attr.get('text')
        if text in ('USB 连接方式', '传输文件', '仅充电', '确定'):
            controls.setdefault(text, []).append(attr.get('bounds', ''))
    return controls


def click_usb_control(shell, window, focus, label):
    controls = dialog_controls(shell)
    if any(len(controls.get(key, [])) != 1
           for key in ('USB 连接方式', '传输文件', '仅充电', '确定')):
        raise EnvironmentCheckError('系统弹窗无法确认为 USB 连接方式，请人工检查。')
    bounds = re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', controls[label][0])
    if not bounds or window() != focus:
        raise EnvironmentCheckError('USB 弹窗位置或焦点发生变化，已停止操作。')
    left, top, right, bottom = map(int, bounds.groups())
    if left >= right or top >= bottom:
        raise EnvironmentCheckError('USB 弹窗控件位置无效。')
    try:
        output = shell('uitest', 'uiInput', 'click', str((left + right) // 2), str((top + bottom) // 2))
        if output.lstrip().startswith('[Fail]'):
            raise EnvironmentCheckError('USB 弹窗操作失败，请检查设备连接。')
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        # A disconnected click is ambiguous. Verify the UI instead of replaying it.
        pass


def repair_usb_dialog(shell, window):
    focus = window()
    if not focus.startswith('SCBSysDialogDefault'):
        return
    # Selecting file transfer can immediately re-enumerate USB and drop HDC.
    for label in ('传输文件', '确定'):
        click_usb_control(shell, window, focus, label)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                current = window()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                continue
            if current:
                break
        else:
            raise EnvironmentCheckError('切换 USB 模式后未能重新连接原设备。')
        if not current.startswith('SCBSysDialogDefault'):
            print('ENV_CHECK: USB dialog cleared, HDC connected', flush=True)
            return
        if current != focus:
            break
    raise EnvironmentCheckError('切换 USB 模式后仍有系统弹窗，请人工检查。')


def env_check(task, settings, serial, selection):
    if settings:
        check_space(task, settings.get('minimum_free_bytes', 12 * 1024**3), '模型导出目录')
        extra = settings.get('export_environment') or {}
        if extra.get('tmpdir_minimum_free_bytes'):
            check_space('/tmp', extra['tmpdir_minimum_free_bytes'], '导出临时目录')
    with awake_device(serial, before_launch=repair_usb_dialog if selection == 'USB' else None):
        print('ENV_CHECK: BinRunner foreground verified', flush=True)
