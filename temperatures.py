"""Read-only Linux temperatures for the desktop and terminal monitors.

Read existing hwmon channels, optional thermal-zone fallbacks, current GPU
samples, and fresh cached SMART attributes. Never open a block device, issue
a SMART command, or request that a service refresh hardware information.
"""

import math
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

_KINDS = ("cpu", "gpu", "memory", "drive", "network", "board", "other")
_COMPACT = dict(zip(_KINDS, ("CPU", "GPU", "RAM", "Disk", "NIC", "Board", "Sensor")))
_DISK = re.compile(r"(?:[hsv]d[a-z]+|nvme\d+(?:c\d+)?n\d+)")
_SERVICE = "org.freedesktop.UDisks2"
_MAX_AGE = 900
_REFRESH = 30


def band(celsius):
    """Display colors only. These are not hardware-specific limits."""
    return "cool" if celsius < 60 else "warm" if celsius < 80 else "hot"


def highlights(rows):
    """Choose actual rows for a compact overview, preserving source metadata."""

    def rank(row):
        label = row["name"].lower()
        primary = row["kind"] == "cpu" and re.search(r"tctl|package|tdie|x86_pkg", label)
        return bool(primary), row["celsius"]

    selected = []
    for kind in _KINDS:
        row = max((r for r in rows if r["kind"] == kind), key=rank, default=None)
        if row:
            selected.append(row)
        if len(selected) == 2:
            break
    return selected


def summary(rows, ascii=False):
    unit = "C" if ascii else "°C"
    return "   ".join(f"{_COMPACT[r['kind']]} {r['celsius']:.0f}{unit}" for r in highlights(rows))


def attach_drives(disks, rows):
    """Match only the unique physical block name resolved while sampling."""
    counts = Counter(d["name"] for d in disks)
    choices = defaultdict(list)
    for row in rows:
        if row["kind"] == "drive" and row.get("disk") and row.get("primary", True):
            choices[row["disk"]].append(row)
    for disk in disks:
        disk.pop("temp", None)
        name = disk["name"]
        if counts[name] == 1 and len(choices[name]) == 1:
            disk["temp"] = choices[name][0]["celsius"]


def _read(path):
    try:
        return " ".join(path.read_text(encoding="utf-8", errors="replace").split())[:120]
    except OSError:
        return ""


def _real(path):
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _valid(value):
    # Sensor drivers use extreme out-of-range values for unconnected channels.
    return math.isfinite(value) and -50 <= value <= 150 and value != 0


def _input(path):
    try:
        value = int(_read(path)) / 1000.0
    except (ValueError, OverflowError):
        return None
    return value if _valid(value) else None


def _kind(driver, label):
    driver = driver.lower()
    text = f"{driver} {label.lower()}"
    if driver in ("nvme", "drivetemp"):
        return "drive"
    if driver in ("amdgpu", "nouveau", "nvidia", "i915", "xe") or "gpu" in text:
        return "gpu"
    if driver in ("spd5118", "jc42") or re.search(r"\b(?:dimm\d*|dram|ddr[345]?|ram)\b", text):
        return "memory"
    if re.search(r"\b(?:north[ _-]?bridge|south[ _-]?bridge|nb|pch|chipset|vrm|motherboard)\b", text):
        return "board"
    if driver in ("coretemp", "k10temp", "k8temp", "zenpower", "x86_pkg_temp", "cpu_thermal"):
        return "cpu"
    if re.search(r"\b(cpu|tctl|tdie|tccd\d+|package id \d+)\b", text):
        return "cpu"
    if re.match(r"(?:en[opsx]|eth\d|wlan|wlp|igc|ixgbe|e1000|mlx[45]|atlantic)", driver) or re.search(
        r"\b(?:phy|mac)\b", label.lower()
    ):
        return "network"
    if driver.startswith(("acpitz", "nct", "it8", "asus", "gigabyte", "pch", "dell_smm")):
        return "board"
    return "other"


def _physical(root):
    """Use sysfs topology, never model strings, idle status commands or serials."""
    disks = {}
    base = root / "block"
    if not base.is_dir():
        base = root / "class/block"
    for block in base.glob("*"):
        if not _DISK.fullmatch(block.name) or (block / "partition").exists():
            continue
        device = _real(block / "device")
        if device:
            disks[block.name] = (block, device, _read(block / "dev"), _read(block / "diskseq"))
    return disks


def _drive_match(device, disks):
    # Match the controller or the individual block device, not its PCI parent
    # (several unrelated devices can share the same parent).
    matches = [
        name
        for name, (block, parent, _, _) in disks.items()
        if device == parent or device == _real(block)
    ]
    return matches[0] if len(matches) == 1 else None


def _active(device):
    for path in (device / "power/runtime_status", device / "device/power/runtime_status"):
        if _read(path) not in ("", "active", "unsupported"):
            return False
    return _read(device / "state") not in ("offline", "suspended", "blocked", "quiesce", "dead")


def _in_flight(block):
    # Runtime-active SATA controllers can still have a sleeping disk behind
    # them. Only use drivetemp if that disk already has outstanding requests.
    try:
        return int(_read(block / "stat").split()[8]) > 0
    except (IndexError, ValueError):
        return False


def _hwmon(root, disks):
    base = root / "class/hwmon"
    for chip in sorted(base.glob("hwmon*")):
        driver = _read(chip / "name")
        if not driver:
            continue
        device = _real(chip / "device")
        if device is None:
            node = _real(chip)
            if node is None:
                continue
            device = node.parent.parent if node.parent.name == "hwmon" else node.parent
        disk = None
        if driver in ("nvme", "drivetemp"):
            disk = _drive_match(device, disks)
            if not _active(device):
                continue
            if driver == "drivetemp" and (not disk or not _in_flight(disks[disk][0])):
                continue

        # A device address survives hwmon renumbering. Do not use drive serials.
        address = device.name
        if not re.fullmatch(r"(?:[0-9a-f:.\-]+|nvme\d+|[hsv]d[a-z]+|thermal_zone\d+)", address):
            address = chip.name
        for path in sorted(chip.glob("temp[0-9]*_input")):
            channel = path.name.removesuffix("_input")
            if not re.fullmatch(r"temp[0-9]+", channel):
                continue
            if _read(chip / f"{channel}_fault") not in ("", "0"):
                continue
            if _read(chip / f"{channel}_enable") not in ("", "1"):
                continue
            if _read(chip / f"{channel}_type") == "0":
                continue
            label = _read(chip / f"{channel}_label")
            if label.lower() in ("disabled", "disconnected", "unused", "not connected"):
                continue
            celsius = _input(path)
            if celsius is None:
                continue
            kind = _kind(driver, label)
            label = re.sub(r" Temperature$", "", label, flags=re.IGNORECASE)
            prefix = {"cpu": "CPU", "network": driver, "drive": disk or address}.get(kind)
            if prefix and label.lower().startswith(prefix.lower() + " "):
                prefix = None
            name = f"{prefix} {label or channel}" if prefix else label or f"{driver} {channel}"
            if not label and driver in ("spd5118", "jc42"):
                name = f"{driver} {address}"
            row = {
                "id": f"hwmon:{driver}:{address}:{channel}",
                "name": name,
                "source": driver,
                "kind": kind,
                "celsius": celsius,
            }
            if disk:
                row["disk"] = disk
                row["primary"] = label.lower() == "composite" or (
                    channel == "temp1" and (not label or driver == "drivetemp")
                )
            yield row


def _zones(root, rows):
    # Some thermal drivers expose the same sensor as hwmon and a thermal zone.
    known = {row["source"].lower() for row in rows}
    has_cpu = any(row["kind"] == "cpu" for row in rows)
    for zone in sorted((root / "class/thermal").glob("thermal_zone*")):
        name = _read(zone / "type")
        kind = _kind(name, "")
        if not name or name.lower() in known or kind == "drive" or _read(zone / "mode") == "disabled":
            continue
        if kind == "cpu" and has_cpu:
            continue
        value = _input(zone / "temp")
        if value is not None:
            yield {
                "id": f"zone:{name}:{zone.name}",
                "name": name,
                "source": zone.name,
                "kind": kind,
                "celsius": value,
            }


def _managed_objects():
    """Read the running daemon's object cache without D-Bus auto-activation."""
    try:
        import dbus
    except ImportError:
        return {}
    try:
        bus = dbus.SystemBus(private=True)
        try:
            if not bus.name_has_owner(_SERVICE):
                return {}
            owner = bus.get_name_owner(_SERVICE)
            obj = bus.get_object(owner, "/org/freedesktop/UDisks2", introspect=False)
            manager = dbus.Interface(obj, "org.freedesktop.DBus.ObjectManager")
            return manager.GetManagedObjects(timeout=1.5)
        finally:
            bus.close()
    except (dbus.DBusException, OSError):
        return {}


def _smart_cache(objects, disks):
    """Keep only block names, kernel device identity, timestamps and Celsius."""
    candidates = defaultdict(list)
    for path, interfaces in objects.items():
        block = interfaces.get(_SERVICE + ".Block")
        if not block or _SERVICE + ".Partition" in interfaces:
            continue
        ata = objects.get(block.get("Drive"), {}).get(_SERVICE + ".Drive.Ata", {})
        if not ata.get("SmartEnabled"):
            continue
        try:
            raw = block.get("Device")
            if isinstance(raw, str):
                raw = raw.encode()
            name = (
                bytes(raw).rstrip(b"\0").decode().removeprefix("/dev/")
                if raw
                else str(path).split("/")[-1]
            )
            if name not in disks:
                continue
            devnum = block.get("DeviceNumber")
            if devnum is not None and f"{os.major(devnum)}:{os.minor(devnum)}" != disks[name][2]:
                continue
            celsius = round(float(ata["SmartTemperature"]) - 273.15, 2)
            updated = int(ata["SmartUpdated"])
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
        if _valid(celsius) and updated > 0:
            candidates[block["Drive"]].append((name, celsius, updated))
    # Do not assign a single cached drive reading to multiple block devices.
    return {
        name: (disks[name], celsius, updated)
        for options in candidates.values()
        if len(options) == 1
        for name, celsius, updated in options
    }


class Temperatures:
    """One instance per worker. The optional sysfs root supports fixture tests."""

    def __init__(self, sys_root="/sys", *, udisks=None):
        self.root = Path(sys_root)
        self._reader = udisks or (_managed_objects if self.root == Path("/sys") else dict)
        self._cache = {}
        self._next_read = 0.0

    def sample(self, gpus=()):
        disks = _physical(self.root)
        rows = list(_hwmon(self.root, disks))
        rows.extend(_zones(self.root, rows))
        for gpu in gpus:
            value = gpu.get("temp")
            if type(value) not in (int, float) or not _valid(value):
                continue
            index = gpu.get("index", 0)
            rows.append(
                {
                    "id": f"nvml:{gpu.get('bus') or index}",
                    "name": f"GPU {index}",
                    "source": gpu.get("name") or "NVML",
                    "kind": "gpu",
                    "celsius": float(value),
                }
            )

        now = time.monotonic()
        if now >= self._next_read:
            self._cache = _smart_cache(self._reader(), disks)
            self._next_read = now + _REFRESH
        direct = {r.get("disk") for r in rows if r.get("primary")}
        wall = time.time()
        for disk, (identity, value, updated) in self._cache.items():
            age = wall - updated
            if disk in direct or disks.get(disk) != identity or not 0 <= age <= _MAX_AGE:
                continue
            rows.append(
                {
                    "id": f"smart:{disk}",
                    "name": f"{disk} SMART",
                    "source": "UDisks2 SMART",
                    "kind": "drive",
                    "celsius": value,
                    "updated": updated,
                    "age": int(age),
                    "disk": disk,
                }
            )
        return sorted(rows, key=lambda r: (_KINDS.index(r["kind"]), r["id"]))
