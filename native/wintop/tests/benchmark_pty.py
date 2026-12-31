"""Linux ABBA comparison of the live logical-CPU screens. Discards all screen data.

Run with /usr/bin/python3 -B tests/benchmark_pty.py /path/to/release/wintop
The listed counters include the monitored process's threads, excluding child processes.
"""

import argparse
import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from ctm_reference import load_reference

ROOT = load_reference()


def counters(pid):
    proc = Path("/proc") / str(pid)
    stat = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
    result = {"cpu_s": (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")}
    for name, value in (
        line.split(":") for line in (proc / "io").read_text().splitlines()
    ):
        if name in ("rchar", "wchar", "syscr", "syscw", "read_bytes", "write_bytes"):
            result[name] = int(value)
    for line in (proc / "status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            result["peak_rss_kib"] = int(line.split()[1])
    return result


def capture(fd, duration):
    end = time.monotonic() + duration
    size = bursts = 0
    last = 0
    while True:
        timeout = end - time.monotonic()
        if timeout <= 0 or not select.select([fd], [], [], timeout)[0]:
            return size, bursts
        data = os.read(fd, 65536)
        if not data:
            raise RuntimeError("Terminal closed unexpectedly")
        size += len(data)
        now = time.monotonic()
        if now - last > 0.5:
            bursts += 1
        last = now


def benchmark(label, command, seconds):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 44, 125, 0, 0))
    env = dict(os.environ, TERM="xterm-256color", LC_ALL="C.UTF-8")
    env.pop("NO_COLOR", None)
    with subprocess.Popen(
        command + ["--logical", "--interval", "1"],
        cwd=ROOT,
        env=env,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        start_new_session=True,
    ) as proc:
        os.close(slave)
        try:
            capture(master, 2)
            before = counters(proc.pid)
            start = time.monotonic()
            size, bursts = capture(master, seconds)
            elapsed = time.monotonic() - start
            after = counters(proc.pid)
            if bursts < seconds * 0.8:
                raise RuntimeError(
                    f"Only {bursts} terminal update bursts in {seconds} seconds"
                )
            os.write(master, b"q")
            if proc.wait(timeout=5):
                raise RuntimeError(f"{label} exited with status {proc.returncode}")
        finally:
            if proc.poll() is None:
                proc.kill()
            os.close(master)
    result = {
        k: round(v - before[k], 3) for k, v in after.items() if k != "peak_rss_kib"
    }
    return dict(
        implementation=label,
        seconds=round(elapsed, 3),
        pty_bytes=size,
        bursts=bursts,
        peak_rss_kib=after["peak_rss_kib"],
        **result,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("binary", type=Path)
    ap.add_argument("--seconds", type=int, default=20)
    args = ap.parse_args()
    commands = {
        "python": [sys.executable, "-B", "wintop.py"],
        "rust": [args.binary.resolve()],
    }
    for name in ("python", "rust", "rust", "python"):
        print(json.dumps(benchmark(name, commands[name], args.seconds)), flush=True)
