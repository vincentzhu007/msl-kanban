"""Local, authenticated bridge between the dog Runner and the pinned host job.

The runner has host networking, but no Docker socket. Only a date, a known
operator, the official archive digest and an invocation number cross this boundary.
"""

import argparse
import hashlib
import io
import json
import os
import re
import ssl
import subprocess
import sys
import time
import zipfile
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request as TokenRequest
from urllib.request import urlopen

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


ISSUER = "https://token.actions.githubusercontent.com"
REPO = "vincentzhu007/msl-kanban"
WORKFLOW = REPO + "/.github/workflows/daily-operators.yml@refs/heads/main"


def audience(data):
    return "msl-kanban-operators-" + hashlib.sha256(data).hexdigest()


def identity_token(data):
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url += ("&" if "?" in url else "?") + urlencode({"audience": audience(data)})
    token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    with urlopen(TokenRequest(url, headers={"Authorization": "Bearer " + token}), timeout=30) as response:
        return json.load(response)["value"]


def authorize(root, token, data):
    # Only the host needs PyJWT. The runner receives no host-side signing key.
    import jwt

    kid = jwt.get_unverified_header(token)["kid"]
    cache = root / "jwks.json"
    keys = json.loads(cache.read_text())["keys"] if cache.is_file() else []
    if not any(k["kid"] == kid for k in keys) or time.time() - cache.stat().st_mtime > 21600:
        raw = subprocess.check_output(
            ["curl", "-fsS", "--retry", "2", "--max-time", "12", ISSUER + "/.well-known/jwks"]
        )
        keys = json.loads(raw)["keys"]
        cache.write_bytes(raw)
    (key,) = [k for k in keys if k["kid"] == kid and k["kty"] == "RSA"]
    public = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key))
    claims = jwt.decode(
        token,
        public,
        algorithms=["RS256"],
        audience=audience(data),
        issuer=ISSUER,
        options={"require": ["exp", "nbf", "iat"]},
        leeway=30,
    )
    require(
        claims["repository"] == REPO
        and str(claims["repository_id"]) == "1435871104"
        and claims["workflow_ref"] == WORKFLOW
        and claims["ref"] == "refs/heads/main"
        and claims["event_name"] in ("workflow_dispatch", "schedule")
        and str(claims["run_id"]) + "-" + str(claims["run_attempt"]) == json.loads(data)["run"],
        "Unexpected Actions identity",
    )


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
        try:
            auth = self.headers.get("Authorization", "")
            require(auth.startswith("Bearer "), "Missing identity")
            authorize(self.server.root, auth[7:], data)
        except Exception as exc:
            print("Unauthorized", type(exc).__name__, flush=True)
            return self.send_error(403)
        try:
            status, payload = self.server.poll(json.loads(data))
        except (TypeError, KeyError, ValueError):
            return self.send_error(400)
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def fetch(job, dest):
    selected = validate_request(job)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=os.environ["OPERATOR_DAILY_CERT"])
    data = json.dumps(job).encode()
    previous = None
    refresh = 0
    failures = 0
    while True:
        conn = HTTPSConnection(*ADDRESS, timeout=90, context=context)
        try:
            if time.monotonic() >= refresh:
                token = identity_token(data)
                refresh = time.monotonic() + 150
            conn.request("POST", "/v1/collect", data, {"Authorization": "Bearer " + token})
            response = conn.getresponse()
            payload = response.read(MAX_BYTES + 1)
            require(len(payload) <= MAX_BYTES, "Excessive collection size")
            failures = 0
        except OSError:
            failures += 1
            if failures >= 4:
                raise
            time.sleep(10)
            continue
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
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(server.root / "bridge.crt", server.root / "bridge.key")
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        (server.root / "results").mkdir(exist_ok=True)
        server.serve_forever()
