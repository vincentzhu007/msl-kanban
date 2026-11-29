import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from daily_ci.pipeline import read_binrunner_identity


def write_wheel_tree(root, version, *, cli_version=None, metadata_name='binrunner'):
    package = root / 'binrunner'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    dist = root / ('binrunner-%s.dist-info' % version)
    dist.mkdir()
    (dist / 'METADATA').write_text('Name: %s\nVersion: %s\n\nwheel install tree\n' % (metadata_name, version))
    if cli_version is not None:
        (package / '__main__.py').write_text("print('BinRunner CLI %s')\n" % cli_version)
    return root


def write_git_tree(root, message='identity'):
    root.mkdir(parents=True, exist_ok=True)
    (root / 'README').write_text('git worktree\n')
    def git(*args):
        subprocess.run(
            ['git', '-c', 'user.name=zhuguodong', '-c', 'user.email=zhuguodong8@huawei.com', *args],
            cwd=root, check=True, capture_output=True, text=True)
    git('init')
    git('add', 'README')
    git('commit', '-m', message)
    commit = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    return commit


class BinRunnerIdentityTests(unittest.TestCase):
    def test_wheel_install_tree_uses_package_metadata_without_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_wheel_tree(Path(tmp) / 'binrunner-1.5.0', '1.5.0')
            self.assertFalse((root / '.git').exists())
            identity = read_binrunner_identity(root)
        self.assertEqual(identity['binrunner_version'], '1.5.0')
        self.assertNotIn('binrunner_commit', identity)

    def test_wheel_install_tree_prefers_cli_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_wheel_tree(Path(tmp) / 'binrunner-1.5.0', '1.4.9', cli_version='1.5.0')
            identity = read_binrunner_identity(root)
        self.assertEqual(identity['binrunner_version'], '1.5.0')
        self.assertNotIn('binrunner_commit', identity)

    def test_git_worktree_uses_rev_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'binrunner-1.4.1'
            commit = write_git_tree(root)
            identity = read_binrunner_identity(root)
        self.assertEqual(identity['binrunner_commit'], commit)
        self.assertNotIn('binrunner_version', identity)

    def test_git_worktree_records_version_and_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'binrunner-1.4.1'
            commit = write_git_tree(root)
            write_wheel_tree(root, '1.4.1')
            identity = read_binrunner_identity(root)
        self.assertEqual(identity['binrunner_commit'], commit)
        self.assertEqual(identity['binrunner_version'], '1.4.1')

    def test_parent_git_repo_is_not_used_for_wheel_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / 'repo'
            parent_commit = write_git_tree(parent)
            root = write_wheel_tree(parent / 'binrunner-1.5.0', '1.5.0')
            self.assertFalse((root / '.git').exists())
            identity = read_binrunner_identity(root)
        self.assertEqual(identity['binrunner_version'], '1.5.0')
        self.assertNotIn('binrunner_commit', identity)
        self.assertNotEqual(identity.get('binrunner_commit'), parent_commit)

    def test_missing_identity_raises_toolchain_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'empty'
            root.mkdir()
            with self.assertRaises(RuntimeError) as caught:
                read_binrunner_identity(root)
        message = str(caught.exception)
        self.assertIn('toolchain/version', message)
        self.assertNotIn('模型生成失败', message)
        self.assertNotIn('当日 master daily', message)


if __name__ == '__main__':
    unittest.main()
