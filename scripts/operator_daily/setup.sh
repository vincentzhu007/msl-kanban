#!/bin/bash
set -euo pipefail
test "$DDK_PATH" = /opt/ddk/omg
test "$SOC_VERSION" = kirin9030
bash /work/ops.run --noexec --extract=/work/payload
bash /work/payload/install.sh --prefix "$DDK_PATH"
# Check the complete installed tree against the extracted archive, including
# Python registration, host libraries, JSON and compiled custom objects.
python3 - <<'PY'
import filecmp, json, os
from pathlib import Path
platforms = Path('payload/tools/platform')
target = platforms / os.environ['SOC_VERSION']
files = [f for f in target.rglob('*') if f.is_file()]
if not any(f.suffix == '.o' for f in files):
    raise ValueError('No packaged operator objects for this platform')
for f in files:
    if not filecmp.cmp(f, Path(os.environ['DDK_PATH']) / f.relative_to('payload'), shallow=False):
        raise ValueError(f'Installed file mismatch {f}')
Path('platforms.json').write_text(json.dumps(sorted(p.name for p in platforms.iterdir() if p.is_dir())))
PY
mkdir src
tar -xzf driver.tar.gz -C src
OHOS_NDK=/opt/command-line-tools/sdk/default/openharmony/native bash src/tests/tools/model_run_tool/build.sh
