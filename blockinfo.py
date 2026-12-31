"""Linux disk counters shared by the desktop and terminal interfaces."""

import re
import time
from pathlib import Path


def _read(path):
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _pressure():
    # PSI "some" measures the share of time at least one task stalled on I/O.
    for row in _read(Path("/proc/pressure/io")).splitlines():
        if row.startswith("some "):
            for token in row.split()[1:]:
                if token.startswith("avg10="):
                    try:
                        value = float(token[6:])
                    except ValueError:
                        return None
                    return value if 0 <= value <= 100 else None
    return None


def _clean_model(raw):
    model = " ".join(raw.split())
    if not re.fullmatch(r"[a-zA-Z0-9 _+#().,-]{1,120}", model):
        return ""
    if re.search(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-", model):
        return ""
    return model


def _model(disk):
    # Some SCSI model fields stop at 16 bytes. Use only the cached model
    # field from udev when it extends the kernel value for this device.
    short = _clean_model(_read(disk / "device" / "model"))
    device = _read(disk / "dev")
    if re.fullmatch(r"[0-9]+:[0-9]+", device):
        try:
            with Path("/run/udev/data", "b" + device).open("rb") as cache:
                for record in cache:
                    if record.startswith(b"E:ID_MODEL="):
                        raw = record[len(b"E:ID_MODEL=") :].decode("ascii", errors="replace")
                        full = _clean_model(raw)
                        if full and full != short:
                            if not short or not full.startswith(short):
                                full = full.replace("_", " ")
                            if full.startswith(short):
                                return full
                        break
        except OSError:
            pass
    return short or "—"


def _devices():
    # sysfs size and diskstats sectors are always in units of 512 bytes,
    # independent of the logical and physical sector sizes of the hardware.
    try:
        entries = sorted(Path("/sys/block").iterdir())
    except OSError:
        return
    for disk in entries:
        name = disk.name
        if name.startswith(("loop", "ram", "zram", "sr", "dm-", "md")):
            continue
        if not (disk / "device").is_dir():
            continue
        try:
            capacity = int(_read(disk / "size")) * 512
            counters = tuple(map(int, _read(disk / "stat").split()[:11]))
        except ValueError:
            continue
        if capacity <= 0 or len(counters) != 11:
            continue
        if name.startswith("nvme"):
            kind = "NVMe"
        else:
            rotating = _read(disk / "queue" / "rotational")
            kind = {"0": "SSD", "1": "HDD"}.get(rotating, "Disk")
        # The model is cached by the kernel. Never request device serials,
        # query SMART, walk mounts or open a block device.
        yield name, _model(disk), kind, capacity, _read(disk / "diskseq"), counters


class DriveMonitor:
    """One instance per sampler. Rates use monotonic time between real reads."""

    def __init__(self):
        self._previous = {}
        self.pressure = None

    def sample(self):
        now = time.monotonic()
        self.pressure = _pressure()
        current = {}
        rows = []
        for name, model, kind, capacity, sequence, counts in _devices():
            # diskseq changes when Linux reuses a device name after hotplug.
            key = name, sequence, model, capacity
            baseline = self._previous.get(key)
            current[key] = now, counts
            row = {
                "name": name,
                "model": model,
                "type": kind,
                "capacity": capacity,
                "read": counts[2] * 512,
                "write": counts[6] * 512,
                "inflight": counts[8],
                "read_rate": None,
                "write_rate": None,
                "reads": None,
                "writes": None,
                "iops": None,
                "busy": None,
                "queue": None,
                "latency": None,
                "read_ms": None,
                "write_ms": None,
            }
            rows.append(row)
            if baseline is None:
                continue
            then, before = baseline
            dt = now - then
            delta = tuple(v - old for v, old in zip(counts, before))
            # Field 8 is a gauge and can legitimately decrease.
            if dt <= 0 or any(delta[i] < 0 for i in (0, 2, 3, 4, 6, 7, 9, 10)):
                continue
            ios = delta[0] + delta[4]
            row.update(
                read_rate=delta[2] * 512 / dt,
                write_rate=delta[6] * 512 / dt,
                reads=delta[0] / dt,
                writes=delta[4] / dt,
                iops=ios / dt,
                busy=min(100.0, delta[9] / (10 * dt)),
                queue=delta[10] / (1000 * dt),
                latency=(delta[3] + delta[7]) / ios if ios else None,
                read_ms=delta[3] / delta[0] if delta[0] else None,
                write_ms=delta[7] / delta[4] if delta[4] else None,
            )
        self._previous = current
        return rows
