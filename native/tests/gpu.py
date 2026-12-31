"""Linux opt-in NVML and control test for a disposable CUDA context. No kernels."""

import ctypes as c
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from test_gpu_actions import _CHILD


def exercise(library):
    lib = c.CDLL(str(library.resolve(strict=True)))
    ptr = c.c_void_p
    for name, args, result in [
        ("new", [], ptr),
        ("free", [ptr], None),
        ("release", [ptr], None),
        ("sample", [ptr], ptr),
        ("action", [c.c_char_p], ptr),
    ]:
        f = getattr(lib, "ctm_" + name)
        f.argtypes = args
        f.restype = result

    def take(raw):
        assert raw
        try:
            return json.loads(c.string_at(raw))
        finally:
            lib.ctm_release(raw)

    m = lib.ctm_new()
    assert m
    p = subprocess.Popen(
        [sys.executable, "-B", "-c", _CHILD, str(os.getpid())],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert (
            select.select([p.stdout], [], [], 12)[0]
            and p.stdout.readline().strip() == "ready"
        )

        def child():
            if p.poll() is not None:
                raise RuntimeError("test child exited")
            fields = Path(f"/proc/{p.pid}/stat").read_text().rsplit(") ", 1)[1].split()
            if int(fields[1]) != os.getpid():
                raise RuntimeError("not our child")
            return int(fields[19]), fields[0]

        tick, _ = child()
        for _ in range(15):
            s = take(lib.ctm_sample(m))
            row = next(
                (x for x in s["processes"] if x["pid"] == p.pid and x["start"] == tick),
                None,
            )
            if (
                row
                and row.get("vram", 0)
                and any(str(p.pid) in g["processes"] for g in s["gpus"])
            ):
                break
            time.sleep(0.2)
        else:
            raise AssertionError("CUDA client not reported")
        for op in ("suspend", "resume", "kill"):
            if child()[0] != tick:
                raise RuntimeError("child identity changed")
            req = {"op": op, "pid": p.pid, "start": tick}
            response = take(lib.ctm_action(json.dumps(req).encode()))
            assert response["ok"], op
            if op == "kill":
                assert p.wait(timeout=5) == -signal.SIGKILL
                break
            for _ in range(100):
                if (child()[1] == "T") == (op == "suspend"):
                    break
                time.sleep(0.02)
            else:
                raise AssertionError(op)
        print("Verified GPU client attribution, VRAM, suspend, resume and termination")
    finally:
        lib.ctm_free(m)
        if p.poll() is None:
            p.kill()
            p.wait(timeout=5)


if __name__ == "__main__":
    if os.getenv("CTM_GPU_ACTION_TEST") != "1" or not __debug__:
        sys.exit("Requires CTM_GPU_ACTION_TEST=1 and enabled assertions")
    exercise(Path(sys.argv[1]))
