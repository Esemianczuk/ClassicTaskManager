"""Stable identity, typed sorting and viewport layout for the terminal tables."""

import math
import os
from dataclasses import dataclass, field

from columns import (
    A_NET_COLUMNS,
    D_COLUMNS,
    G_COLUMNS,
    N_COLUMNS,
    P_COLUMNS,
    S_COLUMNS,
    U_COLUMNS,
    W_COLUMNS,
    fmt,
    size,
)
from temperatures import band
from wincanvas import clean, fit

TABS = (
    "Applications",
    "Processes",
    "Services",
    "Performance",
    "Networking",
    "Users",
    "GPU",
    "Drives",
)
APPS, PROC, SVC, PERF, NET, USERS, GPU, DISKS = range(8)
# The second Networking view keeps its own selection and column settings.
ADAPTERS = len(TABS)
COLUMNS = (
    W_COLUMNS,
    P_COLUMNS,
    S_COLUMNS,
    [],
    A_NET_COLUMNS,
    U_COLUMNS,
    G_COLUMNS,
    D_COLUMNS,
    N_COLUMNS,
)
DEFAULTS = (
    ("title", False),
    ("cpu", True),
    ("name", False),
    ("", False),
    ("total", True),
    ("name", False),
    ("vram", True),
    ("name", False),
    ("name", False),
)
IDS = (
    ("xid", "pid", "start"),
    ("pid", "start"),
    ("scope", "unit"),
    (),
    ("id",),
    ("sid", "leader", "started"),
    ("device", "pid", "start"),
    ("name", "model", "capacity"),
    ("name",),
)
_APP_NET_WIDTHS = {
    "rx": ("TCP Recv/s", "TCP Receive/s", 11),
    "tx": ("TCP Send/s", "TCP Send/s", 11),
    "total": ("TCP Total/s", "TCP Total/s", 14),
    "tcp": ("TCP", "TCP data sockets", 5),
    "udp": ("UDP", "UDP sockets", 5),
    "listeners": ("Listen", "TCP listeners", 7),
    "members": ("Procs", "Processes", 6),
}
SHORT = {
    "title": "Task",
    "cpu": "CPU",
    "rss": "Memory",
    "gpu": "GPU",
    "vram": "GPU Mem",
    "name": "Name",
    "user": "User",
    "speed": "Link",
    "usage": "Load",
    "rx": "Receive",
    "tx": "Send",
    "read_rate": "Read/s",
    "write_rate": "Write/s",
    "busy": "Active",
    "latency": "ms",
    "capacity": "Size",
    "queue": "Queue",
    "engine": "Type",
    "members": "Procs",
}
WIDTH = {
    "pid": 8,
    "ppid": 8,
    "cpu": 7,
    "gpu": 7,
    "vram": 10,
    "rss": 11,
    "user": 11,
    "status": 12,
    "type": 6,
    "engine": 6,
    "memory": 8,
    "decoder": 8,
    "encoder": 8,
    "model": 26,
    "title": 34,
    "name": 22,
    "description": 41,
    "started": 21,
    "scope": 8,
    "usage": 8,
    "read_rate": 12,
    "write_rate": 12,
    "rx": 12,
    "tx": 12,
    "speed": 12,
    "busy": 8,
    "iops": 7,
    "latency": 8,
    "capacity": 10,
    "queue": 7,
    "command": 74,
    "exe": 48,
    "sid": 6,
    "kind": 11,
    "client": 16,
    "seat": 9,
    "threads": 9,
}
COMPACT = {
    "name": 18,
    "title": 32,
    "model": 23,
    "user": 9,
    "status": 10,
    "rss": 9,
    "vram": 9,
    "type": 5,
    "engine": 5,
    "capacity": 9,
    "busy": 7,
    "read_rate": 11,
    "write_rate": 11,
    "encoder": 7,
    "decoder": 7,
    "latency": 7,
    "iops": 8,
}
FLEX = {
    "title": 13,
    "description": 12,
    "name": 10,
    "user": 8,
    "model": 14,
    "status": 9,
    "command": 17,
    "exe": 14,
}


def identity(page, r):
    if page == NET:
        return r.get("id") or (r.get("pid"), r.get("start"), r.get("name"))
    return tuple(r.get(k) for k in IDS[page])


def _typed(v, kind):
    """Keep numeric order and treat unavailable driver values as missing."""
    if v is None or v == "":
        return None
    if kind in ("", "command"):
        return str(v)
    if type(v) is int:
        return v
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def value(r, key, kind):
    v = _typed(r.get(key), kind)
    if v is None:
        return "" if kind == "temperature" else "—"
    if key in ("rss", "vram", "vms", "peak", "shared"):
        return size(v)
    if key in ("queue", "latency", "read_ms", "write_ms"):
        return f"{v:.2f}"
    if kind == "number" and isinstance(v, float):
        return f"{v:,.0f}"
    if kind in ("id", "desktop") and isinstance(v, float):
        v = int(v)
    try:
        return clean(fmt(v, kind))
    except (OverflowError, OSError, ValueError):
        return "—"


def records(page, s, options):
    if page == APPS:
        return s["windows"]
    if page == PROC:
        return [
            r
            for r in s["processes"]
            if (options["all"] or r["uid"] == os.geteuid())
            and (options["kernel_threads"] or not r["kernel"])
        ]
    if page == SVC:
        return s["services"]
    if page == USERS:
        return s["users"]
    if page == DISKS:
        return s["disks"]
    if page == NET:
        return s.get("net_apps" if options.get("local", True) else "net_external", [])
    if page == ADAPTERS:
        rows = s.get("net", [])
        return [r for r in rows if options.get("virtual") or r.get("physical")] or rows
    if page == GPU and s["gpus"]:
        d = s["gpus"][options["device"] % len(s["gpus"])]
        out = []
        for pid, r in d["processes"].items():
            p = dict(s["index"].get(pid, {"pid": pid, "name": r.get("name") or f"PID {pid}"}))
            p.update(
                device=d.get("uuid") or d["index"],
                gpu=r.get("gpu"),
                vram=r.get("used"),
                engine=r.get("type"),
                memory=r.get("memory"),
                encoder=r.get("encoder"),
                decoder=r.get("decoder"),
            )
            out.append(p)
        return out
    return []


def matches(row, search):
    if not search:
        return True
    k, sep, v = search.partition(":")
    if sep and k in ("pid", "ppid", "uid") and v.isdecimal():
        return str(row.get(k)) == v
    if any(
        search in str(row.get(key) or "").casefold()
        for key in (
            "name",
            "title",
            "app",
            "description",
            "user",
            "pid",
            "exe",
            "model",
            "ip",
            "status",
            "client",
            "scope",
        )
    ):
        return True
    # Only search the same masked arguments that the user can display.
    return (
        search in (row.get("command") or "").casefold()
        and search in value(row, "command", "command").casefold()
    )


@dataclass
class View:
    page: int
    query: str = ""
    cursor: tuple = None
    top: int = 0
    left: int = 0
    height: int = 1
    marked: set = field(default_factory=set)
    rows: list = field(default_factory=list)
    columns: list = field(default_factory=list)

    def __post_init__(self):
        self.key, self.desc = DEFAULTS[self.page]
        self.columns = [col[0] for col in COLUMNS[self.page] if col[2] > 0]
        self.available = {col[0]: col for col in COLUMNS[self.page]}
        self._show_temp = True
        if self.page == NET:
            for key, (_, title, _) in _APP_NET_WIDTHS.items():
                _, _, px, kind = self.available[key]
                self.available[key] = (key, title, px, kind)

    def _drive_columns(self, rows):
        """Offer a temperature column only when a drive has a mapped sensor."""
        show = any(r.get("temp") is not None for r in rows)
        if show == ("temp" in self.available):
            return
        if show:
            fields = list(self.available.values())
            fields.insert(4, ("temp", "Temp", 72, "temperature"))
            self.available = {col[0]: col for col in fields}
            if self._show_temp:
                before = list(self.available)[:4]
                self.columns.insert(sum(k in before for k in self.columns), "temp")
        else:
            self._show_temp = "temp" in self.columns
            del self.available["temp"]
            self.columns = [k for k in self.columns if k != "temp"] or ["name"]
            if self.key == "temp":
                self.key, self.desc = self.columns[0], False

    def update(self, raw, first=False):
        if self.page == DISKS:
            self._drive_columns(raw)
        search = self.query.casefold().strip()
        rows = [r for r in raw if matches(r, search)]
        kind = self.available[self.key][3] if self.key in self.available else ""

        def order(r):
            v = _typed(r.get(self.key), kind)
            if isinstance(v, str):
                v = (value(r, self.key, kind) if kind == "command" else clean(v)).casefold()
            return (v is not None if self.desc else v is None, v)

        rows.sort(key=order, reverse=self.desc)
        self.rows = rows
        self.positions = {}
        # A repeated identity is ambiguous. Never resolve it to the last item.
        duplicates = set()
        for i, row in enumerate(rows):
            key = identity(self.page, row)
            if key in self.positions:
                duplicates.add(key)
            else:
                self.positions[key] = i
        for key in duplicates:
            del self.positions[key]
        self.marked.intersection_update(self.positions)
        if first and rows:
            # Explicit initial selection on startup, device or filter change.
            # Normal refreshes never pass first=True.
            n = 0
            if self.page in (ADAPTERS, DISKS):
                n = max(
                    range(len(rows)),
                    key=lambda i: (
                        rows[i].get("status") == "Connected",
                        sum(
                            _typed(rows[i].get(k), "rate") or 0
                            for k in ("tx", "rx", "read_rate", "write_rate")
                        ),
                    ),
                )
            self.choose(n)
        elif self.cursor not in self.positions:
            # Never silently substitute a neighboring PID after a selected process exits.
            self.cursor = None
            self.top = min(self.top, max(0, len(rows) - self.height))
        else:
            self.reveal()

    @property
    def pos(self):
        return getattr(self, "positions", {}).get(self.cursor, -1)

    def item(self):
        return self.rows[self.pos] if self.pos >= 0 else None

    def reveal(self):
        self.top = max(0, min(self.top, len(self.rows) - self.height))
        if self.pos >= 0:
            self.top = max(
                0,
                min(
                    max(0, len(self.rows) - self.height),
                    max(self.pos - self.height + 1, min(self.top, self.pos)),
                ),
            )

    def choose(self, index):
        self.cursor = identity(self.page, self.rows[index]) if 0 <= index < len(self.rows) else None
        if self.pos < 0:
            self.cursor = None
        self.reveal()

    def move(self, delta):
        if self.pos < 0:
            if self.rows and delta:
                if delta >= len(self.rows):
                    self.choose(len(self.rows) - 1)
                elif delta <= -len(self.rows):
                    self.choose(0)
                else:
                    self.choose(max(0, min(len(self.rows) - 1, self.top + delta - int(delta > 0))))
            return
        self.choose(max(0, min(len(self.rows) - 1, self.pos + delta)))

    def sort(self, key):
        if key not in self.available:
            return
        self.desc = not self.desc if self.key == key else self.available[key][3] not in ("", "stamp")
        self.key = key
        if key in self.columns and key not in getattr(self, "_visible_keys", self.columns):
            self.left = max(0, self.columns.index(key) - 1)
        self.update(self.rows)

    def visible(self, width):
        if not self.columns or width <= 0:
            return []
        self.left = max(0, min(self.left, len(self.columns) - 2))
        keys = self.columns[:1] + self.columns[1 + self.left :]
        fields = []
        for k in keys:
            _, title, px, kind = self.available[k]
            if width < 112:
                title = SHORT.get(k, title)
            n = WIDTH.get(k, max(len(title) + 2, abs(px) // 8 + 1))
            if width < 98:
                n = COMPACT.get(k, n)
            if k == "name" and self.page == DISKS:
                n = 9 if width < 98 else 10
                title = "Disk"
            if self.page == DISKS and "temp" in self.columns and width < 98:
                n = {"capacity": 8, "read_rate": 10, "write_rate": 10, "temp": 7}.get(k, n)
            if self.page == APPS and k == "status":
                n = 16
            if self.page == SVC and k == "name":
                n = 24
            if self.page == NET:
                if k == "name":
                    title = "Application"
                elif k in _APP_NET_WIDTHS:
                    short, _, n = _APP_NET_WIDTHS[k]
                    if width < 112:
                        title = short
            # One cell for the divider, one extra for the active sort arrow.
            n = max(len(title) + 1 + (self.key == k), n, 7 if kind == "pct" else 0)
            fields.append([k, title, kind, n])
        minimum = dict(FLEX)
        if self.page == APPS:
            minimum["status"] = 15  # "Not Responding" needs 14 cells.
        if self.page == DISKS and "temp" in self.columns and width < 98:
            minimum["model"] = 12
        if self.page == NET:
            minimum["name"] = 16 if width >= 75 else 10

        def floor(f):
            return min(f[3], minimum.get(f[0], f[3]))

        # Drop trailing columns before compressing flexible text fields. An
        # optional field that cannot fit must not shrink every visible label.
        while len(fields) > 1 and sum(map(floor, fields)) > width:
            fields.pop()
        while len(fields) > 1 and sum(f[3] for f in fields) > width:
            field = max(fields, key=lambda f: f[3] - floor(f))
            field[3] -= 1
        fields[0][3] = min(width, fields[0][3])
        extra = width - sum(f[3] for f in fields)
        if extra > 0:
            stretch = next(
                (f for f in fields if f[0] in ("description", "command", "model", "exe")), fields[0]
            )
            stretch[3] += extra
        self._visible_keys = {f[0] for f in fields}
        return fields

    def draw(self, c, x, y, w, h, empty="No entries"):
        if h < 2 or w < 12:
            return
        self.height = h - 1
        self.reveal()
        scrollbar = len(self.rows) > self.height
        inner = w - int(scrollbar)
        fields = self.visible(inner)
        c.fill(x, y, w, h, " ", "paper")
        c.fill(x, y, w, 1, " ", "face")
        left = x
        for key, title, kind, n in fields:
            mark = ("▼" if self.desc else "▲") if key == self.key else ""
            label = fit(title, n - 1 - len(mark), c.ascii) + mark
            c.text(left, y, label, "sort" if mark else "bold")
            c.text(left + n - 1, y, "│", "shade")
            c.hit(left, y, n, 1, ("sort", key))
            left += n
        if not self.rows:
            c.text(x + 1, y + 1, fit(empty, inner - 2, c.ascii), "dim")
        for dy, row in enumerate(self.rows[self.top : self.top + self.height], 1):
            i = self.top + dy - 1
            selected = self.pos == i
            marked = identity(self.page, row) in self.marked
            left = x
            for key, title, kind, n in fields:
                right = kind not in ("", "command", "stamp")
                style = (
                    "selected"
                    if selected or marked
                    else (
                        "danger"
                        if row.get("status") in ("Not Responding", "Failed")
                        else "numeric" if right else "paper"
                    )
                )
                if kind == "temperature":
                    temp = _typed(row.get(key), kind)
                    c.fill(left, y + dy, n, 1, " ", style)
                    if temp is not None:
                        unit = "C" if c.ascii else "°C"
                        digits = f"{temp:.1f}" if n >= 9 else f"{temp:.0f}"
                        right_edge = left + n - 1 - len(unit)
                        color = band(temp) + ("_selected" if selected else "_paper")
                        c.text(right_edge - len(digits), y + dy, digits, color)
                        c.text(right_edge, y + dy, unit, style)
                    left += n
                    continue
                data = value(row, key, kind)
                if marked and left == x:
                    data = "* " + data
                c.text(left, y + dy, fit(data, n - 1, c.ascii, right) + " ", style)
                left += n
            c.hit(x, y + dy, inner, 1, ("row", i))
        if scrollbar:
            c.fill(x + w - 1, y + 1, 1, self.height, "░", "shade")
            size = max(1, self.height * self.height // len(self.rows))
            first = (self.height - size) * self.top // max(1, len(self.rows) - self.height)
            c.fill(x + w - 1, y + 1 + first, 1, size, "█", "shade")
            for j in range(self.height):
                c.hit(
                    x + w - 1,
                    y + 1 + j,
                    1,
                    1,
                    ("row", int(j * (len(self.rows) - 1) / max(1, self.height - 1))),
                )
