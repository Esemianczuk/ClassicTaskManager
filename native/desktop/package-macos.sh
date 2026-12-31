#!/bin/bash
# Run on a Mac after building both Rust targets and the desktop CMake targets.
# Set CMAKE_OSX_DEPLOYMENT_TARGET to match the Qt SDK at configure time.
# Sign ad hoc. Developer ID and notarization are separate steps.
set -euo pipefail
if [[ $# != 4 ]]; then
    echo "Usage: bash package-macos.sh <desktop-build> <core-release> <Qt-prefix> <output.zip>" >&2
    exit 2
fi
build=$(cd "$1" && pwd -P)
core=$(cd "$2" && pwd -P)
qt=$(cd "$3" && pwd -P)
zip=$(cd "$(dirname "$4")" && pwd -P)/$(basename "$4")
if [[ -e "$zip" || -L "$zip" ]]; then
    echo "Archive already exists: $zip" >&2
    exit 1
fi
stage=$(mktemp -d "${TMPDIR:-/tmp}/ctm-package.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
bundle="$stage/Classic Task Manager"
app="$bundle/Classic Task Manager.app"
mkdir "$bundle"
root=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$bundle/licenses"
cp "$root/LICENSE" "$root"/native/packaging/{README.txt,THIRD-PARTY.txt} "$bundle/"
cp "$root/native/packaging/LGPL-3" "$bundle/licenses/"
python3 "$root/native/packaging/notices.py" "$bundle/licenses/Rust-licenses.txt"
cp "$core/wintop" "$bundle/wintop"
strip -S -x "$bundle/wintop"
codesign --force --sign - --timestamp=none "$bundle/wintop"
codesign --verify --strict "$bundle/wintop"
"$bundle/wintop" --version
contents="$app/Contents"
exe="$contents/MacOS/taskmgr"
frameworks="$contents/Frameworks"
dylib=libctm_core.dylib
ditto "$build/taskmgr.app" "$app"
mkdir -p "$frameworks" "$contents/Resources" "$stage/taskmgr.iconset"
"$build/ctm_icons" "$stage/taskmgr.iconset"
iconutil -c icns "$stage/taskmgr.iconset" -o "$contents/Resources/taskmgr.icns"
plutil -replace NSHighResolutionCapable -bool true "$contents/Info.plist"
plutil -replace CFBundleDisplayName -string "Classic Task Manager" "$contents/Info.plist"

# rustc embeds a local path in the install name by default.
cp "$core/$dylib" "$frameworks/$dylib"
old=$(otool -L "$exe" | sed -n 's/^[[:space:]]*\(.*libctm_core\.dylib\) (compatibility version.*$/\1/p')
[[ -n "$old" ]]
install_name_tool -change "$old" "@rpath/$dylib" "$exe"
"$qt/bin/macdeployqt" "$app" -always-overwrite -no-codesign
# macdeployqt can replace the core with a fresh copy from the build tree.
install_name_tool -id "@rpath/$dylib" "$frameworks/$dylib"
strip -S -x "$frameworks/$dylib"
otool -D "$frameworks/$dylib" | grep -Fxq "@rpath/$dylib"

# Disallow fallback to the build tree even on the machine that built this.
otool -l "$exe" | awk '/cmd LC_RPATH/ {getline; getline; sub(/^ *path /, ""); sub(/ \(offset [0-9]+\)$/, ""); print}' |
while IFS= read -r rpath; do
    if [[ "$rpath" == /* ]]; then
        install_name_tool -delete_rpath "$rpath" "$exe"
    fi
done
if [[ ! -e "$contents/PlugIns/platforms/libqoffscreen.dylib" ]]; then
    cp "$qt/plugins/platforms/libqoffscreen.dylib" "$contents/PlugIns/platforms/"
fi
find "$contents" -type f -name '*.dylib' -exec codesign --force --sign - --timestamp=none '{}' ';'
find "$frameworks" -type d -name '*.framework' -exec codesign --force --sign - --timestamp=none '{}' ';'
codesign --force --sign - --timestamp=none "$app"
codesign --verify --deep --strict "$app"
QT_QPA_PLATFORM=offscreen "$exe" --isolated --version
ditto -c -k --keepParent "$bundle" "$zip"
shasum -a 256 "$zip"
