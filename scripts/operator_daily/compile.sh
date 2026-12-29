#!/bin/bash
set -euo pipefail
test "$KIRIN_DDK_MODE" = cann
g++ -std=c++17 -Wno-deprecated-declarations -I/opt/ddk/pkg_inc/runtime -I/opt/ddk/pkg_inc -I/opt/ddk/include \
    /work/worker/launch.cpp -L"$CAMODEL_LIB" -lruntime_camodel -o /work/launch
test "$SOC_VERSION" = kirin9030
inc=/opt/ddk/python/site-packages/pypto/lib/framework/3rd/include
symbol=$(nm -D "$CAMODEL_LIB/libmodel_itf.so" | awk '/MakeSharedI.*DvcConfig3Cfg/ && /json_abi_v3_12_0/ {print $3}')
[[ $symbol == _Z* && $symbol != *$'\n'* ]]
g++ -std=c++17 -I"$inc" -fPIC -shared -DCONFIG_SYMBOL=\"$symbol\" /work/worker/trace.cpp -ldl -o trace.so
# CAModel writes waveforms next to the loaded model, so give it a private copy.
mkdir -p /work/sim/camodel_log
cp -a "$CAMODEL_LIB/." /work/sim/
ln -sfn libmodel_itf.so /work/sim/libmodelkirin9030_itf.so
