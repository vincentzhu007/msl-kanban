"""Pinned device-test driver plugin. Keep the original checks, collect one profiled call."""

import csv
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest


def profile_args(args, tag):
    keep = []
    report_path = "-"
    args = iter(args)
    for arg in args:
        if arg.partition("=")[0] in ("--report", "--profiling", "--warmup", "--iterations"):
            key, sep, value = arg.partition("=")
            value = value if sep else next(args)
            if key == "--report":
                report_path = value
        else:
            keep.append(arg)
    return (*keep, "--warmup", "3", "--iterations", "10", "--profiling", tag, "--report", report_path)


def read_sdk(text, operator):
    rows = [
        {k.strip(): v.strip() for k, v in row.items()}
        for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    ]
    rows = [
        row
        for row in rows
        if row["device type"] == "npu_aicore"
        and (row["op name"] == operator or f"({operator})" in row["op name"])
    ]
    if len(rows) != 13 or len({row["op name"] for row in rows}) != 1:
        raise ValueError(f"Expected 3+10 SDK invocations of a single {operator} node, found {len(rows)}")
    return rows[3:]


def push_once(self, *args, **kwargs):
    # A dedicated host forward already exists. The CLI's push recovery can replace
    # a forward or restart the app. Use only the pinned client's single transfer.
    if args[0] != "push":
        return self.original_br(*args, **kwargs)
    from binrunner.push import _open_and_send, validate_remote

    path, remote = Path(args[1]), args[2]
    size = path.stat().st_size
    validate_remote(remote, size)
    if _open_and_send(self.binrunner_port, remote, lambda: path.open("rb"), size, resume=False) != size:
        raise OSError("Incomplete BinRunner upload")
    return subprocess.CompletedProcess(args, 0, "", "")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    from backend import BinRunnerBackend as Backend

    if not item.get_closest_marker("device") or item.nodeid != os.environ["DAILY_NODE"]:
        pytest.fail("Unexpected test selected")
    # One pytest process per case. Never clear shared app debug state or reconnect USB.
    Backend.original_br = Backend._run_br
    Backend._run_br = push_once
    Backend._restart_app = lambda self: None
    Backend._rebuild_fport = lambda self: None
    Backend._prepare_bundle_access = lambda self: None
    Backend.fetch_file = fetch_output


def fetch_output(self, remote, local):
    local.parent.mkdir(parents=True, exist_ok=True)
    path = self.remote_bundle_dir + "/" + Path(remote).name
    self._run_hdc(
        "file",
        "recv",
        "-b",
        self.binapp_bundle,
        path,
        self.hdc_local_path(local),
        capture_output=True,
        timeout=180,
    )
    if not local.is_file():
        raise FileNotFoundError(local)
    return local


def file_sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@pytest.fixture(autouse=True)
def collect_profile(request, monkeypatch):
    from backend import BinRunnerBackend

    folder = Path(os.environ["DAILY_FOLDER"])
    operator = os.environ["DAILY_OPERATOR"]
    original = BinRunnerBackend.execute_model
    upload = request.cls.upload
    record = {
        "operator": operator,
        "nodeid": request.node.nodeid,
        "params": request.node.callspec.params,
        "ut_sha256": file_sha(request.node.path),
    }

    def snapshot(self, omc, inputs):
        names = []
        for name in (omc, *inputs):
            source = Path(self.local_path(name))
            shutil.copyfile(source, folder / source.name)
            names.append(source.name)
        for graph in Path(self.local_path(omc)).parent.glob("*.onnx"):
            shutil.copyfile(graph, folder / graph.name)
        record.update(omc=names[0], inputs=names[1:], omc_sha256=file_sha(folder / names[0]))
        return upload(self, omc, inputs)

    def measure(backend, spec):
        if "hot" in record or Path(spec.model_remote).name != record["omc"]:
            raise ValueError("Expected one execution of the captured OMC")

        def bundle(*cmd):
            return backend._run_hdc(
                "shell", "-b", backend.binapp_bundle, shlex.join(cmd), capture_output=True, timeout=60
            ).stdout

        received = bundle("sha256sum", backend.remote_bundle_dir + "/" + record["omc"]).split()[0]
        if received != record["omc_sha256"]:
            raise ValueError("Device OMC differs from the fresh OMG output")
        record["started"] = datetime.now(timezone.utc).isoformat()
        args = profile_args(spec.extra_args, backend.remote_path("sdk"))
        result = original(backend, replace(spec, extra_args=args))
        log = result.stdout + "\n" + (result.stderr or "")
        (folder / "runner.log").write_text(log)
        if not re.search(r"\[performance-mode\]\s+EXTREME\b", log):
            raise ValueError("EXTREME mode not confirmed")
        report_path = args[-1]
        if report_path == "-":
            raw = next(
                line.split("[benchmark-json]", 1)[1]
                for line in log.splitlines()
                if "[benchmark-json]" in line
            )
        else:
            # TransRoPE validates the cache and then downloads its own perf.json.
            raw = bundle("cat", backend.remote_bundle_dir + "/" + Path(report_path).name)
        report = json.loads(raw)
        if (
            not report["profiling"]
            or report["unit"] != "ms"
            or report["warmup"] != 3
            or report["iterations"] != 10
            or len(report["samples_ms"]) != 10
        ):
            raise ValueError("Invalid RunSync sampling protocol")
        base = backend.remote_bundle_dir + "/sdk"
        (name,) = [s.strip() for s in bundle("ls", "-1", base).splitlines() if s.strip().endswith("_op.csv")]
        text = bundle("cat", base + "/" + name)
        (folder / "sdk.csv").write_text(text)
        rows = read_sdk(text, operator)
        record["hot"] = [
            [row["start time"], float(row["total time(us)"]), float(ms) * 1000]
            for row, ms in zip(rows, report["samples_ms"])
        ]
        (folder / "capture.json").write_text(json.dumps(record, allow_nan=False))
        return result

    monkeypatch.setattr(request.cls, "upload", snapshot)
    monkeypatch.setattr(BinRunnerBackend, "execute_model", measure)
