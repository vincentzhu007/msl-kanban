"""Minimal operator Daily checkout and Git Data API client (stdlib only).

The runner can have the previous model Daily checkout, without the latest
data-only commits. Use its object store as a cache, never its working files.
"""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DATA = "kanban/operator-data/"
OID = re.compile("[0-9a-f]{40}")


def api(method, path, body=None):
    repo = os.environ["GITHUB_REPOSITORY"]
    if repo != "vincentzhu007/msl-kanban":
        raise ValueError("Unexpected repository")
    request = Request(
        f"https://api.github.com/repos/{repo}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method=method,
    )
    for attempt in range(5):
        try:
            with urlopen(request, timeout=45) as response:
                return json.load(response)
        except (OSError, HTTPException, json.JSONDecodeError) as exc:
            delay = 4 * (attempt + 1)
            if isinstance(exc, HTTPError):
                if exc.code in (403, 429) and exc.headers.get("Retry-After"):
                    delay = int(exc.headers["Retry-After"])
                elif exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
            if attempt == 4:
                raise
            print("GitHub API retry:", type(exc).__name__, flush=True)
            time.sleep(delay)


def blob_id(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def cached_blob(oid):
    workspace = os.environ.get("GITHUB_WORKSPACE", os.getcwd())
    result = subprocess.run(
        ["git", "-c", "safe.directory=" + workspace, "cat-file", "blob", oid],
        cwd=workspace,
        capture_output=True,
        env={"PATH": os.environ["PATH"], "GIT_NO_LAZY_FETCH": "1"},
    )
    return result.stdout if result.returncode == 0 else None


def selected(path, scripts):
    if scripts and path.startswith("scripts/") and path.endswith(".py"):
        return True
    return path in (DATA + "models.json", DATA + "catalog.json") or (
        path.startswith(DATA + "runs/") and path.endswith(".json")
    )


def snapshot(root, commit, *, scripts=False, request=api):
    """Materialize the pinned scripts or fresh publication inputs without historical traces."""
    if not OID.fullmatch(commit):
        raise ValueError("Invalid commit")
    base = request("GET", "/git/commits/" + commit)["tree"]["sha"]
    if not OID.fullmatch(base):
        raise ValueError("Invalid base tree")
    tree = request("GET", f"/git/trees/{base}?recursive=1")
    if tree.get("truncated") or tree["sha"] != base:
        raise ValueError("Incomplete Git tree")
    cached = downloaded = 0
    for entry in tree["tree"]:
        path, oid = entry["path"], entry["sha"]
        if not selected(path, scripts):
            continue
        if (
            ".." in Path(path).parts
            or entry["type"] != "blob"
            or entry["mode"] not in ("100644", "100755")
            or not OID.fullmatch(oid)
        ):
            raise ValueError("Invalid snapshot entry")
        data = cached_blob(oid)
        if data is None or blob_id(data) != oid:
            doc = request("GET", "/git/blobs/" + oid)
            data = base64.b64decode(doc["content"])
            if doc["encoding"] != "base64" or blob_id(data) != oid:
                raise ValueError(f"Corrupt Git blob for {path}")
            downloaded += 1
        else:
            cached += 1
        target = root / path
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("xb") as out:
            out.write(data)
    print(
        f"Snapshot {commit[:12]}: {cached} local, {downloaded} via GitHub API",
        flush=True,
    )
    return tree["sha"]


if __name__ == "__main__":
    snapshot(Path(sys.argv[1]), os.environ["CHECKOUT_SHA"], scripts=True)
