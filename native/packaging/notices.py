"""Collect dependency credits offline from the resolved Cargo sources."""

import json
import subprocess
import sys
from pathlib import Path


def notices():
    data = json.loads(
        subprocess.check_output(
            ["cargo", "metadata", "--locked", "--offline", "--format-version=1"],
            cwd=Path(__file__).resolve().parents[1],
        )
    )
    for package in sorted(data["packages"], key=lambda p: p["name"]):
        if not package["source"]:
            continue
        name = package["name"]
        root = Path(package["manifest_path"]).parent
        yield f"\n{'=' * 72}\n{name} {package['version']}    {package['license'] or ''}\n"
        yield (package["repository"] or f"https://crates.io/crates/{name}") + "\n"
        yield ", ".join(package["authors"]) + "\n"
        files = [
            f
            for f in sorted(root.iterdir())
            if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))
        ]
        if name == "libdbus-sys":
            files.append(root / "vendor/dbus/COPYING")
        for f in files:
            if f.is_file():
                yield "\n" + f.name + "\n" + f.read_text(errors="replace") + "\n"


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(
        "License inventory for all targets in Cargo.lock\n" + "".join(notices())
    )
