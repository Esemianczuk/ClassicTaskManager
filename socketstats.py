"""Read local Linux socket accounting without opening connections or observing payloads.

TCP counters follow the kernel's tcp_info definitions. Per-socket byte counters
are unavailable for UDP. A shared descriptor produces a single socket row and
all of its visible process identities. Addresses are used only to classify
host-local traffic and are never retained in the sample or history.
"""

import os
import socket
import struct
import time
from collections import defaultdict
from contextlib import contextmanager

import processes as proc

# Linux UAPI: netlink.h, sock_diag.h, inet_diag.h, tcp.h and if_addr.h.
_HEADER = struct.Struct("=IHHII")
_ATTRIBUTE = struct.Struct("=HH")
_REQUEST_DUMP = 0x301
_DUMP_INTERRUPTED = 0x10
_SOCK_DIAG = 4
_BY_FAMILY = 20
_INET_DIAG_INFO = 2
_NO_COOKIE = 0xFFFFFFFFFFFFFFFF
_TCP_LISTEN = 10
_TCP_TIME_WAIT = 6
_V6_LOOPBACK = bytes(15) + b"\x01"
_MAPPED = bytes(10) + b"\xff\xff"
_MAX_FDS = 131072
_MAX_ROWS = 65536


def _dump(protocol, request_type, reply_type, request):
    """Read one multipart dump on a private socket. Reject truncated results."""
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, protocol) as channel:
        channel.settimeout(0.15)
        channel.bind((0, 0))
        header = _HEADER.pack(_HEADER.size + len(request), request_type, _REQUEST_DUMP, 1, 0)
        channel.sendto(header + request, (0, 0))
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            data, _, flags, sender = channel.recvmsg(262144)
            if sender[0] != 0:
                continue
            if not data or flags & socket.MSG_TRUNC:
                raise OSError("Truncated netlink response")
            start = 0
            while start + _HEADER.size <= len(data):
                size, kind, flags, seq, _ = _HEADER.unpack_from(data, start)
                if size < _HEADER.size or start + size > len(data):
                    raise OSError("Invalid netlink response length")
                payload = memoryview(data)[start + _HEADER.size : start + size]
                start += (size + 3) & ~3
                if seq != 1:
                    continue
                if flags & _DUMP_INTERRUPTED or kind == 4:  # NLMSG_OVERRUN
                    raise OSError("Incomplete netlink response")
                if kind in (2, 3):  # NLMSG_ERROR, NLMSG_DONE
                    if len(payload) >= 4 and struct.unpack_from("=i", payload)[0]:
                        raise OSError("Kernel rejected netlink request")
                    if kind == 3:
                        return
                elif kind == reply_type:
                    yield payload
        raise TimeoutError("Socket diagnostics timed out")


def _attributes(data, offset):
    while offset + 4 <= len(data):
        length, kind = _ATTRIBUTE.unpack_from(data, offset)
        if length < 4 or offset + length > len(data):
            break
        yield kind & 0x3FFF, data[offset + 4 : offset + length]
        offset += (length + 3) & ~3


def _normalize(addr):
    value = bytes(addr)
    return value[12:] if len(value) == 16 and value.startswith(_MAPPED) else value


def _local_addresses():
    # RTM_GETADDR -> RTM_NEWADDR. Prefer IFA_LOCAL over the point-to-point peer.
    addresses = set()
    for data in _dump(socket.NETLINK_ROUTE, 22, 20, bytes(8)):
        if len(data) < 8 or data[0] not in (socket.AF_INET, socket.AF_INET6):
            continue
        fields = dict(_attributes(data, 8))
        addr = fields.get(2, fields.get(1))
        if addr is not None and len(addr) in (4, 16) and any(addr):
            addresses.add(_normalize(addr))
    return addresses


def _loopback(addr):
    return (len(addr) == 4 and addr[0] == 127) or addr == _V6_LOOPBACK


def _decode(data, protocol, addresses):
    # inet_diag_msg is 72 bytes, followed by aligned netlink attributes.
    if len(data) < 72 or data[0] not in (socket.AF_INET, socket.AF_INET6):
        return None
    family, state = data[:2]
    inode = struct.unpack_from("=I", data, 68)[0]
    if not inode or (protocol == "TCP" and state == _TCP_TIME_WAIT):
        # Detached TCP control blocks no longer belong to an open descriptor.
        return None
    lo, hi = struct.unpack_from("=II", data, 44)
    cookie = (hi << 32) | lo
    width = 4 if family == socket.AF_INET else 16
    src, dst = _normalize(data[8 : 8 + width]), _normalize(data[24 : 24 + width])
    local = _loopback(src) or _loopback(dst) or dst in addresses or (src == dst and any(src))
    listening = protocol == "TCP" and state == _TCP_LISTEN
    received = sent = None
    if protocol == "TCP" and not listening:
        for kind, info in _attributes(data, 72):
            if kind != _INET_DIAG_INFO:
                continue
            # Native-endian u64 counters. Older kernels expose shorter tcp_info.
            if len(info) >= 136:
                received = struct.unpack_from("=Q", info, 128)[0]  # tcpi_bytes_received
            if len(info) >= 208:
                sent = struct.unpack_from("=Q", info, 200)[0]  # tcpi_bytes_sent
            break
    return {
        "key": (family, protocol, inode, cookie),
        "protocol": protocol,
        "local": local,
        "listening": listening,
        "received": received,
        "sent": sent,
        "rx": None,
        "tx": None,
        "owners": (),
    }


def _sockets(family, protocol, addresses):
    number = socket.IPPROTO_TCP if protocol == "TCP" else socket.IPPROTO_UDP
    extensions = 1 << (_INET_DIAG_INFO - 1) if protocol == "TCP" else 0
    request = struct.pack(
        "=BBBBI40xII", family, number, extensions, 0, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF
    )
    for payload in _dump(_SOCK_DIAG, _BY_FAMILY, _BY_FAMILY, request):
        row = _decode(payload, protocol, addresses)
        if row is not None:
            yield row


@contextmanager
def _file_table(pid):
    # Anchor every lookup to one procfs directory. Do not follow the fd links.
    directory = os.open(f"/proc/{pid}/fd", os.O_RDONLY | os.O_DIRECTORY)
    try:
        with os.scandir(directory) as entries:
            yield directory, entries
    finally:
        os.close(directory)


def _owners(rows, targets, warnings):
    """Check the sampled PID and start tick on both sides of each file-table read."""
    found = defaultdict(set)
    remaining = _MAX_FDS
    deadline = time.monotonic() + 0.25
    restricted = False
    # Prefer visible desktop tasks if a large host reaches the scan budget.
    uid = os.geteuid()
    for row in sorted(rows, key=lambda p: p.get("uid") != uid):
        if row.get("kernel") or row.get("start") is None:
            continue
        pid, start = row.get("pid"), row["start"]
        if remaining <= 0 or time.monotonic() >= deadline:
            warnings.append("Socket owner scan reached its limit.")
            break
        matches = set()
        try:
            proc._check(pid, start)
            with _file_table(pid) as (directory, entries):
                for entry in entries:
                    if remaining <= 0 or (remaining % 256 == 0 and time.monotonic() >= deadline):
                        warnings.append("Socket owner scan reached its limit.")
                        return found
                    remaining -= 1
                    try:
                        target = os.readlink(entry.name, dir_fd=directory)
                    except PermissionError:
                        restricted = True
                        continue
                    except OSError:
                        continue
                    if target.startswith("socket:[") and target.endswith("]"):
                        inode = int(target[8:-1])
                        if inode in targets:
                            matches.add(inode)
            if matches:
                proc._check(pid, start)
                for inode in matches:
                    found[inode].add((pid, start))
        except PermissionError:
            restricted = True
        except (OSError, ValueError):
            continue
    if restricted and targets.difference(found):
        warnings.append("Linux hides some socket owners.")
    return found


def _rate(value, prior, elapsed):
    if elapsed > 0 and value is not None and prior is not None and value >= prior:
        return (value - prior) / elapsed
    return None


class SocketStats:
    """Stateful byte rates keyed by address family, protocol, inode and cookie."""

    def __init__(self):
        self._previous = {}

    def sample(self, processes):
        warnings = []
        try:
            addresses = _local_addresses()
        except (OSError, AttributeError):
            addresses = set()
            warnings.append("Local address detection is limited.")
        rows = {}
        failures = 0
        current = {}
        for protocol in ("TCP", "UDP"):
            for family in (socket.AF_INET, socket.AF_INET6):
                now = time.monotonic()
                try:
                    for row in _sockets(family, protocol, addresses):
                        if len(rows) >= _MAX_ROWS:
                            break
                        key = row["key"]
                        rows[key] = row
                        if protocol != "TCP" or row["listening"] or key[3] in (0, _NO_COOKIE):
                            continue
                        then, received, sent = self._previous.get(key, (now, None, None))
                        row["rx"] = _rate(row["received"], received, now - then)
                        row["tx"] = _rate(row["sent"], sent, now - then)
                        current[key] = now, row["received"], row["sent"]
                except (OSError, AttributeError):
                    failures += 1
        self._previous = current
        if failures:
            warnings.append(
                "Some socket counters unavailable."
                if rows
                else "Linux socket diagnostics unavailable."
            )
        if len(rows) >= _MAX_ROWS:
            warnings.append("Socket list reached its limit.")
        if rows:
            owners = _owners(processes, {key[2] for key in rows}, warnings)
            for key, row in rows.items():
                row["owners"] = tuple(sorted(owners.get(key[2], ())))
        return list(rows.values()), warnings
