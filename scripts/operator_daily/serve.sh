#!/bin/bash
# Start on the device host, never inside the GitHub runner.
set -eu
umask 077
cd "$(dirname "$0")"/../..
export PYTHONPATH="$PWD/scripts"
export PATH="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:$PATH"
exec flock --nonblock --no-fork ../bridge.lock python3 -m operator_daily.bridge ..
