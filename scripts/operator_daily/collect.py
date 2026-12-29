"""Run signed-off model cases in one isolated DDK, with a single physical device lease."""

import argparse
import os
import shutil
import subprocess
import tarfile
import traceback
import uuid
from pathlib import Path
from xml.etree import ElementTree

from daily_ci.pipeline import download
from operator_bench import read, require, write

from .common import (
    DRIVER,
    FILES,
    FIXTURE_SHA,
    IMAGE,
    PIPESIM_SHA256,
    SOC,
    cases,
    choose,
    release,
    sha,
    validate_sample,
)
from .device import hdc, lease

LAUNCHER = Path.home() / ".local/bin/kirin-ddk"
JOBS = Path.home() / "workspace/kirin-ddk/cann92/jobs"


def extract_run(archive, dest):
    with tarfile.open(archive, "r:gz") as bundle:
        (member,) = [
            item
            for item in bundle
            if item.isfile()
            and item.name.endswith(
                "/tool/ascendc_ops/mslite_llm_ops_kirin_ubuntu_x86_64.run"
            )
        ]
        with bundle.extractfile(member) as src, dest.open("xb") as out:
            shutil.copyfileobj(src, out)


def check_suite(path):
    tests = ElementTree.parse(path).findall(".//testcase")
    require(
        len(tests) == 1
        and not any(
            tests[0].find(tag) is not None for tag in ("failure", "skipped", "error")
        ),
        "Device test failed or skipped",
    )


def run(config, day, operator, out, expected_hash):
    selected = choose(operator, cases())
    build = release(day)
    require(build["sha256"] == expected_hash, "Daily changed after dispatch")
    archive = download(build, out.parent / "cache")
    pipesim = Path(config["pipesim"])
    require(sha(pipesim) == PIPESIM_SHA256, "Unapproved PipeSim snapshot")
    fixture = Path(config["driver"])
    require(sha(fixture) == FIXTURE_SHA, "Unexpected test driver")
    check = subprocess.check_output([LAUNCHER, "check"], text=True)
    require(IMAGE in check.splitlines(), "Unapproved image")
    job = "board-" + day + "-" + uuid.uuid4().hex[:10]
    root = JOBS / job
    out.mkdir(mode=0o700)
    serial = config["serial"]

    def execute(*cmd, log, timeout=600):
        with (out / log).open("a") as f:
            subprocess.run(
                [LAUNCHER, "exec", job, *cmd],
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=True,
            )

    with lease(serial) as (port, free):
        system = hdc(
            "-t", serial, "shell", "param", "get", "const.product.software.version"
        )
        require(system.startswith("SGT-AL00"), "Unknown device OS")
        root.mkdir(mode=0o700)
        print(
            f"Daily {day} {build['commit'][:12]} {job} ({len(selected)} cases)",
            flush=True,
        )
        shutil.copytree(
            Path(__file__).parent,
            root / "worker",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copyfile(fixture, root / "driver.tar.gz")
        shutil.copyfile(pipesim, root / "pipesim.tar")
        require(sha(root / "pipesim.tar") == PIPESIM_SHA256, "Corrupt PipeSim copy")
        extract_run(archive, root / "ops.run")
        subprocess.run(
            [LAUNCHER, "start", job, SOC, "--device"],
            check=True,
            stdin=subprocess.DEVNULL,
        )
        try:
            execute("bash", "worker/setup.sh", log="install.log")
            execute("tar", "xf", "pipesim.tar", "-C", "worker", log="install.log")
            package = {
                "archive_sha256": sha(archive),
                "run_sha256": sha(root / "ops.run"),
                "platforms": read(root / "platforms.json"),
                "image": IMAGE,
                "driver": DRIVER,
                "system": system,
            }
            write(out / "package.json", package)
            for key, case in selected.items():
                require(free(), "Device occupied before measurement")
                print(case["operator"], case["id"], flush=True)
                try:
                    execute(
                        "bash",
                        "worker/run_case.sh",
                        serial,
                        port,
                        case["pytest_nodeid"],
                        case["operator"],
                        key,
                        log=key + ".log",
                        timeout=900,
                    )
                    if not free():
                        raise RuntimeError("Device contention")
                    folder = root / "results" / key
                    check_suite(folder / "suite.xml")
                    execute("python3", "-B", "worker/replay.py", key, log=key + ".log")
                    evidence = read(folder / "capture.json")
                    trace = read(folder / "export/summary.json")
                    validate_sample(case, evidence, trace)
                    for name in FILES:
                        require(
                            (folder / "export" / name).stat().st_size > 0,
                            "Missing trace",
                        )
                    shutil.copytree(folder / "export", out / key)
                    write(out / key / "capture.json", evidence)
                    print("pass", key, trace["cycles"], flush=True)
                except (ValueError, subprocess.CalledProcessError, FileNotFoundError):
                    traceback.print_exc()
                    print("failed", key, flush=True)
                    if not free():
                        raise RuntimeError("Device became busy")
            print("Finished", flush=True)
        finally:
            try:
                execute(
                    "chown",
                    "-R",
                    f"{os.getuid()}:{os.getgid()}",
                    "/work",
                    log="cleanup.log",
                )
            finally:
                subprocess.run(
                    [LAUNCHER, "stop", job], check=True, stdin=subprocess.DEVNULL
                )
            if root.is_dir() and root.stat().st_uid == os.getuid():
                shutil.rmtree(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("day")
    parser.add_argument("operator")
    parser.add_argument("out", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    run(read(args.config), args.day, args.operator, args.out, args.sha256)
