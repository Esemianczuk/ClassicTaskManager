"""Linux process accounting and identity-checked local process actions.

All sizes are bytes, durations are seconds, and CPU is a fraction of total
online capacity expressed as a percentage. Keep (pid, start) together whenever
holding a selection across refreshes. start is the raw /proc start tick.
"""

import errno
import os
import pwd
import shlex
import signal
import time
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from functools import lru_cache

_HZ = os.sysconf("SC_CLK_TCK")
_KTHREAD = 0x00200000  # Linux PF_KTHREAD in /proc/PID/stat flags
_STATES = {
    "R": "Running",
    "S": "Sleeping",
    "D": "Disk wait",
    "Z": "Zombie",
    "T": "Suspended",
    "t": "Tracing stop",
    "I": "Idle",
    "X": "Dead",
    "x": "Dead",
    "W": "Paging",
    "K": "Wakekill",
    "P": "Parked",
}
_DEAD = ("Z", "X", "x")
_CLEAN = str.maketrans({i: " " for i in range(32)})


def _read(path, limit=8192):
    with open(path, "rb", buffering=0) as source:
        return source.read(limit)


def _optional(path, limit=8192):
    try:
        return _read(path, limit)
    except OSError:
        return b""


def _stat(path):
    # comm may contain spaces, newlines and parentheses, even a trailing ')'.
    raw = _read(path + "/stat")
    end = raw.rfind(b")")
    fields = raw[end + 2 :].split()  # item 0 is field 3, state
    if end < 1 or len(fields) < 22:
        raise ProcessLookupError(errno.ESRCH, "Process has exited")
    name = raw[raw.index(b"(") + 1 : end].decode(errors="replace").translate(_CLEAN)
    return name, fields


def _number(data, field):
    pos = data.find(field)
    if pos != -1:
        return int(data[pos + len(field) : data.find(b"\n", pos + len(field))].split()[0])
    return None


@lru_cache(maxsize=4096)
def _username(uid):
    if uid is None:
        return None
    try:
        return pwd.getpwuid(uid).pw_name
    except (KeyError, OSError, OverflowError):
        return str(uid)


def _command(path):
    # procfs can return just one page on a short read. Cap display data at
    # 128 KiB even if a process has an unusually large argument vector.
    try:
        with open(path + "/cmdline", "rb") as file:
            data = file.read(131073)
    except OSError:
        return None
    if not data:
        return None
    args = data[:131072].removesuffix(b"\0").decode(errors="replace").split("\0")
    return shlex.join(args).translate(_CLEAN) + ("…" if len(data) > 131072 else "")


def _rate(total, previous, elapsed):
    if total is not None and previous is not None and total >= previous and elapsed > 0:
        return (total - previous) / elapsed
    return None


class ProcessMonitor:
    """One sampler per refresh worker. Returned rows contain no live handles."""

    def __init__(self):
        self._previous = {}
        self._boot = _number(_read("/proc/stat", 1048576), b"\nbtime ")
        # Since Linux 6.2 fd directory size is the number of open descriptors.
        self._fd_size = os.stat("/proc/self/fd").st_size > 0

    def sample(self):
        current = {}
        rows = []
        capacity = _HZ * (os.cpu_count() or 1)
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            path = "/proc/" + entry
            try:
                name, fields = _stat(path)
                now = time.monotonic()
                pid, start = int(entry), int(fields[19])
                state = fields[0].decode()
                kernel = bool(int(fields[6]) & _KTHREAD)
                ticks = int(fields[11]) + int(fields[12])
                status = _read(path + "/status")
                uid_pos = status.find(b"\nUid:")
                uid = int(status[uid_pos : uid_pos + 64].split()[2]) if uid_pos >= 0 else None

                rss, shared, peak = (0, 0, 0) if kernel or state in _DEAD else (None, None, None)
                command = exe = read = write = fds = None
                if not kernel:
                    hwm = _number(status, b"\nVmHWM:")
                    resident = _number(status, b"\nVmRSS:")
                    file_pages = _number(status, b"\nRssFile:")
                    shmem = _number(status, b"\nRssShmem:")
                    if hwm is not None:
                        peak = hwm * 1024
                    if resident is not None:
                        rss = resident * 1024
                    if file_pages is not None and shmem is not None:
                        shared = (file_pages + shmem) * 1024
                    io = _optional(path + "/io")
                    read = _number(io, b"\nread_bytes:")
                    write = _number(io, b"\nwrite_bytes:")
                    command = _command(path)
                    try:
                        exe = os.readlink(path + "/exe").encode(errors="replace").decode()
                        base = os.path.basename(exe)
                        if len(name) == 15 and base.startswith(name):
                            name = base
                    except OSError:
                        pass
                    try:
                        fds = (
                            os.stat(path + "/fd").st_size
                            if self._fd_size
                            else len(os.listdir(path + "/fd"))
                        )
                    except OSError:
                        pass
                key = pid, start
                then, old_ticks, old_read, old_write = self._previous.get(key, (now, None, None, None))
                elapsed = now - then
                cpu = _rate(ticks, old_ticks, elapsed)
                if cpu is not None:
                    cpu = min(100.0, cpu * 100 / capacity)
                row = dict(
                    pid=pid,
                    ppid=int(fields[1]),
                    start=start,
                    name=name,
                    user=_username(uid),
                    uid=uid,
                    state=state,
                    status=_STATES.get(state, state),
                    kernel=kernel,
                    cpu=cpu,
                    time=ticks / _HZ,
                    rss=rss,
                    vms=int(fields[20]),
                    shared=shared,
                    peak=peak,
                    threads=int(fields[17]),
                    nice=int(fields[16]),
                    priority=int(fields[15]),
                    read=read,
                    write=write,
                    read_rate=_rate(read, old_read, elapsed),
                    write_rate=_rate(write, old_write, elapsed),
                    command=command,
                    exe=exe,
                    started=self._boot + start / _HZ,
                    fds=fds,
                    faults=int(fields[7]) + int(fields[9]),
                    session=int(fields[3]),
                )
                current[key] = now, ticks, read, write
                rows.append(row)
            except (OSError, IndexError, ValueError):
                # A task may exit partway through any procfs read.
                continue
        self._previous = current
        return rows


def _check(pid, start):
    if type(pid) is not int or pid <= 0 or type(start) is not int or start < 0:
        raise ValueError("A PID and its original start time are required")
    _, fields = _stat(f"/proc/{pid}")
    if int(fields[19]) != start or fields[0].decode() in _DEAD:
        raise ProcessLookupError(errno.ESRCH, f"PID {pid} exited or was replaced")
    return fields


def _protected():
    result = {1}
    pid = os.getpid()
    while pid > 1 and pid not in result:
        result.add(pid)
        try:
            _, fields = _stat(f"/proc/{pid}")
        except OSError:
            break
        pid = int(fields[1])
    return result


@contextmanager
def _target(pid, start, protected):
    if type(pid) is not int or pid < 1:
        raise ValueError("Invalid PID")
    if pid in protected:
        raise PermissionError("Cannot modify init, Task Manager, or its ancestors")
    # Pin the signal destination *before* comparing its start tick. pidfd
    # signals can never move to a replacement process if the original exits.
    fd = os.pidfd_open(pid)
    try:
        fields = _check(pid, start)
        if int(fields[6]) & _KTHREAD:
            raise PermissionError("Cannot modify a kernel thread")
        yield fd, fields[0].decode()
    finally:
        os.close(fd)


def tree(pid, start):
    """Live parent-first preview. Excludes tasks already dead or unreaped."""
    _check(pid, start)
    children = defaultdict(list)
    root = None
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            name, fields = _stat("/proc/" + entry)
        except OSError:
            continue
        if fields[0].decode() in _DEAD:
            continue
        item = int(entry), int(fields[19]), name
        if item[:2] == (pid, start):
            root = item
        children[int(fields[1])].append(item)
    if root is None:
        raise ProcessLookupError(errno.ESRCH, "The selected process exited")
    _check(pid, start)
    result = [root]
    seen = {pid}
    # Iteration visits appended children as well. Ignore inconsistent parent
    # relationships if a PID was replaced while scanning the process table.
    for parent, born, _ in result:
        for child in children.get(parent, ()):
            if child[0] not in seen and child[1] >= born:
                result.append(child)
                seen.add(child[0])
    return result


def get_affinity(pid, start):
    """Return the leader's effective CPU mask for the affinity dialog."""
    _check(pid, start)
    cpus = sorted(os.sched_getaffinity(pid))
    _check(pid, start)
    return cpus


def _thread_control(pid, start, action, value):
    # Linux implements both nice and CPU affinity per thread. There are no
    # pidfd-based versions of these calls. Revalidate against the original
    # thread group immediately before each syscall and include new threads.
    if action == "nice":
        if type(value) is not int or not -20 <= value <= 19:
            raise ValueError("Nice level must be between -20 and 19")
    else:
        if (
            not isinstance(value, (list, tuple, set))
            or not value
            or any(type(cpu) is not int or cpu < 0 for cpu in value)
        ):
            raise ValueError("Select at least one valid processor")
        value = set(value)
        if not value <= _online_cpus():
            raise ValueError("The selected processors are not all online")
    seen = set()
    errors = []
    for _ in range(5):
        _check(pid, start)
        pending = set(os.listdir(f"/proc/{pid}/task")) - seen
        if not pending:
            return errors
        for tid in pending:
            _check(pid, start)
            try:
                _stat(f"/proc/{pid}/task/{tid}")
                if action == "nice":
                    os.setpriority(os.PRIO_PROCESS, int(tid), value)
                else:
                    os.sched_setaffinity(int(tid), value)
                    if os.sched_getaffinity(int(tid)) != value:
                        errors.append(f"Thread {tid}: CPU set limited by the operating system")
            except (ProcessLookupError, FileNotFoundError):
                continue
            except OSError as exc:
                errors.append(f"Thread {tid}: {exc}")
            seen.add(tid)
    if set(os.listdir(f"/proc/{pid}/task")) - seen:
        errors.append("New threads appeared during the operation. Refresh and try again.")
    return errors


def _online_cpus():
    ranges = _read("/sys/devices/system/cpu/online").strip().split(b",")
    cpus = set()
    for span in ranges:
        ends = span.split(b"-")
        cpus.update(range(int(ends[0]), int(ends[-1]) + 1))
    return cpus


_STOP_TIMEOUT = 1.5


def _all_stopped(identities):
    """A group leader can stop while one of its threads can still fork."""
    for pid, start in identities:
        try:
            leader = _check(pid, start)
        except (FileNotFoundError, ProcessLookupError):
            # The final tree scan excludes exited identities.
            continue
        if leader[0] not in (b"T", b"t"):
            return False
        if int(leader[17]) == 1:
            continue
        path = f"/proc/{pid}/task"
        try:
            tids = set(os.listdir(path))
            if len(tids) != int(leader[17]):
                return False
            for tid in tids:
                if int(tid) == pid:
                    continue
                _, fields = _stat(path + "/" + tid)
                if fields[0] not in (b"T", b"t", b"Z", b"X", b"x"):
                    return False
            # If a worker exited or created another thread during the check,
            # retry using a fresh set, even if the total count did not change.
            if tids != set(os.listdir(path)):
                return False
        except (FileNotFoundError, ProcessLookupError):
            return False
    return True


def _kill_tree(pid, start, protected):
    """Stop from parent to leaf, rescan for forks, then signal leaves first.

    On a failed preflight, restore every process we stopped and leave tasks
    that were already stopped alone. Do not silently kill an incomplete tree.
    """
    pending = {}
    births = {}
    paused = set()
    errors = []
    deadline = time.monotonic() + _STOP_TIMEOUT
    # Stop the root before discovering descendants.
    targets = [(pid, start, "")]
    with ExitStack() as handles:
        try:
            while True:
                for child, born, _ in targets:
                    key = child, born
                    if key in pending:
                        continue
                    if child != pid:
                        # Recheck the direct parent. A detached task is no
                        # longer a descendant just because an old snapshot says so.
                        try:
                            ppid = int(_check(child, born)[1])
                            if ppid not in births:
                                continue
                            _check(ppid, births[ppid])
                        except (ProcessLookupError, FileNotFoundError):
                            continue
                    try:
                        fd, state = handles.enter_context(_target(child, born, protected))
                        if state not in ("T", "t"):
                            signal.pidfd_send_signal(fd, signal.SIGSTOP)
                            paused.add(key)
                    except (FileNotFoundError, ProcessLookupError):
                        if child == pid:
                            raise
                        continue
                    except OSError as exc:
                        raise OSError(f"Could not stop PID {child}: {exc}") from exc
                    pending[key] = fd
                    births[child] = born
                while not _all_stopped(pending):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Could not pause the entire tree. No kill signals sent.")
                    time.sleep(0.01)
                # Discover late forks only after every known thread stopped.
                # Require a stable scan with all groups still stopped afterwards.
                targets = tree(pid, start)
                if all((p, tick) in pending for p, tick, _ in targets) and _all_stopped(pending):
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Could not pause the entire tree. No kill signals sent.")
            # Kill only the confirmed descendants. If a task was reparented
            # outside this tree, the finally block will release our stop.
            for child, born, _ in reversed(targets):
                key = child, born
                try:
                    signal.pidfd_send_signal(pending[key], signal.SIGKILL)
                    paused.discard(key)
                except ProcessLookupError:
                    paused.discard(key)
                except OSError as exc:
                    errors.append(f"PID {key[0]}: {exc}")
        except OSError as exc:
            errors.append(str(exc))
        finally:
            for key in paused:
                try:
                    signal.pidfd_send_signal(pending[key], signal.SIGCONT)
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    errors.append(f"Could not resume PID {key[0]}: {exc}")
    return errors


_SIGNALS = {
    "terminate": signal.SIGTERM,
    "kill": signal.SIGKILL,
    "suspend": signal.SIGSTOP,
    "resume": signal.SIGCONT,
}


def control(pid, start, action, value=None):
    """Return an empty list on acceptance by Linux, or details of failures."""
    try:
        protected = _protected()
        if action == "kill_tree":
            return _kill_tree(pid, start, protected)
        with _target(pid, start, protected) as (fd, _):
            if action in _SIGNALS:
                signal.pidfd_send_signal(fd, _SIGNALS[action])
            elif action in ("nice", "affinity"):
                return _thread_control(pid, start, action, value)
            else:
                raise ValueError(f"Unknown process action {action!r}")
        return []
    except (OSError, TypeError, ValueError, OverflowError) as exc:
        return [f"PID {pid}: {exc}"]


if __name__ == "__main__":
    # Only entered for an explicit, one-shot Polkit retry, without site imports.
    import json
    import sys

    if len(sys.argv) != 6 or sys.argv[1] != "--control":
        raise SystemExit(2)
    pid, tick = int(sys.argv[2]), int(sys.argv[3])
    failures = control(pid, tick, sys.argv[4], json.loads(sys.argv[5]))
    if failures:
        print("\n".join(failures[:8]), file=sys.stderr)
        raise SystemExit(1)
