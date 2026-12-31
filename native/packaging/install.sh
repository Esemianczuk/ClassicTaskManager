#!/usr/bin/env bash
# Per-user Linux installer for an extracted ClassicTaskManager release.
set -euo pipefail
umask 077
die() { echo "$*" >&2; exit 1; }
[[ $EUID != 0 ]] || die 'Run as your regular desktop user.'
[[ "$HOME" = /* && "$HOME" != / ]] || die 'An absolute home directory is required.'
src=$(cd "$(dirname "$0")" && pwd -P)
apps="$HOME/Applications"
bin="$HOME/.local/bin"
target="$apps/ClassicTaskManager"
legacy="$apps/wintop"
data="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
conf="${XDG_CONFIG_HOME:-$HOME/.config}/ClassicTaskManager"
state="${XDG_STATE_HOME:-$HOME/.local/state}/ClassicTaskManager"
entry="$data/classic-task-manager.desktop"
marker='# ClassicTaskManager user installation'
terminal='# wintop user installation'
desktop=$(xdg-user-dir DESKTOP 2>/dev/null || true)
shortcut=''
if [[ -n "$desktop" && "$desktop" != "$HOME" && -d "$desktop" ]]; then
    shortcut="$desktop/Task Manager.desktop"
fi
for f in taskmgr wintop ctm-control taskmgr.png lib/libctm_core.so qt.conf plugins/platforms/libqxcb.so LICENSE; do
    [[ -f "$src/$f" ]] || die "Incomplete package. Missing $f."
done
mkdir -p "$apps" "$bin" "$data" "$conf" "$state"
exec 9>"$state/install.lock"
flock -n 9 || die 'Another installation is running.'
check_launcher() {
    [[ ! -L "$1" ]] || die "Refusing to replace a symlink at $1."
    [[ ! -e "$1" ]] || { [[ -f "$1" ]] && grep -Fxq "$2" "$1"; } || die "Unrelated launcher at $1."
}
check_launcher "$bin/taskmgr" "$marker"
check_launcher "$bin/wintop" "$terminal"
check_launcher "$entry" "$marker"
if [[ -n "$shortcut" ]]; then check_launcher "$shortcut" "$marker"; fi
if [[ -e "$target" || -L "$target" ]]; then
    [[ -d "$target" && ! -L "$target" && -f "$target/.classic-task-manager-install" ]] &&
        grep -Fxq "$marker" "$target/.classic-task-manager-install" || die "Unrecognized install at $target."
fi

# Move the old standalone Python package only when its own launcher identifies it.
retire=''
if [[ -d "$legacy" && ! -L "$legacy" && -f "$legacy/wintop.py" && -f "$bin/wintop" ]] &&
    grep -Fq "$legacy/wintop.py" "$bin/wintop" && grep -q '^# Installed SHA-256 ' "$bin/wintop"; then
    retire="$legacy"
fi

tmp=$(mktemp -d "$apps/.ctm-stage.XXXXXXXX")
backup=$(mktemp -d "$state/backup.XXXXXXXX")
declare -a placed=() saved=()
done_install=false
on_exit() {
    if [[ "$done_install" != true ]]; then
        local i
        for ((i=${#placed[@]}-1;i>=0;i--)); do
            if [[ -e "${placed[i]}" ]]; then mv -T "${placed[i]}" "$tmp/failed-$i"; fi
            if [[ -e "${saved[i]}" ]]; then mv -T "${saved[i]}" "${placed[i]}"; fi
        done
    fi
    rm -r -- "$tmp"
}
trap on_exit EXIT
stage="$tmp/app"
mkdir -m 700 "$stage"
for f in taskmgr wintop ctm-control taskmgr.png qt.conf lib plugins LICENSE README.txt licenses THIRD-PARTY.txt; do
    cp -a -- "$src/$f" "$stage/"
done
printf '%s\n' "$marker" > "$stage/.classic-task-manager-install"
chmod 755 "$stage"/{taskmgr,wintop,ctm-control}
"$stage/wintop" --version
if [[ -n "${DISPLAY:-}" ]]; then "$stage/taskmgr" --version; fi

# Only the application menu entry owns the WM class. Reuse the pinned path.
exec_path() {
    local path=$1
    path=${path//%/%%}
    path=${path//\\/\\\\\\\\}
    path=${path//\"/\\\\\"}
    path=${path//\$/\\\\\$}
    path=${path//\`/\\\\\`}
    printf '"%s"' "$path"
}
write_desktop() {
    local command=$1
    printf '%s\n' '[Desktop Entry]' "$marker" 'Type=Application' 'Name=Task Manager' \
        'GenericName=Classic Task Manager' 'Comment=Manage applications, process trees, CPU, GPU, network and drives' \
        "Exec=$command" "Icon=$target/taskmgr.png" 'Terminal=false' 'StartupNotify=false' \
        'Categories=System;Monitor;' 'Keywords=taskmgr;process;kill;tree;GPU;CPU;memory;monitor;performance;'
}
write_desktop "$(exec_path "$bin/taskmgr")" > "$tmp/classic-task-manager.desktop"
echo 'StartupWMClass=TaskManagerQt6' >> "$tmp/classic-task-manager.desktop"
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$tmp/classic-task-manager.desktop"; fi
if [[ -n "$shortcut" ]]; then
    if command -v gio >/dev/null; then
        write_desktop "gio launch $(exec_path "$entry")" > "$tmp/shortcut"
    else
        write_desktop "$(exec_path "$bin/taskmgr")" > "$tmp/shortcut"
    fi
    chmod 755 "$tmp/shortcut"
fi
# Resolve the installation directory once, even for callers with an isolated HOME.
printf '#!/bin/bash\n%s\nexec %q "$@"\n' "$marker" "$target/taskmgr" > "$tmp/taskmgr"
printf '#!/bin/bash\n%s\nexec %q "$@"\n' "$terminal" "$target/wintop" > "$tmp/wintop"
chmod 755 "$tmp/taskmgr" "$tmp/wintop"
chmod 644 "$tmp/classic-task-manager.desktop"

# Preserve the old profile for rollback. Only import recognized preferences once.
profile="$conf/TaskManagerQt6.conf"
if [[ ! -e "$profile" && ! -L "$profile" && -f "$conf/TaskManager.conf" ]]; then
    awk '
        /^\[General\]$/ {general=1; print; next}
        /^\[columns\]$/ {general=0; columns=1; print; next}
        /^\[/ {general=columns=0}
        general && /^(top|minSwitch|trayHide|kernelThreads|kernelTimes|allUsers|perCore|networkLocal|virtual|tab|geometry|update)=/ {
            sub(/^update=/,"speed=");print
        }
        columns && /^(Applications-v2|Drives|GPU|Network%20Applications|Networking|Processes|Services|Users)=/ {
            sub(/^Applications-v2=/,"Applications="); print
        }
    ' "$conf/TaskManager.conf" > "$tmp/settings"
fi
replace() {
    local next=$1 dest=$2 old="$backup/$3"
    if [[ -e "$dest" ]]; then mv -T -- "$dest" "$old"; fi
    placed+=("$dest")
    saved+=("$old")
    if [[ -n "$next" ]]; then mv -T -- "$next" "$dest"; fi
}
if [[ ! -d "$target" ]] || ! diff -qr "$target" "$stage" >/dev/null; then
    replace "$stage" "$target" ClassicTaskManager
fi
replace "$tmp/taskmgr" "$bin/taskmgr" taskmgr
replace "$tmp/wintop" "$bin/wintop" wintop
replace "$tmp/classic-task-manager.desktop" "$entry" classic-task-manager.desktop
if [[ -n "$shortcut" ]]; then replace "$tmp/shortcut" "$shortcut" 'Task Manager.desktop'; fi
if [[ -n "$retire" ]]; then replace '' "$retire" wintop-python; fi
if [[ -f "$tmp/settings" ]]; then replace "$tmp/settings" "$profile" settings; fi
"$bin/wintop" --version >/dev/null
done_install=true
if [[ -n "$shortcut" ]] && command -v gio >/dev/null; then
    gio set "$shortcut" metadata::trusted true 2>/dev/null || true
fi
if command -v update-desktop-database >/dev/null; then update-desktop-database "$data" || true; fi
printf 'Installed %s and %s\n' "$bin/taskmgr" "$bin/wintop"
if rmdir "$backup" 2>/dev/null; then :; else printf 'Previous installation saved in %s\n' "$backup"; fi
