"""Check a relocated build using only public runtime interfaces.

Usage: python3 smoke.py path/to/ctm_core_library path/to/wintop
Logs counts only, never titles, processes, addresses or device IDs.
"""

import ctypes as ffi
import json
import subprocess
import sys
import time
from pathlib import Path


def smoke(library, wintop):
    api = ffi.CDLL(str(library.resolve(strict=True)))
    ptr = ffi.c_void_p
    for key, result, args in [
        ("new", ptr, []),
        ("sample", ptr, [ptr]),
        ("free", None, [ptr]),
        ("release", None, [ptr]),
    ]:
        f = getattr(api, "ctm_" + key)
        f.argtypes, f.restype = args, result
    monitor = api.ctm_new()
    assert monitor
    try:
        for i in range(3):
            if i:
                time.sleep(1)
            raw = api.ctm_sample(monitor)
            assert raw
            try:
                data = json.loads(ffi.string_at(raw))
            finally:
                api.ctm_release(raw)
            assert len(data["cpu"]) == len(data["cpu_ids"]) + 1
            assert data["processes"] and data["mem"]["MemTotal"] > 0
        print({k: len(v) for k, v in data.items() if isinstance(v, list)})
        print("Verified windows", sum(bool(w.get("verified")) for w in data["windows"]))
        print(
            "Processes with identity",
            sum(bool(p.get("start")) for p in data["processes"]),
        )
        print(
            "CPUs with kernel samples",
            sum(isinstance(r[1], (float, int)) for r in data["cpu"][1:]),
        )
        for field in ("model", "read_rate", "write_rate", "iops", "busy", "temp"):
            print(
                "Disks reporting",
                field,
                sum(d.get(field) is not None for d in data["disks"]),
            )
        assert all(0 < t["celsius"] <= 150 for t in data["temperatures"])
    finally:
        api.ctm_free(monitor)
    for page in [
        "applications",
        "processes",
        "services",
        "performance",
        "networking",
        "adapters",
        "users",
        "gpu",
        "drives",
    ]:
        screen = subprocess.check_output(
            [
                str(wintop.resolve(strict=True)),
                "--tab",
                page,
                "--once",
                "--ascii",
                "--width",
                "120",
                "--height",
                "36",
            ],
            timeout=20,
        )
        assert len(screen.splitlines()) == 36 and screen.isascii(), page
    print("Passed all nine ASCII views")


if __name__ == "__main__":
    smoke(*map(Path, sys.argv[1:]))
