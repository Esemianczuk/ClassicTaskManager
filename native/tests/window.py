"""Exercise window ownership on the real platform backend against our own child.
Run under an isolated test session. Only targets the process launched here.
"""

import ctypes as c
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def hidden_child(child, sample, minimized):
    # An SSH desktop may never mark top-level windows visible. In this explicit
    # test mode check only the child's OS handle, identity and show state.
    # This cannot verify the Applications list in an interactive session.
    ui = c.windll.user32
    handles = []

    @c.WINFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)
    def collect(hwnd, _):
        pid = c.c_ulong()
        h = c.c_void_p(hwnd)
        ui.GetWindowThreadProcessId(h, c.byref(pid))
        if pid.value == child.pid and child.poll() is None:
            title = c.create_unicode_buffer(128)
            ui.GetWindowTextW(h, title, 128)
            if title.value == "Task Manager" and bool(ui.IsIconic(h)) == minimized:
                handles.append(hwnd)
        return 1

    ui.EnumWindows(collect, 0)
    owner = next((r for r in sample["processes"] if r["pid"] == child.pid), None)
    if len(handles) == 1 and owner and owner["start"]:
        return {"pid": child.pid, "xid": handles[0], "start": owner["start"]}
    return None


def test(library, desktop):
    lib = c.CDLL(str(library.resolve(strict=True)))
    ptr = c.c_void_p
    for key, result, args in [
        ("new", ptr, []),
        ("sample", ptr, [ptr]),
        ("free", None, [ptr]),
        ("release", None, [ptr]),
        ("action", ptr, [c.c_char_p]),
    ]:
        f = getattr(lib, "ctm_" + key)
        f.argtypes, f.restype = args, result

    def take(raw):
        assert raw
        try:
            return json.loads(c.string_at(raw))
        finally:
            lib.ctm_release(raw)

    handle = lib.ctm_new()
    assert handle
    p = subprocess.Popen(
        [
            str(desktop.resolve(strict=True)),
            "--isolated",
            "--logical",
            "--tab",
            "performance",
        ]
    )
    try:
        hidden = sys.platform == "win32" and os.getenv("CTM_TEST_HIDDEN_DESKTOP") == "1"

        def wait(minimized):
            end = time.monotonic() + 10
            while time.monotonic() < end:
                assert p.poll() is None, ("desktop exited", p.returncode)
                s = take(lib.ctm_sample(handle))
                if hidden and (window := hidden_child(p, s, minimized)):
                    return window
                for w in s["windows"]:
                    if (
                        w.get("pid") == p.pid
                        and w.get("verified")
                        and bool(w.get("minimized")) == minimized
                    ):
                        assert w["start"] and w["root_pid"] and w["rss"] > 0
                        return w
                time.sleep(0.2)
            raise AssertionError(f"did not observe owned window, minimized={minimized}")

        row = wait(False)

        def send(command, stale=False):
            assert p.poll() is None and row["pid"] == p.pid
            op = dict(row, op="window", action=command, start=row["start"] + int(stale))
            result = take(lib.ctm_action(json.dumps(op).encode()))
            assert result["ok"] != stale, command

        send("validate", stale=True)
        send("validate")
        print(
            "Verified hidden window identity"
            if hidden
            else "Verified application totals and identity",
            flush=True,
        )
        send("minimize")
        wait(True)
        print("Minimized", flush=True)
        send("restore")
        wait(False)
        print("Restored", flush=True)
        send("close")
        assert p.wait(timeout=10) == 0
        print("Closed cleanly")
    finally:
        lib.ctm_free(handle)
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=5)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Enable assertions before running")
    test(*map(Path, sys.argv[1:]))
