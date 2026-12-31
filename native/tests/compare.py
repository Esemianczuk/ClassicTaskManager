"""Linux ABBA comparison using the current checkout and release artifacts.

The sampler benchmark includes ownership attribution, GPU, services, windows,
icons and sensors. The Rust result includes serialization through the Qt ABI.
No snapshots or client identifiers are written to disk.
"""

import argparse
import ctypes as C
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TARGET = Path(os.getenv("CARGO_TARGET_DIR", ROOT / "native/target")).resolve()
LIB = TARGET / "release/libctm_core.so"


def sampler(kind, seconds):
    if kind == "Python":
        import taskmgr
        import winmon

        _app = taskmgr.start_app()
        monitor = winmon.Monitor(icons=True)
        read = monitor.sample
        close = monitor.close
        check = lambda x: x
    else:
        api = C.CDLL(str(LIB))
        for name, args, result in (
            ("new", [], C.c_void_p),
            ("sample", [C.c_void_p], C.c_void_p),
            ("release", [C.c_void_p], None),
            ("free", [C.c_void_p], None),
        ):
            f = getattr(api, "ctm_" + name)
            f.argtypes, f.restype = args, result
        handle = api.ctm_new()
        assert handle

        def read():
            p = api.ctm_sample(handle)
            try:
                return C.string_at(p)
            finally:
                api.ctm_release(p)

        check = json.loads
        close = lambda: api.ctm_free(handle)
    try:
        samples = []
        due = time.monotonic()
        for i in range(seconds + 2):
            time.sleep(max(0, due - time.monotonic()))
            due += 1
            started = time.perf_counter()
            usage = time.process_time()
            snapshot = read()
            cpu = (time.process_time() - usage) * 1000.0
            elapsed = (time.perf_counter() - started) * 1000.0
            data = check(snapshot)
            counts = {
                k: len(data[k])
                for k in (
                    "processes",
                    "net_apps",
                    "services",
                    "users",
                    "windows",
                    "disks",
                    "cpu_ids",
                    "temperatures",
                    "gpus",
                    "net",
                )
            }
            assert counts["processes"] and counts["cpu_ids"]
            counts["verified_windows"] = sum(
                1 for v in data["windows"] if v.get("verified")
            )
            if i >= 2:
                samples.append(dict(wall_ms=elapsed, cpu_ms=cpu, **counts))
            del snapshot, data
        return samples
    finally:
        close()


def python_gui():
    assert os.getenv("CTM_BENCH_XVFB") == "1"

    import taskmgr

    class Isolated(taskmgr.TaskManager):
        def build_tray(self):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        _app = taskmgr.start_app()
        settings = taskmgr.QSettings(
            str(Path(tmp) / "benchmark.ini"), taskmgr.QSettings.IniFormat
        )
        settings.setValue("perCore", True)
        settings.setValue("tab", 3)
        settings.setValue("update", 1000)
        w = Isolated(settings)
        w.show()
        _app.exec_()


def stats(pid):
    root = Path("/proc") / str(pid)
    times = (root / "stat").read_text().rsplit(") ", 1)[1].split()
    cpu = (int(times[11]) + int(times[12])) / os.sysconf("SC_CLK_TCK")
    high = int((root / "status").read_text().split("VmHWM:")[1].split()[0])
    return cpu, high


def desktop(kind, seconds, gui):
    if (
        os.getenv("CTM_BENCH_XVFB") != "1"
        or not os.getenv("DISPLAY")
        or os.getenv("DISPLAY") == ":0"
    ):
        sys.exit("Use an isolated Xvfb display with CTM_BENCH_XVFB=1")
    command = (
        [str(gui), "--isolated", "--logical", "--tab", "performance"]
        if kind == "Native"
        else [sys.executable, "-B", __file__, "--reference"]
    )
    proc = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(2)
        assert proc.poll() is None
        xid = subprocess.check_output(
            ["xdotool", "search", "--onlyvisible", "--pid", str(proc.pid)], text=True
        ).splitlines()[0]
        geometry = subprocess.check_output(
            ["xdotool", "getwindowgeometry", "--shell", xid], text=True
        )
        dims = [s for s in geometry.splitlines() if s.startswith(("WIDTH=", "HEIGHT="))]
        assert dims == ["WIDTH=823", "HEIGHT=603"], dims
        start = stats(proc.pid)[0]
        time.sleep(seconds)
        end, hwm = stats(proc.pid)
        subprocess.run(["wmctrl", "-ic", hex(int(xid))], check=True)
        assert proc.wait(timeout=5) == 0
        return {"cpu_s": end - start, "peak_rss_kib": hwm}
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reference", action="store_true")
    ap.add_argument("--child", choices=["Python", "Native"])
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--gui", type=Path)
    args = ap.parse_args()
    if args.reference:
        python_gui()
        return
    if args.child:
        print(json.dumps(sampler(args.child, args.seconds)))
        return
    all_rows = {"Python": [], "Native": []}
    for kind in ("Python", "Native", "Native", "Python"):
        if args.gui:
            measurements = [desktop(kind, args.seconds, args.gui)]
        else:
            measurements = json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-B",
                        __file__,
                        "--child",
                        kind,
                        "--seconds",
                        str(args.seconds),
                    ],
                    text=True,
                )
            )
        all_rows[kind].extend(measurements)
        print(
            json.dumps({"implementation": kind, "measurements": measurements}),
            flush=True,
        )
    result = {}
    for name, rows in all_rows.items():
        result[name] = {
            k: round(statistics.mean(r[k] for r in rows), 3) for k in rows[0]
        }
        if not args.gui:
            times = [r["wall_ms"] for r in rows]
            result[name]["p50_ms"] = round(statistics.median(times), 3)
            result[name]["p95_ms"] = round(
                statistics.quantiles(times, n=20, method="inclusive")[18], 3
            )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
