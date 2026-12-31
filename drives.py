"""Whole-disk monitoring from Linux block counters and system I/O pressure."""

import re
import time
from collections import deque
from math import ceil, log2
from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPalette, QPixmap
from PyQt5.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from charts import LIME, YELLOW, History, Meter, Stats, layout, line
from tables import Table, fmt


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


_COLUMNS = [
    ("name", "Disk", 67, ""),
    ("model", "Model", 177, ""),
    ("type", "Type", 47, ""),
    ("capacity", "Capacity", 71, "size"),
    ("busy", "Active", 60, "pct"),
    ("read_rate", "Read", 78, "rate"),
    ("write_rate", "Write", 78, "rate"),
    ("iops", "IOPS", 58, "number"),
    ("queue", "Queue", 54, "number"),
    ("latency", "Avg. ms", 64, "number"),
    ("inflight", "In progress", -93, "number"),
    ("reads", "Reads/sec", -90, "number"),
    ("writes", "Writes/sec", -90, "number"),
    ("read_ms", "Read ms", -78, "number"),
    ("write_ms", "Write ms", -78, "number"),
    ("read", "Total Read", -98, "size"),
    ("write", "Total Written", -102, "size"),
]


def _display(row):
    result = row.copy()
    for key in ("reads", "writes", "iops", "latency", "read_ms", "write_ms", "queue"):
        value = result[key]
        if value is not None:
            result[key] = (
                round(value, 2) if key not in ("reads", "writes", "iops") else round(value)
            )
    return result


def _color_key(color):
    image = QPixmap(17, 11)
    image.fill(Qt.black)
    painter = QPainter(image)
    painter.fillRect(2, 5, 13, 2, QColor(color))
    painter.end()
    key = QLabel()
    key.setPixmap(image)
    return key


class _Activity(QGroupBox):
    """One independent 0–100% active-time history per whole disk."""

    chosen = pyqtSignal(str)

    def __init__(self, name):
        super().__init__(name + "   Active Time")
        self.name = name
        self.setMinimumWidth(146)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        grid = layout(self, 0, 4, True)
        grid.setContentsMargins(7, 6, 7, 7)
        self.meter, self.plot = Meter(), History()
        self.meter.setFixedWidth(49)
        grid.addWidget(self.meter)
        grid.addWidget(self.plot, 1)
        self.setToolTip(
            "Time with I/O in progress, from 0 to 100%. Select this disk to see its transfer rates."
        )
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.chosen.emit(self.name)
        super().mousePressEvent(event)

    def sample(self, row):
        busy = row["busy"]
        self.meter.set(busy, line(busy, "%"))
        self.plot.add(busy)

    def select(self, selected):
        palette = self.palette()
        palette.setColor(QPalette.WindowText, QColor("#0a246a") if selected else QColor(Qt.black))
        self.setPalette(palette)
        font = self.font()
        font.setBold(selected)
        self.setFont(font)


class Drives(QWidget):
    """Active time for every disk. Select a meter or row to inspect transfers."""

    def __init__(self):
        super().__init__()
        main = layout(self, 9, 6)
        self.current = None
        self.disks, self.activity, self.histories = {}, {}, {}
        self.phase = 0
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(96)
        strip = QWidget()
        self.strip = layout(strip, 0, 7, True)
        self.scroll.setWidget(strip)
        self.empty = QLabel("No physical disk counters available.")
        self.empty.setAlignment(Qt.AlignCenter)
        self.strip.addWidget(self.empty)
        main.addWidget(self.scroll, 4)

        middle = QHBoxLayout()
        middle.setSpacing(9)
        self.box = QGroupBox("Disk Transfer Rate History")
        frame = layout(self.box, 0, 5)
        frame.setContentsMargins(8, 6, 8, 7)
        self.throughput = History()
        self.throughput.secondary = True
        self.throughput.colors = [LIME, YELLOW]
        self.throughput.setToolTip(
            "Green shows reads and yellow shows writes. The scale adjusts to the visible history."
        )
        frame.addWidget(self.throughput, 1)
        legend = QHBoxLayout()
        legend.setSpacing(5)
        self.read, self.write, self.scale = QLabel(), QLabel(), QLabel()
        for color, field in ((LIME, self.read), (YELLOW, self.write)):
            legend.addWidget(_color_key(color))
            legend.addWidget(field, 1)
        legend.addWidget(self.scale)
        frame.addLayout(legend)
        middle.addWidget(self.box, 5)
        self.stats = Stats(
            "Disk Activity",
            [
                "I/O operations/sec",
                "Read latency",
                "Write latency",
                "Avg. queue depth",
                "In progress",
                "Total read",
                "Total written",
            ],
        )
        self.stats.setToolTip(
            "Latency is the average time per completed request. Queue depth includes requests being serviced."
        )
        middle.addWidget(self.stats, 2)
        main.addLayout(middle, 5)

        self.table = Table("Drives", _COLUMNS, lambda r: r["name"], "name")
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(21)
        self.table.selectionUpdated.connect(self._selected)
        main.addWidget(self.table, 4)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.count, self.total_read, self.total_write, self.pressure = (QLabel() for _ in range(4))
        self.pressure.setToolTip(
            "Linux I/O pressure (some, avg10). The system-wide percentage of time "
            "one or more tasks were stalled on I/O, averaged over 10 seconds."
        )
        for label in (self.count, self.total_read, self.total_write):
            footer.addWidget(label)
            footer.addStretch()
        footer.addWidget(self.pressure)
        main.addLayout(footer)
        self.sample({"disks": []})

    def _pick(self, name):
        self.table.pick(lambda d: d["name"] == name)
        self.table.setFocus()

    def _selected(self):
        selection = self.table.item()
        row = self.disks.get(selection["name"]) if selection else None
        if row is None and self.disks:
            return
        name = row["name"] if row else None
        if name != self.current:
            self.current = name
            for disk, panel in self.activity.items():
                panel.select(disk == name)
            if name in self.activity:
                self.scroll.ensureWidgetVisible(self.activity[name], 2, 0)
        hist = self.histories.get(name, ())
        width = self.throughput.width() - 2
        recent = list(hist)[-min(110, max(28, width // 4)) :]
        peak = max([1024] + [value or 0 for point in recent for value in point])
        self.throughput.limit = 2 ** ceil(log2(peak))
        self.throughput.phase = self.phase
        self.throughput.values = hist
        self.throughput.update()
        self.box.setTitle("Disk Transfer Rate History" + ("    " + name if name else ""))
        self.stats.setTitle("Disk Activity" + ("    " + name if name else ""))
        if row is None:
            row = {}
        self.read.setText("Read   " + fmt(row.get("read_rate"), "rate"))
        self.write.setText("Write   " + fmt(row.get("write_rate"), "rate"))
        self.scale.setText("Scale   " + (fmt(self.throughput.limit, "rate") if name else "—"))
        self.stats.set(
            line(row.get("iops")),
            line(row.get("read_ms"), " ms", 2),
            line(row.get("write_ms"), " ms", 2),
            line(row.get("queue"), "", 2),
            fmt(row.get("inflight"), "number"),
            fmt(row.get("read"), "size"),
            fmt(row.get("write"), "size"),
        )

    def sample(self, snapshot):
        self.phase += 1
        rows = snapshot["disks"]
        self.disks = {d["name"]: d for d in rows}
        self.empty.setVisible(not rows)
        for old in self.activity.keys() - self.disks.keys():
            panel = self.activity.pop(old)
            self.strip.removeWidget(panel)
            panel.deleteLater()
            del self.histories[old]
        for i, row in enumerate(rows):
            name = row["name"]
            if name not in self.activity:
                panel = _Activity(name)
                panel.chosen.connect(self._pick)
                self.activity[name] = panel
                self.strip.insertWidget(i, panel, 1)
                self.histories[name] = deque(maxlen=180)
            self.activity[name].sample(row)
            self.histories[name].append((row["read_rate"], row["write_rate"]))
        # Limit empty space on large desktops but leave room for an optional
        # horizontal scroll bar when extra columns are enabled.
        self.table.setMaximumHeight(44 + 21 * max(4, len(rows)))
        self.table.fill([_display(d) for d in rows])
        if rows and not self.table.item():
            best = max(
                rows, key=lambda d: (d["busy"] or 0, (d["read_rate"] or 0) + (d["write_rate"] or 0))
            )
            self.table.pick(lambda d: d["name"] == best["name"])
        self.count.setText(f"{len(rows)} physical " + ("disk" if len(rows) == 1 else "disks"))
        for label, field, title in (
            (self.total_read, "read_rate", "Total read"),
            (self.total_write, "write_rate", "Total write"),
        ):
            rates = [d[field] for d in rows if d[field] is not None]
            label.setText(title + "   " + fmt(sum(rates) if rates else None, "rate"))
        self.pressure.setText(
            "System I/O pressure (10 s)   " + line(snapshot.get("io_pressure"), "%", 2)
        )
