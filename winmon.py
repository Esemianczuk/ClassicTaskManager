"""Qt-free Linux sampling and read-only detail queries shared by both interfaces."""

import os
import re
import shlex
import socket
import time
from contextlib import suppress

import psutil

import processes
from app_usage import summarize_with_groups
from netapps import aggregate
from socketstats import SocketStats
from temperatures import Temperatures, attach_drives
from gpu import GpuMonitor
from system_info import SystemMonitor, services, sessions


def associate(rows, gpus):
    index = {r["pid"]: r for r in rows}
    multiple = len(gpus) > 1
    for dev in gpus:
        for pid, reading in dev["processes"].items():
            r = index.get(pid)
            if not r:
                continue
            if reading["used"] is not None:
                r["vram"] = (r.get("vram") or 0) + reading["used"]
            if reading["gpu"] is not None:
                r["gpu"] = max(r.get("gpu") or 0, reading["gpu"])
            label = (str(dev["index"]) + " " if multiple else "") + reading["type"]
            r["engine"] = ", ".join(filter(bool, [r.get("engine"), label]))
    return index


_MISSING = "—"
_SENSITIVE = re.compile(
    r"pass(word|wd|phrase)?$|token|secret|credential|authoriz|auth$|api.?key|"
    r"private.?key|access.?key|cookie|bearer|session.?id|client.?key",
    re.IGNORECASE,
)
_SCRIPTS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "node", "perl", "ruby"}
_STDIN = ("Standard input", "Standard output", "Standard error")


def safe_command(command):
    """Mask common secret arguments and embedded scripts. Never read environ."""
    if not command:
        return _MISSING
    try:
        args = shlex.split(command)
    except ValueError:
        return _MISSING
    result = []
    hide = False
    for arg in args:
        if hide:
            result.append("[hidden]")
            hide = False
            continue
        name, sep, _ = arg.partition("=")
        if (
            (name in ("-e", "--eval", "--command") or re.fullmatch(r"-[a-zA-Z]*c", name))
            and result
            and (
                os.path.basename(result[-1]) in _SCRIPTS
                or os.path.basename(args[0]) in _SCRIPTS
                or os.path.basename(args[0]).startswith("python")
            )
        ):
            result.append(name)
            result.append("[script hidden]")
            break
        if (name.startswith("-") or sep) and _SENSITIVE.search(name):
            result.append(name + ("=[hidden]" if sep else ""))
            hide = not sep
        elif _SENSITIVE.search(arg) and (":" in arg or " " in arg):
            result.append("[hidden]")
        elif "://" in arg and ("@" in arg or "?" in arg):
            result.append("[URL hidden]")
        elif re.search(r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|eyJ)[A-Za-z0-9._-]{12,}", arg):
            result.append("[hidden]")
        else:
            result.append(arg)
    return _text(shlex.join(result))


def _link(path):
    return os.readlink(path).encode(errors="replace").decode().translate(processes._CLEAN)


def _details(path, tab, command):
    if tab == 0:
        try:
            cwd = _link(path + "/cwd")
        except OSError:
            cwd = _MISSING
        return cwd, safe_command(command)
    if tab == 1:
        memory = {}
        with open(path + "/smaps_rollup", "rb") as source:
            next(source, None)
            for line in source:
                key, _, value = line.partition(b":")
                if value.strip().endswith(b"kB"):
                    memory[key.decode()] = int(value.split()[0]) * 1024
        memory["private"] = memory.get("Private_Clean", 0) + memory.get("Private_Dirty", 0)
        memory["shared"] = memory.get("Shared_Clean", 0) + memory.get("Shared_Dirty", 0)
        with open(path + "/status", "rb") as source:
            for line in source:
                key, _, value = line.partition(b":")
                if key.startswith(b"Vm") and value.strip().endswith(b"kB"):
                    memory[key.decode()] = int(value.split()[0]) * 1024
        return memory
    rows = []
    if tab == 2:
        for tid in os.listdir(path + "/task"):
            try:
                name, fields = processes._stat(path + "/task/" + tid)
            except (FileNotFoundError, ProcessLookupError):
                continue
            state = fields[0].decode()
            duration = (int(fields[11]) + int(fields[12])) / processes._HZ
            rows.append(
                (
                    int(tid),
                    name,
                    processes._STATES.get(state, state),
                    duration,
                    int(fields[16]),
                    int(fields[36]),
                )
            )
    if tab == 3:
        for fd in os.listdir(path + "/fd"):
            try:
                target = _link(path + "/fd/" + fd)
            except (FileNotFoundError, ProcessLookupError):
                continue
            n = int(fd)
            if n < 3:
                kind = _STDIN[n]
            else:
                kind = next(
                    (
                        label
                        for prefix, label in (
                            ("socket:", "Socket"),
                            ("pipe:", "Pipe"),
                            ("anon_inode:", "Kernel object"),
                            ("/dev/", "Device"),
                            ("/memfd:", "Memory file"),
                        )
                        if target.startswith(prefix)
                    ),
                    "Path",
                )
            rows.append((n, kind, target))
    return rows


def _endpoint(addr):
    if not addr:
        return None
    host = f"[{addr.ip}]" if ":" in addr.ip else addr.ip
    return f"{host}:{addr.port}"


def _connections(processes):
    # Numeric addresses only. No DNS, port probes, or network requests.
    rows = []
    for c in psutil.net_connections(kind="inet"):
        local, remote = _endpoint(c.laddr), _endpoint(c.raddr)
        proc = processes.get(c.pid, {})
        protocol = "TCP" if c.type == socket.SOCK_STREAM else "UDP"
        if c.family == socket.AF_INET6:
            protocol += "v6"
        state = c.status.replace("_", " ").title() if c.status != "NONE" else None
        identity = c.pid, proc.get("start"), protocol, local, remote, c.fd
        rows.append((identity, proc.get("name"), c.pid, protocol, local, remote, state))
    return rows


def _mounts(active):
    # Read the kernel's existing mount table. Never scan directories, query
    # remote filesystems or autofs, open block devices, or poll idle mounts.
    local_fs = {"ext2", "ext3", "ext4", "xfs", "vfat", "exfat", "ntfs3", "f2fs"}
    # Digit-ending base names require 'p' before a partition. In particular,
    # activity on nvme0n1 must not authorize a query on nvme0n10.
    devices = [
        re.compile(re.escape(d) + (r"(?:p[0-9]+)?" if d[-1].isdigit() else r"[0-9]*"))
        for d in active
        if d
    ]
    rows = []
    with open("/proc/self/mountinfo", encoding="utf8", errors="replace") as file:
        for line in file:
            mount, info = line.rstrip().split(" - ", 1)
            fs, source = info.split()[:2]
            if fs not in local_fs or not source.startswith("/dev/"):
                continue
            root, point = mount.split()[3:5]
            if root != "/":
                continue  # Bind mounts of subdirectories duplicate the volume.
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), point)
            name = source[5:]
            total = available = percent = None
            if any(device.fullmatch(name) for device in devices):
                try:
                    total, _, available, percent = psutil.disk_usage(point)
                except (OSError, psutil.Error):
                    pass
            rows.append((point, point, name, fs, total, available, percent))
    return rows


def _text(value):
    """Render exactly one printable line even for untrusted names and paths."""
    if value is None or value == "":
        return _MISSING
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


def _window_source(icons):
    # Load XCB only when a display is present. The terminal does not load Qt
    # even on a graphical host with application windows.
    if not os.environ.get("DISPLAY"):
        raise RuntimeError("No X11 display is available.")
    from windows import WindowMonitor

    return WindowMonitor(icons=icons)


class Monitor:
    """Own one Monitor on the worker that calls sample() and close()."""

    def __init__(self, *, icons=False):
        self.system = SystemMonitor()
        self.processes = processes.ProcessMonitor()
        self.socket_stats = SocketStats()
        self.sensors = Temperatures()
        self.gpu = self.windows = None
        self.gpu_error = self.window_error = ""
        try:
            self.gpu = GpuMonitor()
        except Exception as exc:
            self.gpu_error = _text(exc)
        try:
            self.windows = _window_source(icons)
        except Exception as exc:
            self.window_error = _text(exc)
        self.last_services = None
        self.units, self.users, self.warnings = [], [], []

    def _services(self):
        self.last_services = time.monotonic()
        try:
            self.units, warnings = services()
            self.warnings = [_text(warning) for warning in warnings]
        except Exception as exc:
            self.units = []
            self.warnings = ["Services: " + _text(exc)]
        try:
            self.users = sessions()
        except Exception as exc:
            self.users = []
            self.warnings.append("Sessions: " + _text(exc))

    def sample(self, force=False):
        data = self.system.sample()
        data["sampled_at"] = time.monotonic()
        rows = self.processes.sample()
        data["processes"] = rows
        gpus = []
        if self.gpu is not None:
            try:
                gpus = self.gpu.sample()
                self.gpu_error = self.gpu.error
            except Exception as exc:
                self.gpu_error = _text(exc)
        data["gpus"] = gpus
        data["gpu_error"] = self.gpu_error
        data["index"] = associate(rows, gpus)
        windows, membership = [], {}
        if self.windows is not None:
            try:
                windows, membership = summarize_with_groups(self.windows.sample(), rows)
                self.window_error = self.windows.error
            except Exception as exc:
                self.window_error = _text(exc)
        data["windows"] = windows
        data["window_error"] = self.window_error
        # Optional kernel interfaces must not interrupt process monitoring.
        try:
            sockets, notes = self.socket_stats.sample(rows)
            data["net_apps"], data["net_external"] = aggregate(
                sockets, data["index"], windows, membership
            )
            data["net_warning"] = " ".join(notes)
        except (OSError, ValueError, RuntimeError) as exc:
            data.update(
                net_apps=[], net_external=[], net_warning="Socket statistics unavailable. " + _text(exc)
            )
        try:
            data["temperatures"] = self.sensors.sample(gpus)
            attach_drives(data.get("disks", []), data["temperatures"])
        except (OSError, ValueError, RuntimeError):
            data["temperatures"] = []
        if force or self.last_services is None or time.monotonic() - self.last_services >= 5:
            self._services()
        data.update(services=self.units, users=self.users, warnings=self.warnings)
        return data

    def close(self):
        for source in (self.windows, self.gpu):
            if source is not None:
                with suppress(Exception):
                    source.close()
        self.windows = self.gpu = None


def _size(n):
    if n is None:
        return _MISSING
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024 or unit == "PB":
            return f"{n:,.0f} B" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


def _clock(n):
    if n is None:
        return _MISSING
    minutes, seconds = divmod(int(n), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{seconds:02d}"


def _percent(n):
    return _MISSING if n is None else f"{n:.1f}%"


def _properties(row, tab, data):
    if tab == 0:
        cwd, command = data
        started = row.get("started")
        fields = (
            ("Image", row.get("name")),
            ("Process ID", row.get("pid")),
            ("Parent PID", row.get("ppid")),
            ("User", row.get("user")),
            ("Session ID", row.get("session")),
            (
                "Started",
                (
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started))
                    if started is not None
                    else None
                ),
            ),
            ("Status", row.get("status")),
            ("Nice level", row.get("nice")),
            ("Threads", row.get("threads")),
            ("File descriptors", row.get("fds")),
            ("CPU", _percent(row.get("cpu"))),
            ("CPU time", _clock(row.get("time"))),
            ("GPU", _percent(row.get("gpu"))),
            ("GPU engine", row.get("engine")),
            ("Video memory", _size(row.get("vram"))),
            ("Total read", _size(row.get("read"))),
            ("Total written", _size(row.get("write"))),
            ("Executable", row.get("exe")),
            ("Current directory", cwd),
            ("Command", command),
        )
        return [f"{title:<20} {_text(value)}" for title, value in fields]
    if tab == 1:
        fields = (
            ("Working set", row.get("rss")),
            ("Peak working set", row.get("peak")),
            ("Virtual memory", row.get("vms")),
            ("Peak virtual memory", data.get("VmPeak")),
            ("Private pages", data.get("private")),
            ("Shared pages", data.get("shared")),
            ("Proportional set", data.get("Pss")),
            ("Anonymous PSS", data.get("Pss_Anon")),
            ("File PSS", data.get("Pss_File")),
            ("Shared PSS", data.get("Pss_Shmem")),
            ("Swap", data.get("Swap")),
            ("Locked", data.get("Locked")),
            ("Data", data.get("VmData")),
            ("Stack", data.get("VmStk")),
            ("Executable", data.get("VmExe")),
            ("Libraries", data.get("VmLib")),
            ("Page tables", data.get("VmPTE")),
        )
        return [f"{title:<22} {_size(size):>14}" for title, size in fields] + [
            f"{'Page faults':<22} {_text(row.get('faults')):>14}"
        ]
    if tab == 2:
        return [f"{'TID':>8}  {'Name':<18} {'State':<13} {'CPU time':>10} {'Nice':>5}  CPU"] + [
            f"{tid:>8}  {_text(name):<18} {state:<13} {_clock(duration):>10} {nice:>5}  {core:>3}"
            for tid, name, state, duration, nice, core in sorted(data)
        ]
    return [f"{'FD':>6}  {'Type':<16} File or object name"] + [
        f"{fd:>6}  {kind:<16} {_text(path)}" for fd, kind, path in sorted(data)
    ]


def process_info(row, section):
    """Inspect the same process before and after the read, discarding stale data."""
    sections = ("General", "Memory", "Threads", "Open Files")
    if section not in sections:
        return ["Unknown process section."]
    if not row or row.get("start") is None:
        return ["No verified process selected."]
    key = row.get("pid"), row["start"]
    tab = sections.index(section)
    try:
        processes._check(*key)
        try:
            data = _details(f"/proc/{key[0]}", tab, row.get("command"))
        except PermissionError:
            lines = ["Access denied. Linux restricts this information for the selected process."]
        except (OSError, ValueError, IndexError):
            lines = ["Details are unavailable for this process."]
        else:
            lines = _properties(row, tab, data)
        processes._check(*key)
        return lines
    except (FileNotFoundError, ProcessLookupError):
        return ["The selected process exited or its PID was reused."]
    except (OSError, ValueError, OverflowError):
        return ["Process details are unavailable."]


def _volumes(snapshot):
    # A paused monitor can hold a previously active disk indefinitely.
    # Never request space information based on an old sample.
    now = time.monotonic()
    age = now - snapshot.get("sampled_at", now)
    active = {
        d["name"]
        for d in snapshot.get("disks", [])
        if 0 <= age <= 5 and (d.get("reads") or d.get("writes"))
    }
    rows = _mounts(active)
    lines = [
        f"{'Device':<14} {'FS':<7} {'Capacity':>10} {'Available':>10} {'Used':>7}  Mount point",
    ]
    for _, point, name, fs, total, available, percent in rows:
        lines.append(
            f"{_text(name):<14} {_text(fs):<7} {_size(total):>10} {_size(available):>10} "
            f"{_percent(percent):>7}  {_text(point)}"
        )
    return lines + ["", "Space is queried only on active local disks."]


def _endpoints(snapshot):
    index = snapshot.get("index") or {p["pid"]: p for p in snapshot.get("processes", [])}
    rows = _connections(index)
    lines = [
        f"{'PID':>8}  {'Image':<16} {'Proto':<6} {'Local address':<22} {'Remote address':<22} State",
    ]
    for _, name, pid, protocol, local, remote, state in sorted(
        rows, key=lambda r: (r[2] is None, r[2], r[3], r[4] or "", r[5] or "")
    ):
        lines.append(
            f"{_text(pid):>8}  {_text(name):<16} {protocol:<6} {_text(local):<22} {_text(remote):<22} {_text(state)}"
        )
    return lines + ["", "Linux may hide socket owners from other users."]


def resource_info(snapshot, section):
    """Inspect active local volumes or numeric endpoints without issuing requests."""
    try:
        if section == "Volumes":
            return _volumes(snapshot)
        if section == "Connections":
            return _endpoints(snapshot)
        return ["Unknown resource section."]
    except (OSError, psutil.Error, ValueError, IndexError) as exc:
        return ["Resource information unavailable. " + _text(exc)]
