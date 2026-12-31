#!/usr/bin/env bash
# Run a local preview without overwriting a launcher or saved preferences.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
archive=ClassicTaskManager-0.1.0-Linux-x86_64.tar.gz
if [[ "$EUID" = 0 ]]; then
    echo 'Run this preview as your regular user.' >&2
    exit 1
fi
(
    cd "$here"
    awk -v name="$archive" '$2 == name {print}' SHA256SUMS | sha256sum -c --status -
)
session=$(mktemp -d /tmp/ctm-preview.XXXXXXXX)
trap 'rm -rf -- "$session"' EXIT
tar -xzf "$here/$archive" --no-same-owner -C "$session"
case "${1:-}" in
    wintop)
        shift
        "$session/ClassicTaskManager/wintop" "$@"
        ;;
    *)
        "$session/ClassicTaskManager/taskmgr" --isolated --logical "$@"
        ;;
esac
