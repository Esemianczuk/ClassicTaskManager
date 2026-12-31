#!/usr/bin/env bash
# Exercise a release installer in a throwaway home with no desktop session.
set -euo pipefail
test "$#" = 1 || { echo 'Pass an extracted Linux package directory.' >&2; exit 2; }
src=$(realpath "$1")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
export HOME="$tmp/local account" DBUS_SESSION_BUS_ADDRESS="unix:path=$tmp/no-bus"
unset XDG_STATE_HOME XDG_CONFIG_HOME XDG_DATA_HOME DISPLAY WAYLAND_DISPLAY
mkdir -p "$HOME"/{Desktop,.config/ClassicTaskManager,.local/bin,Applications/wintop}
echo 'XDG_DESKTOP_DIR="$HOME/Desktop"' > "$HOME/.config/user-dirs.dirs"
printf '[General]\nperCore=true\nupdate=2000\n' > "$HOME/.config/ClassicTaskManager/TaskManager.conf"
echo '# wintop user installation' > "$HOME/.local/bin/wintop"
echo '# Installed SHA-256 {}' >> "$HOME/.local/bin/wintop"
echo "$HOME/Applications/wintop/wintop.py" >> "$HOME/.local/bin/wintop"
touch "$HOME/Applications/wintop/wintop.py"
bash "$src/install.sh"
test ! -d "$HOME/Applications/wintop"
test -f "$HOME/Desktop/Task Manager.desktop"
grep -Fxq 'speed=2000' "$HOME/.config/ClassicTaskManager/TaskManagerQt6.conf"
test -f "$HOME/.local/share/applications/classic-task-manager.desktop"
HOME="$tmp/isolated" "$HOME/.local/bin/wintop" --version
bash "$src/install.sh"
echo 'unrelated launcher' > "$HOME/.local/bin/wintop"
if bash "$src/install.sh"; then exit 1; fi
grep -Fxq 'unrelated launcher' "$HOME/.local/bin/wintop"
