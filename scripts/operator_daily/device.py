"""A cooperative host-side lease. Never stop an app or replace anyone's fport."""

import fcntl
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager


def hdc(*args):
    return subprocess.check_output(["hdc", *args], text=True, timeout=30).replace("\r", "").strip()


def forwards():
    rows = []
    for line in hdc("fport", "ls").splitlines():
        if line in ("[Empty]", ""):
            continue
        fields = line.split()
        if len(fields) < 3:
            raise RuntimeError("Unrecognized HDC forward listing")
        rows.append(tuple(fields[:3]))
    return rows


def idle(serial, own=None):
    rows = forwards()
    if own and own not in rows:
        raise RuntimeError("Lost the leased BinRunner forward")
    if any(row != own and row[0] == serial and row[2] == "tcp:8888" for row in rows):
        return False
    ps = hdc("-t", serial, "shell", "ps", "-ef")
    return "PID" in ps and not re.search(
        r"model_run_tool|llm_bench|benchmark|/mslite_bench|/haps/entry/files/|llama-(?:bench|cli)", ps
    )


@contextmanager
def lease(serial, timeout=5400, quiet=60):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", serial):
        raise ValueError("Specify a USB target")
    start = None
    deadline = time.monotonic() + timeout
    fd = os.open("/tmp/kirin-npu-" + serial + ".lock", os.O_NOFOLLOW | os.O_CREAT | os.O_RDONLY, 0o644)
    with os.fdopen(fd, "rb") as lock:
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("Device lease timed out")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                start = None
                time.sleep(6)
                continue
            if serial in hdc("list", "targets").splitlines() and idle(serial):
                if start is None:
                    start = time.monotonic()
                if time.monotonic() - start >= quiet:
                    break
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)
                start = None
            time.sleep(5)
        if hdc("-t", serial, "shell", "param", "get", "const.product.model") != "SGT-AL00":
            raise ValueError("Target is not a configured Kirin 9030 device")
        if not re.search(
            r'"versionName"\s*:\s*"1\.5\.',
            hdc("-t", serial, "shell", "bm", "dump", "-n", "com.example.binrunner"),
        ):
            raise ValueError("Requires a preinstalled 1.5.x BinRunner app")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        own = serial, "tcp:" + port, "tcp:8888"
        if any(row[1] == own[1] for row in forwards()):
            raise RuntimeError("Requested port is already in use")
        hdc("-t", serial, "fport", *own[1:])
        try:
            if not idle(serial, own):
                raise RuntimeError("Device became busy")
            hdc("-t", serial, "shell", "aa", "start", "-b", "com.example.binrunner", "-a", "EntryAbility")
            time.sleep(2)
            yield port, lambda: idle(serial, own)
        finally:
            if own in forwards():
                hdc("-t", serial, "fport", "rm", *own[1:])
