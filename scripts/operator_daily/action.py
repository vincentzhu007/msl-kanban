"""Operator Daily. Publish a verified whitelist with the model Daily Git Data API strategy."""

import base64
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError

from .board import completed, stage
from .bridge import fetch
from .common import BOARD, ZONE, cases, choose, release, require
from .snapshot import DATA, api, blob_id, snapshot


def entries(dest, paths, uploaded):
    # Git trees accept inline UTF-8. Binary PipeSim files need separate blobs.
    for name in sorted(set(paths)):
        data = (dest / name).read_bytes()
        entry = {"path": DATA + name, "mode": "100644", "type": "blob"}
        if name.endswith(".json"):
            entry["content"] = data.decode()
        else:
            require(
                name.startswith("traces/") and name.endswith(".gz"),
                "Unexpected artifact",
            )
            oid = blob_id(data)
            if oid not in uploaded:
                if uploaded:
                    time.sleep(1)  # Pace content creation on full runs.
                blob = api(
                    "POST",
                    "/git/blobs",
                    {"encoding": "base64", "content": base64.b64encode(data).decode()},
                )
                require(blob["sha"] == oid, "Uploaded artifact does not match")
                uploaded.add(oid)
                if len(uploaded) % 25 == 0:
                    print(f"Uploaded {len(uploaded)} trace files", flush=True)
            entry["sha"] = oid
        yield entry


def summary(text):
    print(text, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(text + "\n\n")


def publish(folder, job, build, force):
    uploaded = set()
    message = (
        f"data: operator Daily {job['date']} {job['operator']} {build['commit'][:12]}"
    )
    for attempt in range(4):
        head = api("GET", "/git/ref/heads/main")["object"]["sha"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = snapshot(root, head)
            dest = root / DATA
            paths, missing = stage(
                dest,
                folder,
                job["date"],
                build,
                job["operator"],
                force_id=job["run"] if force else None,
            )
            changes = list(entries(dest, paths, uploaded))
        if changes:
            tree = api("POST", "/git/trees", {"base_tree": base, "tree": changes})[
                "sha"
            ]
            if tree != base:
                commit = api(
                    "POST",
                    "/git/commits",
                    {"message": message, "tree": tree, "parents": [head]},
                )["sha"]
                try:
                    api(
                        "PATCH", "/git/refs/heads/main", {"sha": commit, "force": False}
                    )
                except HTTPError as exc:
                    if exc.code not in (409, 422) or attempt == 3:
                        raise
                    print(
                        "Concurrent update; rebuilding catalog from latest main",
                        flush=True,
                    )
                    continue
                print("Published commit:", commit, flush=True)
        summary(
            f"已发布 {sum(p.startswith('runs/') for p in paths)} 个算子的完整数据。"
        )
        if missing:
            raise RuntimeError("未发布以下不完整的算子批次 " + " / ".join(missing))
        return


def main():
    require(os.environ["GITHUB_REF"] == "refs/heads/main", "Only main may publish")
    day = os.environ.get("DAILY_DATE") or datetime.now(ZONE).strftime("%Y%m%d")
    operator = os.environ.get("OPERATOR") or "all"
    force = os.environ.get("FORCE") == "true"
    selected = choose(operator, cases())
    try:
        build = release(day)
    except FileNotFoundError:
        summary(f"NO_BUILD · {day} 暂无官方 Daily 包，保留已有数据。")
        return
    summary(
        f"### Kirin 9030 · {day} · {operator} · [{build['commit'][:12]}]({build['source_url'].rsplit('/', 1)[0]}/)"
    )
    if not force and {c["operator"] for c in selected.values()} <= completed(
        BOARD, day, build
    ):
        summary("相同归档已有完整实测，跳过。")
        return
    job = {
        "date": day,
        "archive": build["sha256"],
        "operator": operator,
        "run": os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"],
    }
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        fetch(job, folder)
        publish(folder, job, build, force)


if __name__ == "__main__":
    main()
