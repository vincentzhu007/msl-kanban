"""Build the private, bounded L311 replay dependency from a reviewed PipeSim tree."""

import argparse
import hashlib
import shutil
import tarfile
import tempfile
from pathlib import Path


def replace_once(file, before, after):
    text = file.read_text()
    if text.count(before) != 1:
        raise ValueError(
            f"Review the changed PipeSim API in {file.name} before deploying"
        )
    file.write_text(text.replace(before, after))


def prepare(source, destination):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "litepipesim"
        shutil.copytree(
            source / root.name,
            root,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        if not (root / "binary/l311.py").exists():
            raise ValueError("PipeSim with L311 binary support required")
        # Bound the event stream of long projections before constructing the
        # schedule. An interrupted capture has no END and cannot pass as full.
        replace_once(
            root / "binary/scalar.py",
            "        for step in range(limit):",
            """        for step in range(limit):
            if len(events) >= 8192:
                self.counts["WINDOW_LIMIT"] += 1
                return events""",
        )
        # At the end of a prefix, SETs whose consumers are outside the window
        # have no dependency inside it. Charge their issue slot just like the
        # existing free-token handling. Never relax WAIT or complete captures.
        dep = root / "platforms/kirin9030/dependencies.py"
        replace_once(
            dep,
            "*, returned=None, unused=None",
            "*, returned=None, unused=None, prefix=False",
        )
        replace_once(
            dep,
            "    if releases:\n",
            """    if releases and prefix:
        skip.update(index for index, _, _ in releases.values())
    elif releases:
""",
        )
        with tarfile.open(destination, "x") as archive:
            for path in sorted(root.rglob("*.py")):
                info = archive.gettarinfo(str(path), str(path.relative_to(work)))
                if not info.isfile():
                    raise ValueError("Regular PipeSim sources required")
                info.uid = info.gid = info.mtime = 0
                info.uname = info.gname = ""
                info.mode = 0o644
                with path.open("rb") as stream:
                    archive.addfile(info, stream)
    print(hashlib.sha256(destination.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    prepare(args.source, args.destination)
