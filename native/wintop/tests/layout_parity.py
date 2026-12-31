"""Replay the original test snapshot through both renderers and compare cells.

From native/wintop run python3 -B tests/layout_parity.py with Cargo on PATH.
The fixture contains only synthetic records from the original regression suite.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from ctm_reference import load_reference

load_reference()
from test_wintop_network import scoped, sensor
from wincanvas import _PALETTE

# isort: split
from wintop import Wintop

s = scoped()
s["temperatures"] = [
    sensor("CPU Tctl", 60, "cpu"),
    sensor("GPU 0", 32, "gpu"),
    sensor("Drive", 86, "drive"),
]
s["disks"][0]["temp"] = 86
s["windows"] = [
    {
        "title": "Example document",
        "status": "Running",
        "pid": 101,
        "start": 102,
        "xid": 9,
        "cpu": 6.2,
        "rss": 456000,
        "gpu": 1,
        "vram": 128000,
    }
]
s["services"] = [
    {
        "name": "sample",
        "scope": "User",
        "unit": "sample.service",
        "description": "Example daemon",
        "status": "Running",
        "pid": 101,
    }
]
s["users"] = [
    {
        "name": "demo",
        "sid": "2",
        "uid": 1000,
        "leader": 101,
        "kind": "x11",
        "status": "Active",
        "seat": "seat0",
    }
]
s["gpus"][0]["processes"][102] = {"gpu": 87, "used": 2147483648, "type": "C"}
frames = []
for basic in (False, True):
    for page in range(9):
        for logical in [False, True] if page == 3 else [False]:
            app = Wintop(page, ascii=basic, logical=logical)
            for _ in range(4):
                app.apply(s)
            for w, h in [(58, 16), (80, 24), (122, 40), (132, 33), (224, 52)]:
                screen = app.draw(w, h)
                style = [
                    [
                        *_PALETTE[key][:2],
                        key
                        in {
                            "title",
                            "bold",
                            "tab",
                            "key",
                            "warning",
                            "active",
                            "title_icon",
                        }
                        or key.startswith(("cool", "warm", "hot")),
                    ]
                    for row in screen.attrs
                    for key in row
                ]
                frames.append(
                    {
                        "width": w,
                        "height": h,
                        "page": page,
                        "ascii": basic,
                        "logical": logical,
                        "lines": screen.lines(),
                        "style": style,
                    }
                )

with tempfile.TemporaryDirectory() as temp:
    expected = Path(temp) / "reference.json"
    expected.write_text(json.dumps({"sample": s, "frames": frames}))
    result = subprocess.run(
        [
            "cargo",
            "test",
            "-p",
            "wintop",
            "--quiet",
            "--",
            "--ignored",
            "--exact",
            "tests::reference_layout",
            "--nocapture",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        env=dict(os.environ, WINTOP_REFERENCE=str(expected)),
    )
    sys.exit(result.returncode)
