"""Actions entry point. Commit a reviewed whitelist into a clean, current main worktree."""

import base64
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .board import completed, stage
from .bridge import fetch
from .common import BOARD, ZONE, cases, choose, release, require

ROOT = BOARD.parents[1]


def git(*args, cwd=ROOT, check=True):
    env = os.environ.copy()
    env.pop("ACTIONS_ID_TOKEN_REQUEST_TOKEN", None)
    token = env.pop("GITHUB_TOKEN", None)
    if token and args[0] in ("push", "fetch"):
        basic = base64.b64encode(("x-access-token:" + token).encode()).decode()
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{basic}", flush=True)
        env.update(
            # The trace pack exceeds Git's 1 MiB default. Avoid chunked POST
            # through the runner proxy, and retry a stalled connection.
            GIT_CONFIG_COUNT="3",
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
            GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + basic,
            GIT_CONFIG_KEY_1="http.version",
            GIT_CONFIG_VALUE_1="HTTP/1.1",
            GIT_CONFIG_KEY_2="http.postBuffer",
            GIT_CONFIG_VALUE_2=str(224 << 20),
            GIT_HTTP_LOW_SPEED_LIMIT="256",
            GIT_HTTP_LOW_SPEED_TIME="90",
            GIT_TERMINAL_PROMPT="0",
        )
    return subprocess.run(["git", "-c", f"safe.directory={ROOT}", *args], cwd=cwd, env=env, check=check)


def summary(text):
    print(text, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(text + "\n\n")


def publish(folder, job, build, force):
    for attempt in range(4):
        if git("fetch", "--no-tags", "--depth=1", "origin", "main", check=False).returncode:
            time.sleep(10 * (attempt + 1))
            continue
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "main"
            git("worktree", "add", "--detach", str(root), "FETCH_HEAD")
            try:
                dest = root / "kanban/operator-data"
                paths, missing = stage(
                    dest, folder, job["date"], build, job["operator"], force_id=job["run"] if force else None
                )
                if paths:
                    git("add", "--", *sorted(set(paths)), cwd=dest)
                    message = f"data: operator Daily {job['date']} {job['operator']} {build['commit'][:12]}"
                    git(
                        "-c",
                        "user.name=github-actions[bot]",
                        "-c",
                        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                        "commit",
                        "-m",
                        message,
                        cwd=root,
                    )
                    if git("push", "origin", "HEAD:refs/heads/main", cwd=root, check=False).returncode:
                        time.sleep(10 * (attempt + 1))
                        continue
                summary(f"已发布 {sum(p.startswith('runs/') for p in paths)} 个算子的完整数据。")
                if missing:
                    raise RuntimeError("未发布以下不完整的算子批次 " + " / ".join(missing))
                return
            finally:
                git("worktree", "remove", "--force", str(root))
    raise RuntimeError("Could not update main without overwriting changes")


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
    if not force and {c["operator"] for c in selected.values()} <= completed(BOARD, day, build):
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
