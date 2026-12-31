"""Whole-disk monitoring from Linux block counters and system I/O pressure."""

from collections import deque
from math import ceil, log2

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
from tables import Table, fmt, temperature_text


from blockinfo import DriveMonitor as DriveMonitor
from columns import D_COLUMNS as _COLUMNS


def _display(row):
    result = row.copy()
    for key in ("reads", "writes", "iops", "latency", "read_ms", "write_ms", "queue"):
        value = result[key]
        if value is not None:
            result[key] = round(value, 2) if key not in ("reads", "writes", "iops") else round(value)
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
        left = layout(None, 0, 1)
        left.addWidget(self.meter, 1)
        self.temp = QLabel()
        self.temp.setTextFormat(Qt.RichText)
        self.temp.setAlignment(Qt.AlignCenter)
        self.temp.hide()
        left.addWidget(self.temp)
        grid.addLayout(left)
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
        reading = row.get("temp")
        self.temp.setVisible(reading is not None)
        self.temp.setText(temperature_text(reading))
        self.temp.setToolTip("Drive temperature. See View → Temperatures for source and sample age.")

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
        self.pressure.setText("System I/O pressure (10 s)   " + line(snapshot.get("io_pressure"), "%", 2))
