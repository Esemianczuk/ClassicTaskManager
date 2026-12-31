"""Bounded XP-style charts. No terminal, GUI or system queries are made here.

Call Plots.sample once per completed task manager snapshot. Render any panel
on the same thread, including while the monitor is paused. The canvas owns
color mapping and box-drawing characters. All rectangles are in text cells.
"""

import unicodedata
from collections import deque
from math import ceil, log2

from temperatures import band, highlights, summary


def _number(n, suffix="", places=0):
    return "-" if n is None else f"{n:,.{places}f}{suffix}"


def _pct(value):
    return _number(value, "%")


def _ratio(value, maximum):
    return value / maximum * 100 if maximum and value is not None else None


def _size(value):
    if value is None:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024 or unit == "PB":
            return _number(value, " " + unit, int(unit != "B" and value < 100))
        value /= 1024


def _rate(n):
    return "-" if n is None else _size(n) + "/s"


def _split(length, count):
    """Even integer partitions with no lost cells."""
    for i in range(count):
        start = i * length // count
        yield start, (i + 1) * length // count - start


def _printable(s, ascii_only):
    # A device label may contain arbitrary characters. Never pass controls
    # or wide/combining glyphs through as single-cell labels.
    return "".join(
        (
            c
            if " " <= c <= "~"
            else (
                c
                if not ascii_only
                and c.isprintable()
                and unicodedata.east_asian_width(c) not in ("W", "F")
                and not unicodedata.category(c).startswith("M")
                else "?"
            )
        )
        for c in str(s)
    )


class _Area:
    """Small clipped text region. Canvas coordinates stay absolute."""

    def __init__(self, canvas, x, y, w, h, ascii_only):
        self.c, self.x, self.y = canvas, x, y
        self.w, self.h, self.ascii = max(0, w), max(0, h), ascii_only

    def sub(self, dx, dy, w, h):
        return _Area(
            self.c, self.x + dx, self.y + dy, min(self.w - dx, w), min(self.h - dy, h), self.ascii
        )

    def box(self, title):
        if self.w >= 5 and self.h >= 3:
            self.c.box(self.x, self.y, self.w, self.h, _printable(title, self.ascii)[: self.w - 5])
            return self.sub(1, 1, self.w - 2, self.h - 2)
        return self

    def write(self, x, y, text, style="face"):
        if 0 <= y < self.h and 0 <= x < self.w and text:
            self.c.text(self.x + x, self.y + y, text[: self.w - x], style)

    def heading(self, text, suffix="", readings=()):
        text = _printable(text, self.ascii)
        suffix = _printable(suffix, self.ascii)
        space = self.w - 2
        if suffix and len(suffix) + 14 < space:
            right = self.w - 1 - len(suffix)
            self.write(right, 0, suffix, "blue")
            # Only recolor actual numbers, preserving labels and unit colors.
            pos = 0
            for reading in readings:
                digits = f"{reading:.0f}"
                index = suffix.find(digits + ("C" if self.ascii else "°C"), pos)
                if index >= 0:
                    self.write(right + index, 0, digits, band(reading))
                    pos = index + len(digits)
            space -= len(suffix) + 2
        if len(text) > space > 8:
            text = text[: space - 3].rstrip() + "..."
        self.write(1, 0, text[: max(space, 0)], "bold")

    def fields(self, y, pairs):
        """Pack complete key/value pairs. Compact panels drop secondary fields."""
        x = 1
        for key, value in pairs:
            key = key + " " if key else ""
            width = len(key) + len(value)
            if x + width > self.w and x > 1:
                continue
            self.write(x, y, key)
            self.write(x + len(key), y, value, "blue")
            x += width + 3

    def fill(self, style):
        if self.w and self.h:
            self.c.fill(self.x, self.y, self.w, self.h, " ", style)


def _meter(area, title, percentage, value, kernel=None):
    a = area.box(title)
    a.fill("graph")
    bars = a.h - 1
    units = 1 if a.ascii else 2
    lit = round(bars * units * min(100, max(0, percentage or 0)) / 100)
    red = round(bars * min(100, max(0, kernel or 0)) / 100)
    width = max(1, min(5, (a.w - 3) // 2))
    for level in range(bars):
        filled = min(units, max(0, lit - level * units))
        color = "grid" if not filled else "red" if level < red else "graph"
        block = (".#" if a.ascii else "░▄█")[filled]
        strip = block * width
        a.write(max(0, (a.w - 2 * width - 1) // 2), bars - 1 - level, strip + " " + strip, color)
    a.write(max(0, (a.w - len(value)) // 2), bars, value, "graph")


# The Unicode Braille block uses two columns of four dots per cell.
_DOTS = ((1, 2, 4, 64), (8, 16, 32, 128))


def _trace(area, points, field, scale, style):
    """Rasterize connected telemetry, leaving actual gaps for missing samples."""
    w, h = area.w, area.h
    step = max(1, w // 48)
    count = min(len(points), ceil(w / step) + 1)
    height = h * (1 if area.ascii else 4) - 1
    last = None
    for i in reversed(range(count)):
        x = w - 1 - i * step
        value = points[-1 - i][field]
        if value is None:
            last = None
            continue
        target = round((1 - min(1, max(0, value / scale))) * height)
        if last is None:
            last = target
            start = x
        else:
            start = x - step + 1
        old = last
        for col in range(start, x + 1):
            new = round(target + (last - target) * (x - col) / step)
            if area.ascii:
                if h == 1:
                    area.write(col, 0, "._-=*#"[round(min(1, max(0, value / scale)) * 5)], style)
                else:
                    for row in range(min(old, new), max(old, new) + 1):
                        area.write(col, row, "*" if row == new else "|", style)
            else:
                middle = (new + old) // 2
                cells = {}
                for side, first, end in ((0, old, middle), (1, middle, new)):
                    for row in range(min(first, end), max(first, end) + 1):
                        cells[row // 4] = cells.get(row // 4, 0) | _DOTS[side][row % 4]
                for row, dots in cells.items():
                    area.write(col, row, chr(0x2800 + dots), style)
            old = new
        last = target


def _plot(area, points, field=0, scale=100, second=None, color="graph"):
    """Green grid with the latest sample on the right. No synthetic backfill."""
    if not area.w or not area.h:
        return
    horiz, vert, cross = ("-", "|", "+") if area.ascii else ("─", "│", "┼")
    for y in range(area.h):
        ruled = area.h > 2 and (area.h - 1 - y) % 3 == 0
        row = (cross if ruled else vert) + (horiz if ruled else " ") * 7
        area.write(0, y, (row * (1 + area.w // 8))[: area.w], "grid")
    if second:
        _trace(area, points, second[0], scale, second[1])
    _trace(area, points, field, scale, color)


def _core_grid(area, ids, histories, clocks, kernel):
    # Keep a uniform header layout even when a partial row is available.
    if not area.w or not area.h or not ids:
        return
    count = len(ids)
    cols = max(1, ceil(count / area.h))
    while cols < count and cols * 2 <= area.w // 7 and ceil(count / cols) > area.h // 3:
        cols *= 2
    if count == 64 and area.w >= 48 and area.h >= 4:
        cols = 8 if area.h >= 16 or (area.h >= 8 and area.w < 112) else 16
    cols = min(cols, count, area.w)
    rows = min(area.h, ceil(count / cols))
    min_width = area.w // cols - int(cols > 1)
    headers = area.h >= 2 * rows and min_width >= 3
    columns = list(_split(area.w, cols))
    area.fill("grid")
    for r, (y, height) in enumerate(_split(area.h, rows)):
        for c, (x, width) in enumerate(columns):
            i = r * cols + c
            if i >= count:
                return
            number = ids[i]
            tile = area.sub(x, y, width - (width > 2 and c < cols - 1), height)
            label = f"{number:02}"
            if headers:
                label_width = min_width - len(label) - 1
                freq = clocks.get(number)
                speed = _number(freq, " GHz", 2)
                if len(speed) > label_width:
                    speed = _number(freq, "", 2 if label_width >= 4 else 1)
                tile.write(0, 0, label, "white")
                if len(speed) <= label_width:
                    tile.write(tile.w - len(speed), 0, speed, "cyan")
                tile = tile.sub(0, 1, tile.w, tile.h - 1)
            elif min_width >= len(label) + 3:
                tile.write(0, 0, label, "white")
                tile = tile.sub(len(label), 0, tile.w - len(label), tile.h)
            _plot(tile, histories["core", number], second=(1, "red") if kernel else None)


class Plots:
    def __init__(self, ascii=False):
        self.ascii = ascii
        self.history = {}
        self.sample({})

    def sample(self, snapshot):
        """Append a sample to every device, regardless of the active tab."""
        old, self.history = self.history, {}

        def add(key, *values):
            samples = old.get(key)
            if samples is None:
                samples = deque(maxlen=192)
            samples.append(values)
            self.history[key] = samples

        cpu = snapshot.get("cpu") or [(None, None)]
        self.cpu, self.kernel = cpu[0]
        self.ids = snapshot.get("cpu_ids", list(range(len(cpu) - 1)))[: len(cpu) - 1]
        self.clocks = dict(zip(self.ids, snapshot.get("ghz", [])))
        self.model = snapshot.get("cpu_model") or "Processor"
        self.temperatures = snapshot.get("temperatures") or []
        self.mem = snapshot.get("mem", {})
        self.ram = _ratio(self.mem.get("InUse"), self.mem.get("MemTotal"))
        self.pressure = snapshot.get("io_pressure")
        self.uptime = snapshot.get("uptime")
        self.handles = snapshot.get("handles")
        tasks = snapshot.get("processes")
        self.processes = len(tasks) if tasks is not None else None
        self.threads = sum(p.get("threads", 0) or 0 for p in tasks) if tasks is not None else None
        if snapshot:
            add("cpu", self.cpu, self.kernel)
            add("mem", self.ram)
        for ident, (value, kernel) in zip(self.ids, cpu[1:]):
            add(("core", ident), value, kernel)

        self.disks, self.adapters, self.gpus = {}, {}, []
        for row in snapshot.get("disks", ()):
            name = row["name"]
            key = "disk", name, row.get("model"), row.get("capacity")
            self.disks[name] = row, key
            add(key, row.get("busy"), row.get("read_rate"), row.get("write_rate"))
        for row in snapshot.get("net", ()):
            name = row["name"]
            key = "net", name
            self.adapters[name] = row, key
            add(key, row.get("usage"), row.get("rx"), row.get("tx"))
        # The same application can have two different traffic histories.
        # Never combine loopback samples with the external-only series.
        self.network_totals = {}
        for scope in ("net_apps", "net_external"):
            entries = snapshot.get(scope, ())
            for row in entries:
                if row.get("id") is not None:
                    add((scope, row["id"]), row.get("rx"), row.get("tx"), row.get("total"))
            if entries:
                # The sampler assigns a socket to at most one entry. Exclude
                # unavailable samples, and never turn a missing rate into 0.
                totals = {"name": "All Applications"}
                for field in ("rx", "tx", "total", "tcp", "udp", "listeners"):
                    known = [r[field] for r in entries if r.get(field) is not None]
                    totals[field] = sum(known) if known else None
                self.network_totals[scope] = totals
                add((scope, None), totals["rx"], totals["tx"], totals["total"])
        for i, row in enumerate(snapshot.get("gpus", ())):
            key = "gpu", row.get("uuid") or row.get("index", i)
            self.gpus.append((row, key))
            add(
                key,
                row.get("gpu"),
                _ratio(row.get("used"), row.get("total")),
                row.get("encoder"),
                row.get("decoder"),
                row.get("memory"),
            )
        self.gpu_error = snapshot.get("gpu_error")

    def _panel(self, canvas, x, y, w, h):
        area = _Area(canvas, x, y, w, h, self.ascii)
        area.fill("face")
        return area

    def performance(self, canvas, x, y, w, h, per_core=False, kernel=False):
        a = self._panel(canvas, x, y, w, h)
        if not self.history:
            a.heading("Collecting performance data...")
            return
        valid = [n for n in self.clocks.values() if n is not None]
        avg = _number(sum(valid) / len(valid) if valid else None, " GHz", 2)
        peak = _number(max(valid, default=None), " GHz", 2)
        speeds = f"{len(self.ids)} CPUs   Avg {avg}"
        if w >= 94:
            speeds += "   Max " + peak
        temps = summary(self.temperatures, ascii=self.ascii)
        speeds_below = bool(temps and len(temps) + len(speeds) + len(self.model) + 8 > w)
        right = temps if speeds_below else "   ".join(filter(None, (speeds, temps)))
        a.heading(self.model, right, [r["celsius"] for r in highlights(self.temperatures)])
        mem = self.mem
        used = _size(mem.get("InUse"))
        total = _size(mem.get("MemTotal"))
        if w < 40 or h < 9:
            a.fields(1, [("CPU", _pct(self.cpu)), ("RAM", used), ("Avg", avg)])
            _plot(a.sub(0, 2, w, h - 2), self.history["cpu"], second=(1, "red") if kernel else None)
            return
        per_core = per_core and bool(self.ids)
        stats = 10 if h >= 29 else 5 if h >= 18 else 2 if h >= 14 else 1
        if per_core and len(self.ids) >= 48 and 28 <= h < 33:
            stats = 5
        cpu_h = round((h - 1 - stats) * (0.66 if per_core else 0.54))
        if per_core and len(self.ids) == 64:
            available = h - 1 - stats
            # Fit 8 x 8 clocks and traces before growing the memory plot.
            if available >= 22:
                cpu_h = max(cpu_h, 18)
            elif available >= 14:
                cpu_h = max(cpu_h, 10)
            elif available >= 10:
                cpu_h = 6
        mem_h = h - 1 - stats - cpu_h
        mw = 14 if w >= 72 else 12
        _meter(
            a.sub(0, 1, mw, cpu_h),
            "CPU Usage",
            self.cpu,
            _pct(self.cpu),
            self.kernel if kernel else None,
        )
        _meter(a.sub(0, 1 + cpu_h, mw, mem_h), "Mem Usage", self.ram, used)
        cpu_title = "CPU Usage History"
        if speeds_below:
            if w < 72:
                cpu_title = "CPU History  " + avg
            else:
                cpu_title += "  " + speeds
        elif per_core:
            cpu_title += f"  {len(self.ids)} CPUs / GHz"
        if kernel:
            cpu_title += f"  Kernel {_pct(self.kernel)}"
        screen = a.sub(mw, 1, w - mw, cpu_h).box(cpu_title)
        if per_core:
            _core_grid(screen, self.ids, self.history, self.clocks, kernel)
        else:
            _plot(screen, self.history["cpu"], second=(1, "red") if kernel else None)
        title = "Physical Memory Usage History" if w >= 73 else "RAM"
        _plot(
            a.sub(mw, 1 + cpu_h, w - mw, mem_h).box(f"{title}  {used} / {total}  {_pct(self.ram)}"),
            self.history["mem"],
        )
        self._stats(a.sub(0, h - stats, w, stats))

    def _stats(self, area):
        mem = self.mem
        tasks = [
            ("Processes", _number(self.processes)),
            ("Threads", _number(self.threads)),
            ("Handles", _number(self.handles)),
        ]
        commit = _size(mem.get("Committed_AS"))
        limit = _size(mem.get("CommitLimit"))
        up = "-"
        if self.uptime is not None:
            days, seconds = divmod(int(self.uptime), 86400)
            hours, seconds = divmod(seconds, 3600)
            up = f"{days}:{hours:02}:{seconds//60:02}:{seconds%60:02}"
        if area.h < 5:
            area.fields(0, tasks + [("Up", up)])
            area.fields(
                1,
                [
                    ("Commit", commit + " / " + limit),
                    ("Available", _size(mem.get("MemAvailable"))),
                    ("Swap", _size(mem.get("SwapUsed"))),
                ],
            )
            return
        blocks = [
            ("Totals", tasks),
            (
                "Physical Memory",
                [
                    ("Total", _size(mem.get("MemTotal"))),
                    ("Available", _size(mem.get("MemAvailable"))),
                    ("Cache", _size(mem.get("Cache"))),
                ],
            ),
            (
                "Commit Charge",
                [("Total", commit), ("Limit", limit), ("Swap", _size(mem.get("SwapUsed")))],
            ),
            (
                "System",
                [
                    ("Up", up),
                    ("CPUs", _number(len(self.ids))),
                    ("I/O PSI", _number(self.pressure, "%", 2)),
                ],
            ),
            (
                "Kernel Memory",
                [
                    ("Slab", _size(mem.get("Slab"))),
                    ("Reclaim", _size(mem.get("SReclaimable"))),
                    ("In use", _size(mem.get("SUnreclaim"))),
                ],
            ),
            (
                "Disk I/O",
                [
                    ("Read", _rate(self._aggregate("read_rate"))),
                    ("Write", _rate(self._aggregate("write_rate"))),
                    ("Drives", _number(len(self.disks))),
                ],
            ),
        ]
        for i, (title, lines) in enumerate(blocks):
            x, width = list(_split(area.w, 3))[i % 3]
            group = area.sub(x, i // 3 * 5, width, 5)
            if not group.h:
                break
            box = group.box(title)
            for y, (key, value) in enumerate(lines):
                label = key[: max(0, box.w - len(value) - 2)]
                box.write(1, y, label)
                box.write(max(0, box.w - len(value) - 1), y, value, "blue")

    def _aggregate(self, field):
        values = [d.get(field) for d, key in self.disks.values() if d.get(field) is not None]
        return sum(values) if values else None

    def graphics(self, canvas, x, y, w, h, gpu_index=0):
        a = self._panel(canvas, x, y, w, h)
        if not (0 <= gpu_index < len(self.gpus)):
            a.box("GPU").heading(self.gpu_error or "No NVIDIA GPU data available.")
            return
        d, key = self.gpus[gpu_index]
        hist = self.history[key]
        usage, _, enc, dec, controller = hist[-1]
        name = f"GPU {d.get('index',gpu_index)}   {d.get('name','NVIDIA GPU')}"
        sensors = (
            f"Fan {_pct(d.get('fan'))}   {_number(d.get('watts'))} / {_number(d.get('limit'))} W"
        )
        self._device_heading(a, name, sensors, d)
        vram = _size(d.get("used")) + " / " + _size(d.get("total"))
        if h < 5 or w < 45:
            a.fields(1, [("GPU", _pct(usage)), ("VRAM", vram)])
            _plot(a.sub(0, 2, w, h - 2), hist, second=(4, "yellow"))
            return
        large = h >= 11
        mw = 14 if large and w >= 72 else 0
        if mw:
            _meter(a.sub(0, 1, mw, h - 2), "GPU Usage", usage, _pct(usage))
        if large:
            tiles = [
                a.sub(mw + dx, 1 + dy, width, height)
                for dy, height in _split(h - 2, 2)
                for dx, width in _split(w - mw, 2)
            ]
        else:
            codec = max(13, w // 6) if w >= 65 else w // 6
            widths = [w // 4, w - 2 * codec - w // 4, codec, codec]
            tiles = [a.sub(sum(widths[:i]), 1, width, h - 2) for i, width in enumerate(widths)]
        titles = [
            ("GPU Usage History", "GPU", _pct(usage)),
            ("Video Memory", "VRAM", vram),
            ("Video Encode", "Enc", _pct(enc)),
            ("Video Decode", "Dec", _pct(dec)),
        ]
        for i, (tile, (longname, shortname, value)) in enumerate(zip(tiles, titles)):
            label = longname if len(longname) + len(value) + 6 <= tile.w else shortname
            _plot(tile.box(label + " " + value), hist, i, second=(4, "yellow") if i == 0 else None)
        a.fields(
            h - 1,
            [
                ("Core", _number(d.get("core_clock"), " MHz")),
                ("Memory", _number(d.get("mem_clock"), " MHz")),
                ("Mem I/O", _pct(controller)),
                ("", f"P{d['pstate']}" if d.get("pstate") is not None else "-"),
                ("Driver", _printable(d.get("driver") or "-", self.ascii)),
            ],
        )

    def drives(self, canvas, x, y, w, h, selected_name=None):
        self._transfers(self._panel(canvas, x, y, w, h), self.disks, selected_name, True)

    def network(self, canvas, x, y, w, h, selected_name=None):
        self._transfers(self._panel(canvas, x, y, w, h), self.adapters, selected_name, False)

    def _device_heading(self, area, heading, suffix, row):
        temp = row.get("temp")
        if temp is None:
            area.heading(heading, suffix)
            return
        label = f"{temp:.0f}" + ("C" if self.ascii else "°C")
        area.heading(heading, label + "   " + suffix, (temp,))

    def network_app(self, canvas, x, y, w, h, row, local=True, show_all=True):
        """Selected application TCP rates. UDP is a socket count only."""
        a = self._panel(canvas, x, y, w, h)
        scope = "net_apps" if local else "net_external"
        if not row and show_all:
            row = self.network_totals.get(scope)
        key = (scope, (row or {}).get("id"))
        hist = self.history.get(key)
        if not row or not hist:
            a.box("TCP Activity").heading("Select an application to view TCP transfer rates.")
            return
        name = row.get("name") or "Unattributed"
        if row.get("pid") is not None:
            name += f"   PID {row['pid']}"
        count = 3 if w >= 96 else 2
        panels = list(_split(w, count))
        visible = max(ceil((n - 2) / max(1, (n - 2) // 48)) + 1 for _, n in panels)
        peak = max([1024] + [v for p in list(hist)[-visible:] for v in p if v is not None])
        scale = 2 ** ceil(log2(peak))
        suffix = "Scale  " + _rate(scale)
        if count == 2:
            suffix = "TCP total  " + _rate(hist[-1][2]) + "   " + suffix
        a.heading(name, suffix)
        footer = 1 if h >= 5 else 0
        for i, (dx, width) in enumerate(panels):
            label = ("TCP Receive", "TCP Send", "TCP Total")[i] + "  " + _rate(hist[-1][i])
            plot = a.sub(dx, 1, width, h - 1 - footer).box(label)
            _plot(plot, hist, i, scale, color=("graph", "yellow", "cyan")[i])
        if footer:
            fields = [
                ("TCP data sockets", _number(row.get("tcp"))),
                ("UDP sockets", _number(row.get("udp"))),
                ("TCP listeners", _number(row.get("listeners"))),
            ]
            if row.get("members") is not None:
                fields.append(("Processes", _number(row["members"])))
            a.fields(h - 1, fields)

    def _transfers(self, a, devices, selected, disk):
        w, h = a.w, a.h
        title = "Disk Activity" if disk else "Network Activity"
        if selected is None and devices:
            selected = max(
                devices, key=lambda name: sum(v or 0 for v in self.history[devices[name][1]][-1][1:])
            )
        if selected not in devices:
            a.box(title).heading("No counters available for this device.")
            return
        d, key = devices[selected]
        hist = self.history[key]
        active, inbound, outbound = hist[-1]
        if disk:
            heading = (
                f"{selected}   {d.get('model','')}   {d.get('type','')}   {_size(d.get('capacity'))}"
            )
            labels = ("Active", "Read", "Write")
            fields = [
                ("IOPS", _number(d.get("iops"))),
                ("Avg", _number(d.get("latency"), " ms", 2)),
                ("Queue", _number(d.get("queue"), "", 2)),
                ("In flight", _number(d.get("inflight"))),
                ("I/O PSI", _number(self.pressure, "%", 2)),
            ]
            totals = [
                ("Total read", _size(d.get("read"))),
                ("Written", _size(d.get("write"))),
                ("Read", _number(d.get("read_ms"), " ms", 2)),
                ("Write", _number(d.get("write_ms"), " ms", 2)),
            ]
        else:
            heading = f"{selected}   {d.get('status','')}   {_number(d.get('speed'),' Mbps')}"
            labels = ("Link", "Receive", "Send")
            fields = [
                ("Received", _size(d.get("received"))),
                ("Sent", _size(d.get("sent"))),
                ("Errors", _number(d.get("errors"))),
                ("Dropped", _number(d.get("drops"))),
            ]
            totals = []
        if w < 46 or h < 5:
            a.heading(heading)
            a.fields(1, [(labels[1], _rate(inbound)), (labels[2], _rate(outbound))])
            _plot(a.sub(0, 2, w, h - 2), hist)
            return
        footer = 2 if totals and h >= 10 else 1
        chart_h = h - 1 - footer
        meter_w = max(16, w // 5)
        width = ceil((w - meter_w) / 2)
        count = ceil(width / max(1, width // 48)) + 1
        peak = max([1024] + [v or 0 for point in list(hist)[-count:] for v in point[1:]])
        scale = 2 ** ceil(log2(peak))
        self._device_heading(a, heading, "Scale  " + _rate(scale), d)
        _plot(a.sub(0, 1, meter_w, chart_h).box(labels[0] + " " + _pct(active)), hist)
        for i, (dx, size) in enumerate(_split(w - meter_w, 2), 1):
            level = labels[i] + " " + _rate(hist[-1][i])
            plot = a.sub(meter_w + dx, 1, size, chart_h).box(level)
            _plot(plot, hist, i, scale, color="graph" if i == 1 else "yellow")
        a.fields(h - footer, fields)
        if footer == 2:
            a.fields(h - 1, totals)
