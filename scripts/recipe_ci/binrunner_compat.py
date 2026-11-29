"""Fail closed when BinRunner CLI and device HAP major.minor do not match."""
import re
import subprocess
from pathlib import Path

_CLI_RE = re.compile(r"^BinRunner CLI\s+(\d+\.\d+(?:\.\d+)?)\s*$", re.M)
_HAP_RE = re.compile(r"^Device HAP\s+(\d+\.\d+(?:\.\d+)?)\b", re.M)


def major_minor(version):
    parts = version.split(".")
    if len(parts) < 2:
        raise RuntimeError(f"version must have major.minor: {version!r}")
    return (int(parts[0]), int(parts[1]))


def parse_version_output(text):
    cli = _CLI_RE.search(text or "")
    hap = _HAP_RE.search(text or "")
    if not cli:
        raise RuntimeError("cannot parse BinRunner CLI version from `version` output:\n" + (text or ""))
    if not hap:
        raise RuntimeError("cannot parse Device HAP version from `version` output:\n" + (text or ""))
    return cli.group(1), hap.group(1)


def read_cli_version_from_wheel(binrunner):
    """Read the CLI version from a local wheel install tree. This does not run the CLI."""
    root = Path(binrunner)
    paths = sorted(root.glob("binrunner-*.dist-info/METADATA")) or sorted(root.glob("*.dist-info/METADATA"))
    for metadata in paths:
        try:
            text = metadata.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        name, version = None, None
        for line in text.splitlines():
            if line == "":
                break
            key, _, value = line.partition(":")
            if key == "Name":
                name = value.strip()
            elif key == "Version":
                version = value.strip()
        if version and (name is None or name.lower() == "binrunner"):
            return version
    raise RuntimeError(
        f"cannot read BinRunner CLI version from wheel install tree {root}; "
        "refusing official binrunner CLI on the device path"
    )


def require_cli_hap_aligned(binrunner, serial, port, transport=None):
    """Refuse mixed 1.4.x CLI + 1.5.x HAP (path roots differ; 1.4.1 CLI must not talk to 1.5.x HAP)."""
    if transport is None:
        args = ["version"]
        prefix = ["python3", "-m", "binrunner", "-t", serial, "-p", str(port)]
        try:
            proc = subprocess.run(prefix + args, cwd=binrunner, capture_output=True, text=True, timeout=30)
        except OSError as error:
            raise RuntimeError(f"binrunner version could not be started from {binrunner}: {error}") from error
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            raise RuntimeError(f"binrunner version failed (exit={proc.returncode}):\n{text}")
        cli, hap = parse_version_output(text)
    else:
        cli = read_cli_version_from_wheel(binrunner)
        hap_query = getattr(transport, "hap_version", None)
        if not callable(hap_query):
            raise RuntimeError(
                "safe transport cannot query HAP version; "
                "refusing official binrunner CLI on the device path"
            )
        try:
            hap = hap_query()
        except Exception as error:
            raise RuntimeError(
                f"cannot read device HAP version without official binrunner CLI: {error}"
            ) from error
        if not hap:
            raise RuntimeError(
                "cannot read device HAP version; "
                "refusing official binrunner CLI on the device path"
            )
    if major_minor(cli) != major_minor(hap):
        raise RuntimeError(
            f"BinRunner CLI {cli} and HAP {hap} major.minor mismatch; "
            "refusing to continue so 1.4.x CLI cannot talk to 1.5.x HAP "
            "(1.5.x paths are files-root @/name, 1.4.x paths are @/bin/name)."
        )
    return cli, hap
