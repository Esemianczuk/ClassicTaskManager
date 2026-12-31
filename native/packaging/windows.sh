#!/usr/bin/env bash
# Stage a Windows x64 MinGW build on a POSIX host with a Qt MinGW SDK.
set -euo pipefail
if [[ $# != 5 ]]; then
    echo "Usage: bash windows.sh <desktop-build> <core-release> <Qt-prefix> <MinGW-prefix> <new-folder>" >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/../.." && pwd)
desktop=$1 core=$2 qt=$3 compiler=$4 out=$5
mkdir "$out"
mkdir "$out"/{platforms,licenses}
cp "$root/LICENSE" "$root"/native/packaging/{README.txt,THIRD-PARTY.txt} "$out/"
python3 "$root/native/packaging/notices.py" "$out/licenses/Rust-licenses.txt"
cp "$desktop/taskmgr.exe" "$out/ClassicTaskManager.exe"
cp "$core"/{wintop.exe,ctm_core.dll} "$out/"
cp "$compiler"/bin/lib{gcc_s_seh-1,stdc++-6,winpthread-1}.dll "$out/"
cp "$qt"/bin/Qt6{Widgets,Core,Gui,Network,Concurrent}.dll "$out/"
cp "$qt/plugins/platforms/qwindows.dll" "$out/platforms/"
cp "$qt"/sbom/qtbase-[0-9]*.[0-9]*.[0-9].spdx "$out/licenses/"
cp -R "$compiler"/licenses/{gcc,mingw-w64,winpthreads} "$out/licenses/"
cp /usr/share/common-licenses/LGPL-3 "$out/licenses/"
