"""Local, authenticated bridge between the dog Runner and the pinned host job.

The runner has host networking, but no Docker socket. Only a date, a known
operator, the official archive digest and an invocation number cross this boundary.
"""

import argparse
import hmac
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
import zipfile
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from operator_bench import require

from .common import FILES, cases, choose

ADDRESS = ("127.0.0.1", 28739)
MAX_BYTES = 200 << 20
PUBLIC_FILES = (*FILES, "capture.json", "summary.json")


def validate_request(job):
    require(set(job) == {"date", "operator", "archive", "run"}, "Invalid request fields")
    for field, pattern in (
        ("date", "[0-9]{8}"),
        ("archive", "[a-f0-9]{64}"),
        ("run", "[0-9]{1,24}-[0-9]{1,4}"),
    ):
        require(re.fullmatch(pattern, job[field]), "Invalid request")
    return choose(job["operator"], cases())


def package(folder, selected):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.write(folder / "package.json", "package.json")
        for key in selected:
            if all((folder / key / f).is_file() for f in PUBLIC_FILES):
                for f in PUBLIC_FILES:
                    z.write(folder / key / f, key + "/" + f)
    require(stream.tell() <= MAX_BYTES, "Collection exceeds daily size limit")
    return stream.getvalue()


def unpack(payload, selected, folder):
    names = {"package.json"} | {key + "/" + name for key in selected for name in PUBLIC_FILES}
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        require(
            len(set(z.namelist())) == len(z.namelist()) and set(z.namelist()) <= names,
            "Unexpected collection contents",
        )
        require(sum(i.file_size for i in z.infolist()) <= MAX_BYTES, "Excessive collection size")
        for name in z.namelist():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(z.read(name))


def sign(secret, nonce, data):
    return hmac.digest(secret, nonce.encode() + b"\n" + data, "sha256").hex()


class Collector(HTTPServer):
    current = None
    child = None

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(30)
        return sock, address

    def poll(self, job):
        selected = validate_request(job)
        if self.child and self.child.poll() is None:
            if job != self.current:
                return 409, b"another collection is active"
            completed = sum((self.folder / k / "capture.json").exists() for k in selected)
            return 202, f"{completed}/{len(selected)} validated".encode()
        if job != self.current:
            folder = self.root / "results" / job["run"]
            if folder.exists() or folder.with_suffix(".log").exists():
                return 409, b"run number already used"
            self.folder = folder
            args = [
                sys.executable,
                "-u",
                "-m",
                "operator_daily.collect",
                self.root / "local.json",
                job["date"],
                job["operator"],
                self.folder,
                job["archive"],
            ]
            with self.folder.with_suffix(".log").open("a") as log:
                self.child = subprocess.Popen(
                    args, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
                )
            self.current = job
            return 202, b"waiting for device or collecting"
        if self.child.returncode:
            return 500, b"collection failed; inspect private run log"
        return 200, package(self.folder, selected)


class Request(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if self.path != "/v1/collect" or not 0 < size <= 512:
            return self.send_error(400)
        data = self.rfile.read(size)
        nonce = self.headers.get("X-Request", "")
        if (
            not re.fullmatch(r"[0-9]{10}-[a-f0-9]{24}", nonce)
            or abs(time.time() - int(nonce[:10])) > 90
            or not hmac.compare_digest(self.headers.get("X-Tag", ""), sign(self.server.secret, nonce, data))
        ):
            return self.send_error(403)
        try:
            status, payload = self.server.poll(json.loads(data))
        except (TypeError, KeyError, ValueError):
            return self.send_error(400)
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Tag", sign(self.server.secret, f"{nonce}/{status}", payload))
        self.end_headers()
        self.wfile.write(payload)


def fetch(job, dest):
    selected = validate_request(job)
    secret = os.environ["OPERATOR_DAILY_KEY"].strip().encode()
    require(len(secret) == 64, "Missing host authentication")
    data = json.dumps(job).encode()
    previous = None
    while True:
        nonce = str(int(time.time())) + "-" + secrets.token_hex(12)
        conn = HTTPConnection(*ADDRESS, timeout=90)
        try:
            conn.request(
                "POST", "/v1/collect", data, {"X-Request": nonce, "X-Tag": sign(secret, nonce, data)}
            )
            response = conn.getresponse()
            payload = response.read(MAX_BYTES + 1)
            require(
                len(payload) <= MAX_BYTES
                and hmac.compare_digest(
                    response.getheader("X-Tag", ""), sign(secret, f"{nonce}/{response.status}", payload)
                ),
                "Invalid host response",
            )
        finally:
            conn.close()
        if response.status == 200:
            unpack(payload, selected, dest)
            return
        if response.status != 202:
            raise RuntimeError(payload.decode())
        if previous != payload:
            print(payload.decode(), flush=True)
            previous = payload
        time.sleep(30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    with Collector(ADDRESS, Request) as server:
        server.root = args.root.resolve()
        server.secret = (server.root / "key").read_bytes().strip()
        require(len(server.secret) == 64, "Missing key")
        (server.root / "results").mkdir(exist_ok=True)
        server.serve_forever()
