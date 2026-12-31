"""Local kernel, systemd and login session counters. No polling subprocesses."""

import os
import time
import socket
from pathlib import Path

try:
    import dbus
except ImportError:
    dbus = None
import psutil
from blockinfo import DriveMonitor


def read(path, fallback=""):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return fallback


def cpu_times():
    rows = {}
    with open("/proc/stat") as fp:
        for line in fp:
            if not line.startswith("cpu"):
                break
            u, n, s, idle, wait, irq, soft, steal = map(int, line.split()[1:9])
            label = line.split(None, 1)[0]
            rows[int(label[3:]) if label != "cpu" else -1] = (
                u + n + s + idle + wait + irq + soft + steal,
                idle + wait,
                s + irq + soft,
            )
    return rows


def cpu_delta(old, new):
    if old is None or new[0] <= old[0]:
        return None, None
    f = 100 / (new[0] - old[0])
    return (min(100, max(0, 100 - (new[1] - old[1]) * f)), min(100, max(0, (new[2] - old[2]) * f)))


def cpu_frequencies(ids):
    """Instantaneous GHz from Linux. Match by CPU ID, including across hotplug."""
    values = {}
    for number in ids:
        raw = read(f"/sys/devices/system/cpu/cpu{number}/cpufreq/scaling_cur_freq")
        if raw.isdecimal() and int(raw) > 0:
            values[number] = int(raw) / 1_000_000
    if len(values) != len(ids):
        current = None
        for line in read("/proc/cpuinfo").splitlines():
            name, _, value = line.partition(":")
            if name.strip() == "processor":
                current = int(value) if value.strip().isdecimal() else None
            elif name.strip() == "cpu MHz" and current is not None and current not in values:
                try:
                    mhz = float(value)
                    if mhz > 0:
                        values[current] = mhz / 1000
                except ValueError:
                    pass
    return [values.get(n) for n in ids]


def memory():
    mem = {}
    for line in read("/proc/meminfo").splitlines():
        key, count, *_ = line.split()
        mem[key[:-1]] = int(count) * 1024
    mem["InUse"] = mem["MemTotal"] - mem["MemAvailable"]
    mem["Cache"] = mem["Cached"] + mem["SReclaimable"]
    mem["SwapUsed"] = mem["SwapTotal"] - mem["SwapFree"]
    return mem


def rate(current, old, dt):
    return max(0, (current - old) / dt) if dt and old is not None else None


class SystemMonitor:
    def __init__(self):
        self.cpus = cpu_times()
        self.previous_net = {}
        self.drives = DriveMonitor()
        self.last = self.last_links = 0
        self.links = {}
        self.cpu_model = next(
            (
                x.split(":")[-1].strip()
                for x in read("/proc/cpuinfo").splitlines()
                if x.startswith("model name")
            ),
            "CPU",
        )

    def sample(self):
        now = time.monotonic()
        dt = now - self.last
        self.last = now
        cur = cpu_times()
        cpu = [cpu_delta(self.cpus.get(n), row) for n, row in cur.items()]
        ids = [n for n in cur if n >= 0]
        clocks = cpu_frequencies(ids)
        self.cpus = cur
        if now - self.last_links > 4 or not self.links:
            self.links = psutil.net_if_stats()
            self.ips = {
                name: ", ".join(ip.address for ip in ips if ip.family == socket.AF_INET)
                for name, ips in psutil.net_if_addrs().items()
            }
            self.last_links = now
        net = psutil.net_io_counters(pernic=True, nowrap=False) or {}
        adapters = []
        for name, data in net.items():
            info = self.links.get(name)
            old = self.previous_net.get(name)
            rx = rate(data.bytes_recv, old.bytes_recv if old else None, dt)
            tx = rate(data.bytes_sent, old.bytes_sent if old else None, dt)
            speed = info.speed if info and info.speed > 0 else None
            usage = max(rx, tx) * 8 / 10000 / speed if speed and rx is not None else None
            adapters.append(
                dict(
                    name=name,
                    rx=rx,
                    tx=tx,
                    speed=speed,
                    usage=usage,
                    sent=data.bytes_sent,
                    received=data.bytes_recv,
                    status="Connected" if info and info.isup else "Disconnected",
                    ip=self.ips.get(name, ""),
                    errors=data.errin + data.errout,
                    drops=data.dropin + data.dropout,
                    physical=os.path.exists("/sys/class/net/" + name + "/device"),
                )
            )
        self.previous_net = net
        disks = self.drives.sample()
        return dict(
            cpu=cpu,
            mem=memory(),
            net=adapters,
            disks=disks,
            io_pressure=self.drives.pressure,
            cpu_ids=ids,
            ghz=clocks,
            cpu_model=self.cpu_model,
            uptime=float(read("/proc/uptime", "0").split()[0]),
            handles=int(read("/proc/sys/fs/file-nr", "0").split()[0]),
        )


def services():
    """Read loaded service units from both service managers, including stopped units."""
    if dbus is None:
        return [], ["Service listing needs python3-dbus."]
    rows, warnings = [], []
    service = "org.freedesktop.systemd1"
    for scope, busclass in [("System", dbus.SystemBus), ("User", dbus.SessionBus)]:
        try:
            bus = busclass(private=True)
            try:
                mgr = dbus.Interface(
                    bus.get_object(service, "/org/freedesktop/systemd1", introspect=False),
                    service + ".Manager",
                )
                for unit in mgr.ListUnits(timeout=3):
                    if not unit[0].endswith(".service"):
                        continue
                    pid = None
                    if unit[3] != "inactive":
                        try:
                            pid = (
                                int(
                                    bus.get_object(service, unit[6], introspect=False).Get(
                                        service + ".Service",
                                        "MainPID",
                                        dbus_interface="org.freedesktop.DBus.Properties",
                                        timeout=1,
                                    )
                                )
                                or None
                            )
                        except dbus.DBusException:
                            pass
                    status = {"dead": "Stopped", "running": "Running"}.get(
                        unit[4], str(unit[4]).capitalize()
                    )
                    rows.append(
                        dict(
                            name=str(unit[0][:-8]),
                            unit=str(unit[0]),
                            pid=pid,
                            status=status,
                            active=str(unit[3]),
                            description=str(unit[1]),
                            scope=scope,
                        )
                    )
            finally:
                bus.close()
        except dbus.DBusException as exc:
            warnings.append(f"{scope} services: {exc}")
    return rows, warnings


def sessions():
    if dbus is None:
        raise RuntimeError("Session listing needs python3-dbus.")
    bus = dbus.SystemBus(private=True)
    name = "org.freedesktop.login1"
    rows = []
    try:
        mgr = dbus.Interface(
            bus.get_object(name, "/org/freedesktop/login1", introspect=False), name + ".Manager"
        )
        for sid, uid, user, seat, path in mgr.ListSessions(timeout=3):
            try:
                props = bus.get_object(name, path, introspect=False).GetAll(
                    name + ".Session", dbus_interface="org.freedesktop.DBus.Properties", timeout=1
                )
            except dbus.DBusException:
                continue
            rows.append(
                dict(
                    sid=str(sid),
                    uid=int(uid),
                    name=str(user),
                    seat=str(seat),
                    status=str(props.get("State", "")).capitalize(),
                    client=str(
                        props.get("RemoteHost") or props.get("Display") or props.get("TTY") or "Local"
                    ),
                    kind=str(props.get("Type", "")),
                    started=int(props.get("Timestamp", 0)) / 1e6,
                    leader=int(props.get("Leader", 0)),
                )
            )
    finally:
        bus.close()
    return rows
