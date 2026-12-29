#!/bin/bash
set -euo pipefail
cd /work/src
export PYTHONPATH="/work/worker:$PWD:${PYTHONPATH:-}" OPENBLAS_NUM_THREADS=4 OMP_NUM_THREADS=4
export DAILY_NODE="$3" DAILY_OPERATOR="$4" DAILY_FOLDER="/work/results/$5"
mkdir -p "$DAILY_FOLDER"
python3 -m pytest -p profile_case --rootdir=/work/src -c tests/pytest.ini -q -s "$DAILY_NODE" \
    --platform "$SOC_VERSION" --device-transport binapp --device-target "$1" --binrunner-port "$2" \
    --binrunner-command br --model-run-tools-path /work/src/tests/tools/model_run_tool/build/model_run_tool \
    --ddk-path "$DDK_PATH" --omg-path "$(command -v omg)" --test-log-dir "$DAILY_FOLDER/logs" \
    --binapp-run-timeout 180 --perf --junitxml="$DAILY_FOLDER/suite.xml"
