#!/usr/bin/python3
"""Install or update the terminal-only application for the current user."""

import hashlib
import json
import os
import shlex
import tempfile
from pathlib import Path

from elevation import HELPER_HASH

FILES = (
    "LICENSE",
    "README.md",
    "app_usage.py",
    "blockinfo.py",
    "columns.py",
    "elevation.py",
    "gpu.py",
    "netapps.py",
    "processes.py",
    "socketstats.py",
    "system_info.py",
    "temperatures.py",
    "wincanvas.py",
    "wincommands.py",
    "windows.py",
    "winlist.py",
    "winmon.py",
    "winplots.py",
    "winpopup.py",
    "wintop.py",
)
MARKER = "# wintop user installation"
_MANIFEST = "# Installed SHA-256 "


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _put(path, data, mode=0o644):
    """Write beside the destination so the final rename stays atomic."""
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.chmod(mode)
        staged.replace(path)


def _wrapper(target, hashes):
    # Keep the update manifest in the launcher. There is no hidden state file.
    manifest = json.dumps(hashes, sort_keys=True, separators=(",", ":"))
    return (
        f"#!/bin/sh\n{MARKER}\n{_MANIFEST}{manifest}\n"
        f'exec /usr/bin/python3 -s -B {shlex.quote(str(target / "wintop.py"))} "$@"\n'
    ).encode()


def _check_existing(target, launcher):
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise SystemExit(f"Refusing to replace {target}.")
    if launcher.is_symlink() or (launcher.exists() and not launcher.is_file()):
        raise SystemExit(f"Refusing to replace {launcher}.")
    if not launcher.exists():
        if target.exists() and any(target.iterdir()):
            raise SystemExit(f"Unrecognized installation at {target}. No files changed.")
        return {}

    previous = launcher.read_bytes()
    try:
        encoded = previous.splitlines()[2].removeprefix(_MANIFEST.encode())
        hashes = json.loads(encoded)
        if not isinstance(hashes, dict) or _wrapper(target, hashes) != previous:
            raise ValueError
    except (IndexError, ValueError):
        raise SystemExit(
            f"Refusing to overwrite an unrelated or modified launcher at {launcher}."
        ) from None
    return hashes


def install():
    if os.geteuid() == 0:
        raise SystemExit("Run this installer as your regular user.")
    source = Path(__file__).resolve().parent
    home = Path.home()
    target = home / "Applications" / "wintop"
    launcher = home / ".local" / "bin" / "wintop"

    # Validate the entire source and every destination before changing any file.
    package = {name: (source / name).read_bytes() for name in FILES}
    hashes = {name: _digest(data) for name, data in package.items()}
    if hashes["processes.py"] != HELPER_HASH:
        raise SystemExit("The process action helper does not match this release.")
    previous = _check_existing(target, launcher)
    pending = []
    for name, data in package.items():
        path = target / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(f"Refusing to replace {path}.")
        if path.is_file():
            current = _digest(path.read_bytes())
            if current == hashes[name]:
                continue
            if current != previous.get(name):
                raise SystemExit(f"Refusing to overwrite a modified or unrelated file at {path}.")
        pending.append((path, data))

    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    for path, data in pending:
        _put(path, data)
    _put(launcher, _wrapper(target, hashes), mode=0o755)
    print(f"Installed {len(package)} files in {target}")
    print(launcher)


if __name__ == "__main__":
    install()
