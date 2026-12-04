import hashlib
import json
import time
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from bench_common.runner import protocol_terminal_error, run_profile

FIXTURES = ROOT / "tests" / "fixtures" / "inference"
Q30_CCD2 = FIXTURES / "qwen25-15b-msl-q30-kirin9020-ccd2c1dafb90.inference.log"
Q30_6F9B = FIXTURES / "qwen25-15b-msl-q30-kirin9020-6f9b5cfa2604.inference.log"
W4A16 = FIXTURES / "qwen25-15b-msl-w4a16-kirin9020-349c56942dad.inference.log"

FIXTURE_SHA256 = {
    Q30_CCD2.name: "7b3ca507e7f6a93bf6049d54875299b82b2deb5e7b2afb335c3c0e37c3d967aa",
    Q30_6F9B.name: "5df292afcba3a57b16b8e40c83b850edccdf7a49f6171ef349329d3a31a66a17",
    W4A16.name: "9bdd73a5503a158f593abefc5ef2f07b52ccc2f28d652212c66807c5939a1099",
}

WORKLOAD = {
    "repetitions": 10,
    "input_tokens": 1024,
    "output_tokens": 128,
    "context_tokens": 2048,
}

EARLY_RE = (
    r"Inference ended early: run=1 output_callbacks=9 expected_output=128 finish_reason=1"
)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def base_profile(out, tmp, **extra):
    profile = dict(
        device="test", port="1", binrunner=tmp, output=str(out),
        binary="test", model="@/bin/model", log="result.log",
        process="worker", backend="msl", completion="DESTROY status=0",
        workload=dict(WORKLOAD), backend_options={},
    )
    profile.update(extra)
    return profile


def execute_with_log(out, log_text, worker="123 worker\n"):
    def execute(command, **kwargs):
        if command[0] == "hdc":
            result = worker if command[-1].startswith("ps ") else "memory sample\n"
        elif "pull" in command:
            (out / "inference.log").write_text(log_text)
            result = ""
        else:
            result = "WORKER_PID 123"
        return subprocess.CompletedProcess(command, 0, result, "")
    return execute


class FixtureIntegrityTests(unittest.TestCase):
    def test_fixtures_match_locked_hashes(self):
        for name, digest in FIXTURE_SHA256.items():
            path = FIXTURES / name
            self.assertTrue(path.is_file(), path)
            self.assertEqual(sha256(path), digest)


class ProtocolErrorTests(unittest.TestCase):
    def test_q30_early_stop_fixtures_are_protocol_failures(self):
        for path in (Q30_CCD2, Q30_6F9B):
            message = protocol_terminal_error(path.read_text(), WORKLOAD, "msl")
            self.assertRegex(message, EARLY_RE)

    def test_w4a16_success_fixture_is_not_a_protocol_failure(self):
        self.assertIsNone(protocol_terminal_error(W4A16.read_text(), WORKLOAD, "msl"))

    def test_abort_line_is_reported_with_exit_code(self):
        log = (
            "BUILD status=0 ms=1 rss_before_kib=1 rss_loaded_kib=1\n"
            "RESULT {\"run\":1,\"status\":0,\"finish_reason\":1,\"output_callbacks\":9}\n"
            "ABORT exit=6 count=9 expected_output=128 finish_reason=1 generate_status=0\n"
        )
        message = protocol_terminal_error(log, WORKLOAD, "msl")
        self.assertEqual(
            message,
            "Worker aborted before DESTROY: exit=6 count=9 expected_output=128 "
            "finish_reason=1 generate_status=0",
        )


class RunnerFailFastTests(unittest.TestCase):
    def test_q30_ccd2_fixture_fails_immediately(self):
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            with self.assertRaisesRegex(RuntimeError, EARLY_RE) as caught:
                with patch.object(sys, "argv", ["run"]), \
                        patch("bench_common.runner.subprocess.run",
                              side_effect=execute_with_log(out, Q30_CCD2.read_text())):
                    run_profile(base_profile(out, tmp),
                                ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            elapsed = time.monotonic() - started
            self.assertFalse((out / "samples.json").exists())
        self.assertNotIsInstance(caught.exception, TimeoutError)
        self.assertNotIn("did not complete within timeout", str(caught.exception))
        self.assertLess(elapsed, 2)

    def test_q30_6f9b_fixture_fails_immediately(self):
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            with self.assertRaisesRegex(RuntimeError, EARLY_RE) as caught:
                with patch.object(sys, "argv", ["run"]), \
                        patch("bench_common.runner.subprocess.run",
                              side_effect=execute_with_log(out, Q30_6F9B.read_text())):
                    run_profile(base_profile(out, tmp),
                                ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            elapsed = time.monotonic() - started
            self.assertFalse((out / "samples.json").exists())
        self.assertNotIsInstance(caught.exception, TimeoutError)
        self.assertNotIn("did not complete within timeout", str(caught.exception))
        self.assertLess(elapsed, 2)

    def test_abort_line_fails_immediately_without_waiting_for_timeout(self):
        log = (
            "SPEC {\"protocol_version\":1,\"context_tokens\":2048,\"input_tokens\":1024,"
            "\"output_tokens\":128,\"repetitions\":10,\"threads\":4,\"batch\":64,"
            "\"input_tokens_source\":\"recipe-verification-evidence\"}\n"
            "ABORT exit=6 count=9 expected_output=128 finish_reason=1 generate_status=0\n"
        )
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            with self.assertRaisesRegex(RuntimeError, r"Worker aborted before DESTROY: exit=6 count=9"):
                with patch.object(sys, "argv", ["run"]), \
                        patch("bench_common.runner.subprocess.run",
                              side_effect=execute_with_log(out, log)):
                    run_profile(base_profile(out, tmp),
                                ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2)

    def test_w4a16_success_fixture_still_completes(self):
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            with patch.object(sys, "argv", ["run"]), \
                    patch("bench_common.runner.subprocess.run",
                          side_effect=execute_with_log(out, W4A16.read_text())):
                run_profile(base_profile(out, tmp),
                            ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2)
            self.assertEqual(len(json.loads((out / "samples.json").read_text())), 10)
            self.assertTrue(list(out.glob("memory-*.txt")))

    def test_partial_valid_results_keep_polling_until_destroy(self):
        full = W4A16.read_text()
        lines = [line for line in full.splitlines() if not line.startswith("DESTROY ")]
        # Keep META/SPEC/BUILD plus the first five RESULT blocks only.
        kept = []
        results = 0
        for line in lines:
            if line.startswith("RESULT "):
                results += 1
                if results > 5:
                    break
            if results <= 5:
                kept.append(line)
        partial = "\n".join(kept) + "\n"
        pulls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"

            def execute(command, **kwargs):
                if command[0] == "hdc":
                    result = "123 worker\n" if command[-1].startswith("ps ") else "memory sample\n"
                elif "pull" in command:
                    pulls.append(1)
                    text = partial if len(pulls) == 1 else full
                    (out / "inference.log").write_text(text)
                    result = ""
                else:
                    result = "WORKER_PID 123"
                return subprocess.CompletedProcess(command, 0, result, "")

            with patch.object(sys, "argv", ["run"]), \
                    patch("bench_common.runner.subprocess.run", side_effect=execute):
                run_profile(base_profile(out, tmp),
                            ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            self.assertGreaterEqual(len(pulls), 2)
            self.assertEqual(len(json.loads((out / "samples.json").read_text())), 10)

    def test_worker_exit_without_destroy_fails_immediately(self):
        full = W4A16.read_text()
        incomplete = "\n".join(
            line for line in full.splitlines() if not line.startswith("DESTROY ")
        ) + "\n"
        ps_calls = {"n": 0}
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"

            def execute(command, **kwargs):
                if command[0] == "hdc":
                    if command[-1].startswith("ps "):
                        ps_calls["n"] += 1
                        result = "123 worker\n" if ps_calls["n"] <= 2 else ""
                    else:
                        result = "memory sample\n"
                elif "pull" in command:
                    (out / "inference.log").write_text(incomplete)
                    result = ""
                else:
                    result = "WORKER_PID 123"
                return subprocess.CompletedProcess(command, 0, result, "")

            with self.assertRaisesRegex(RuntimeError,
                                        r"Worker process exited before completion"):
                with patch.object(sys, "argv", ["run"]), \
                        patch("bench_common.runner.subprocess.run", side_effect=execute):
                    run_profile(base_profile(out, tmp),
                                ["--initial-wait", ".05", "--poll-interval", ".01", "--timeout", "20"])
            elapsed = time.monotonic() - started
            self.assertFalse((out / "samples.json").exists())
        self.assertLess(elapsed, 2)


if __name__ == "__main__":
    unittest.main()
