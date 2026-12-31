#!/usr/bin/python3
"""Install a private, self-contained copy of this app and user-level shortcuts."""

import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from elevation import HELPER_HASH

source = Path(__file__).resolve().parent
home = Path.home()
target = home / "Applications" / "ClassicTaskManager"
launcher = home / ".local" / "bin" / "taskmgr"
desktop_path = Path(subprocess.check_output(["xdg-user-dir", "DESKTOP"], text=True).strip())
app_entry = home / ".local/share/applications/classic-task-manager.desktop"
shortcut = desktop_path / "Task Manager.desktop"
marker = "# ClassicTaskManager user installation"
stamp = target / ".classic-task-manager-install"
files = (
    "actions.py",
    "app_usage.py",
    "blockinfo.py",
    "columns.py",
    "drives.py",
    "elevation.py",
    "LICENSE",
    "charts.py",
    "classic.py",
    "dialogs.py",
    "family.py",
    "gpu.py",
    "netapps.py",
    "networking.py",
    "processes.py",
    "properties.py",
    "resources.py",
    "sampling.py",
    "socketstats.py",
    "system_info.py",
    "tables.py",
    "taskmgr.py",
    "temperatures.py",
    "windows.py",
    "winmon.py",
    "taskmgr.png",
    "README.md",
)


def put(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.chmod(mode)
        staged.replace(path)


def install():
    if os.geteuid() == 0:
        raise SystemExit("Run this installer as your desktop user.")
    if target.is_symlink() or (
        target.exists()
        and (stamp.is_symlink() or not stamp.is_file() or stamp.read_bytes() != marker.encode())
    ):
        raise SystemExit(f"Unrecognized installation at {target}. No files changed.")
    for name in files:
        path = target / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(f"Refusing to replace an unexpected path at {path}.")
    use_shortcut = desktop_path != home and desktop_path.is_dir()
    for path in [app_entry, launcher] + ([shortcut] if use_shortcut else []):
        if path.is_symlink() or (path.exists() and marker not in path.read_text(errors="replace")):
            raise SystemExit(f"Refusing to overwrite an unrelated file at {path}.")
    package = {name: (source / name).read_bytes() for name in files}
    if hashlib.sha256(package["processes.py"]).hexdigest() != HELPER_HASH:
        raise SystemExit("The process action helper does not match this release.")
    entry = f"""[Desktop Entry]
{marker}
Type=Application
Name=Task Manager
GenericName=Classic Task Manager
Comment=Manage windows, processes, CPU, memory and NVIDIA GPU workloads
Exec="{launcher}"
Icon={target / "taskmgr.png"}
Terminal=false
StartupNotify=false
StartupWMClass=ClassicTaskManager
Categories=System;Monitor;
Keywords=taskmgr;process;kill;tree;GPU;CPU;memory;monitor;performance;
"""
    script = f"""#!/bin/sh
{marker}
export BAMF_DESKTOP_FILE_HINT={shlex.quote(str(app_entry))}
exec /usr/bin/python3 -s -B {shlex.quote(str(target / "taskmgr.py"))} "$@"
"""
    with tempfile.TemporaryDirectory() as tmp:
        test = Path(tmp) / "classic-task-manager.desktop"
        test.write_text(entry)
        subprocess.run(["desktop-file-validate", str(test)], check=True)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    put(stamp, marker.encode())
    for name, data in package.items():
        put(target / name, data)
    put(launcher, script.encode(), 0o755)
    put(app_entry, entry.encode())
    if use_shortcut:
        # A second desktop file claiming the same WM class produces two dock icons.
        # Route the desktop shortcut through the canonical application launcher.
        desktop_entry = entry.replace("StartupWMClass=ClassicTaskManager\n", "")
        if shutil.which("gio"):
            desktop_entry = desktop_entry.replace(f'Exec="{launcher}"', f'Exec=gio launch "{app_entry}"')
        put(shortcut, desktop_entry.encode(), 0o755)
        if shutil.which("gio"):
            result = subprocess.run(
                ["gio", "set", str(shortcut), "metadata::trusted", "true"], check=False
            )
            if result.returncode:
                print("Desktop trust unavailable. Use the Applications menu or taskmgr.")
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(app_entry.parent)], check=True)
    print(f"Installed {len(package)} files in {target}")
    print(launcher, app_entry, sep="\n")
    if use_shortcut:
        print(shortcut)


if __name__ == "__main__":
    install()
