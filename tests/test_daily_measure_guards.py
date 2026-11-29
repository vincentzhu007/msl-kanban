"""Guards for safe version alignment and container NDK resolution in MEASURE."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from daily_ci.safe_transport import SafeSession, SafeTransportError
from recipe_ci.binrunner_compat import read_cli_version_from_wheel, require_cli_hap_aligned
from recipe_ci.planner import resolve
from recipe_ci.recipe import load
from recipe_ci.sha256sum_deploy import (
    OFFICIAL_SHA256SUM_SHA256,
    compile_official_sha256sum,
    resolve_native,
)


def write_wheel_tree(root, version="1.5.0"):
    root = Path(root)
    (root / "binrunner").mkdir(parents=True)
    (root / "binrunner" / "__init__.py").write_text("")
    dist = root / ("binrunner-%s.dist-info" % version)
    dist.mkdir()
    (dist / "METADATA").write_text("Name: binrunner\nVersion: %s\n\nwheel install tree\n" % version)
    return root


def write_native_tree(root):
    root = Path(root)
    clang = root / "llvm" / "bin" / "clang++"
    clang.parent.mkdir(parents=True)
    clang.write_text("#!/bin/sh\n")
    clang.chmod(0o755)
    (root / "sysroot").mkdir()
    return root


class RecordingTransport:
    def __init__(self, hap="1.5.0", hap_error=None):
        self.hap = hap
        self.hap_error = hap_error
        self.invocations = []
        self.hap_queries = 0

    def hap_version(self):
        self.hap_queries += 1
        if self.hap_error is not None:
            raise self.hap_error
        return self.hap

    def invoke(self, args, timeout):
        self.invocations.append(list(args))
        raise AssertionError("invoke should not be used for version alignment: %r" % (args,))


class SafeVersionGuardTests(unittest.TestCase):
    def test_safe_path_reads_wheel_and_hap_without_invoke_or_cli(self):
        transport = RecordingTransport("1.5.0")
        with tempfile.TemporaryDirectory() as tmp:
            wheel = write_wheel_tree(Path(tmp) / "binrunner-1.5.0", "1.5.0")
            with mock.patch("recipe_ci.binrunner_compat.subprocess.run") as run:
                cli, hap = require_cli_hap_aligned(str(wheel), "127.0.0.1:2000", "19147", transport)
        self.assertEqual((cli, hap), ("1.5.0", "1.5.0"))
        self.assertEqual(transport.hap_queries, 1)
        self.assertEqual(transport.invocations, [])
        run.assert_not_called()

    def test_safe_path_does_not_fall_back_to_python_binrunner(self):
        transport = RecordingTransport()
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "not-a-wheel"
            empty.mkdir()
            with mock.patch("recipe_ci.binrunner_compat.subprocess.run") as run:
                with self.assertRaises(RuntimeError) as caught:
                    require_cli_hap_aligned(str(empty), "127.0.0.1:2000", "19147", transport)
        self.assertIn("wheel install tree", str(caught.exception))
        self.assertIn("refusing official binrunner CLI", str(caught.exception))
        self.assertEqual(transport.invocations, [])
        run.assert_not_called()

    def test_invoke_version_still_rejected_and_argv_is_recorded(self):
        recorded = []

        def hdc(serial, args, timeout):
            recorded.append(list(args))
            raise AssertionError("hdc should not run for a rejected invoke: %r" % (args,))

        with tempfile.TemporaryDirectory() as tmp:
            session = SafeSession("127.0.0.1:2000", 19147, hdc, tmp)
            with self.assertRaises(SafeTransportError) as caught:
                session.invoke(["version"], timeout=30)
            message = str(caught.exception)
            self.assertIn("safe session only runs or pulls", message)
            self.assertIn("version", message)
            self.assertIn("argv=", message)
            payload = (Path(tmp) / "safe-io" / "invoke-rejected.json").read_text()
            record = json.loads(payload.splitlines()[0])
            self.assertEqual(record["argv"], ["version"])
        self.assertEqual(recorded, [])

    def test_hap_version_uses_bm_dump_and_not_official_cli(self):
        def hdc(serial, args, timeout):
            self.assertEqual(args, ["shell", "bm dump -n com.example.binrunner"])
            body = '{"versionName": "1.5.0", "bundleName": "com.example.binrunner"}\n'
            return subprocess.CompletedProcess(args, 0, body, "")

        session = SafeSession("127.0.0.1:2000", 19147, hdc, None)
        self.assertEqual(session.hap_version(), "1.5.0")
        with mock.patch("recipe_ci.binrunner_compat.subprocess.run") as run:
            wheel = None
            with tempfile.TemporaryDirectory() as tmp:
                wheel = write_wheel_tree(Path(tmp) / "binrunner-1.5.0")
                cli, hap = require_cli_hap_aligned(str(wheel), "127.0.0.1:2000", "19147", session)
            self.assertEqual((cli, hap), ("1.5.0", "1.5.0"))
            run.assert_not_called()

    def test_mismatch_still_fails_closed(self):
        transport = RecordingTransport("1.4.1")
        with tempfile.TemporaryDirectory() as tmp:
            wheel = write_wheel_tree(Path(tmp) / "binrunner-1.5.0", "1.5.0")
            with self.assertRaises(RuntimeError) as caught:
                require_cli_hap_aligned(str(wheel), "127.0.0.1:2000", "19147", transport)
        self.assertIn("mismatch", str(caught.exception))
        self.assertEqual(transport.invocations, [])

    def test_wheel_reader_does_not_use_git_or_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            wheel = write_wheel_tree(Path(tmp) / "binrunner-1.5.0", "1.5.0")
            self.assertEqual(read_cli_version_from_wheel(wheel), "1.5.0")


class NativeResolveTests(unittest.TestCase):
    def test_container_native_used_when_env_and_default_are_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            container = write_native_tree(Path(tmp) / "assets-native")
            missing = Path(tmp) / "missing-host-native"
            env = os.environ.copy()
            env.pop("NATIVE", None)
            with mock.patch("recipe_ci.sha256sum_deploy.CONTAINER_NATIVE", str(container)), \
                 mock.patch("recipe_ci.sha256sum_deploy.DEFAULT_NATIVE", str(missing)), \
                 mock.patch.dict(os.environ, env, clear=True):
                resolved = resolve_native()
                self.assertEqual(resolved, Path(container))
                output = Path(tmp) / "sha256sum"
                with mock.patch("recipe_ci.sha256sum_deploy.subprocess.run") as run, \
                     mock.patch("recipe_ci.sha256sum_deploy.sha256_file",
                                return_value=OFFICIAL_SHA256SUM_SHA256):
                    def fake_compile(command, **_kwargs):
                        Path(command[-1]).write_bytes(b"compiled")
                        return mock.Mock(returncode=0, stdout="", stderr="")
                    run.side_effect = fake_compile
                    digest = compile_official_sha256sum(output)
                self.assertEqual(digest, OFFICIAL_SHA256SUM_SHA256)
                clang = run.call_args[0][0][0]
                self.assertEqual(Path(clang), container / "llvm" / "bin" / "clang++")
                self.assertTrue(str(run.call_args[0][0][2]).startswith("--sysroot=" + str(container / "sysroot")))

    def test_env_native_wins_over_container_and_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen = write_native_tree(Path(tmp) / "from-config")
            container = write_native_tree(Path(tmp) / "assets-native")
            host = write_native_tree(Path(tmp) / "host-default")
            environ = os.environ.copy()
            environ.pop("NATIVE", None)
            with mock.patch("recipe_ci.sha256sum_deploy.CONTAINER_NATIVE", str(container)), \
                 mock.patch("recipe_ci.sha256sum_deploy.DEFAULT_NATIVE", str(host)), \
                 mock.patch.dict(os.environ, environ, clear=True):
                resolved = resolve_native(env={"native": str(chosen)})
            self.assertEqual(resolved, Path(chosen))

    def test_error_lists_every_checked_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_container = Path(tmp) / "assets-native"
            missing_host = Path(tmp) / "host-default"
            env = os.environ.copy()
            env.pop("NATIVE", None)
            with mock.patch("recipe_ci.sha256sum_deploy.CONTAINER_NATIVE", str(missing_container)), \
                 mock.patch("recipe_ci.sha256sum_deploy.DEFAULT_NATIVE", str(missing_host)), \
                 mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(RuntimeError) as caught:
                    resolve_native()
            message = str(caught.exception)
            self.assertIn("checked paths", message)
            self.assertIn(str(missing_container), message)
            self.assertIn(str(missing_host), message)

    def test_planner_accepts_optional_native(self):
        recipe = load(ROOT / "recipes/qwen3-4b-msl-s16s4-kirin9030.json")
        env = json.loads((ROOT / "config/dog-kirin9030.example.json").read_text())
        env["native"] = "/assets/native"
        lock = resolve(recipe, env, verify_files=False)
        self.assertEqual(lock["environment"]["native"], "/assets/native")


if __name__ == "__main__":
    unittest.main()
