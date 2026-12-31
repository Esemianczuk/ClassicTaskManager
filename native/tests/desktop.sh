#!/usr/bin/env bash
# Linux comparison using an isolated desktop. Run from the repository root.
set -euo pipefail
if [[ "${1:-}" != --private ]]; then
    exec xvfb-run -a -s '-screen 0 1600x1000x24' dbus-run-session -- bash "$0" --private "$@"
fi
shift
bin=$(realpath "${1:?Pass the full path to the built desktop executable}")
root=$(mktemp -d)
export HOME="$root/home" XDG_RUNTIME_DIR="$root/run"
mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR"
export LIBGL_ALWAYS_SOFTWARE=1 GSETTINGS_BACKEND=memory NO_AT_BRIDGE=1 CTM_BENCH_XVFB=1 QT_SCALE_FACTOR=1 QT_QPA_PLATFORM=xcb
budgie-wm --x11 --sm-disable >"$root/wm.log" 2>&1 & wm=$!
cleanup() {
    kill "$wm" 2>/dev/null || true
    wait "$wm" 2>/dev/null || true
    rm -rf -- "$root"
}
trap cleanup EXIT
sleep 1.5
if [[ "${2:-}" == --window ]]; then
    /usr/bin/python3 -B native/tests/window.py "$3" "$bin"
else
    /usr/bin/python3 -B native/tests/compare.py --gui "$bin" --seconds "${2:-15}"
fi
