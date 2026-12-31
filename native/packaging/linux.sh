#!/usr/bin/env bash
# Create an uninstalled tree for the Qt Linux gcc_64 SDK.
set -euo pipefail
if [[ $# != 4 ]]; then
    echo "Usage: bash linux.sh <desktop-build> <core-release> <Qt-prefix> <new-folder>" >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/../.." && pwd)
gui=$1 core=$2 qt=$3 out=$4
mkdir "$out"
mkdir -p "$out"/{lib,plugins/platforms,licenses}
cp "$root/LICENSE" "$root/taskmgr.png" "$root"/native/packaging/{README.txt,THIRD-PARTY.txt,install.sh} "$out/"
python3 "$root/native/packaging/notices.py" "$out/licenses/Rust-licenses.txt"
cp "$gui/taskmgr" "$core"/{wintop,ctm-control} "$out/"
cp "$core/libctm_core.so" "$out/lib/"
for m in Core Gui Widgets DBus Network Concurrent XcbQpa; do
    cp -L "$qt/lib/libQt6$m.so.6" "$out/lib/"
done
for f in "$qt"/lib/libicu{uc,data,i18n}.so.[0-9][0-9]; do
    cp -L "$f" "$out/lib/"
done
cp "$qt/plugins/platforms/libqxcb.so" "$out/plugins/platforms/"
cp "$qt"/sbom/qtbase-[0-9]*.[0-9]*.[0-9].spdx "$out/licenses/"
cp /usr/share/common-licenses/LGPL-3 "$out/licenses/"
printf '[Paths]\nPrefix=.\nLibraries=lib\nPlugins=plugins\n' > "$out/qt.conf"
patchelf --set-rpath '$ORIGIN/lib' "$out/taskmgr"
for file in "$out"/{taskmgr,wintop,lib/*.so*,plugins/platforms/*.so}; do
    resolution=$(unset LD_LIBRARY_PATH; ldd "$file")
    if grep -E 'not found' <<<"$resolution" || grep -F "$qt/" <<<"$resolution"; then
        echo "Unresolved or SDK-specific dependencies in $file" >&2
        exit 1
    fi
done
