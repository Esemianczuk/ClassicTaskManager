"""Task Manager history plots, LED meters, and counter groups."""

from collections import deque
from html import escape
from math import ceil, sqrt, log10
from PyQt5.QtCore import Qt, QPoint, QRect
from PyQt5.QtGui import QColor, QPainter, QPolygon
from PyQt5.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QPushButton,
    QGroupBox,
    QComboBox,
    QCheckBox,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
)
from classic import bevel, Dialog
from temperatures import highlights
from tables import size, duration, Table, N_COLUMNS, G_COLUMNS, fmt, temperature_text

LIME = "#00ff00"
RED = "#ff2222"
YELLOW = "#ffff00"
GREEN = "#008000"


def layout(parent, margin=8, gap=6, horizontal=False):
    box = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(gap)
    return box


def framed(title, widget):
    box = QGroupBox(title)
    grid = layout(box, 0)
    grid.setContentsMargins(8, 6, 8, 8)
    grid.addWidget(widget)
    return box


def line(n, suffix="", digits=0):
    return "—" if n is None else f"{n:.{digits}f}" + suffix


def percent(n, d):
    return n * 100 / d if n is not None and d else None


class History(QWidget):
    def __init__(self):
        super().__init__()
        self.values = deque(maxlen=180)
        self.phase = 0
        self.secondary = False
        self.limit = 100
        self.colors = [LIME, RED, YELLOW]
        self.setMinimumSize(48, 39)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def add(self, *point):
        self.values.append(point)
        self.phase += 1
        if self.isVisible():
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        bevel(p, self.rect(), "#808080", "white")
        r = self.rect().adjusted(1, 1, -1, -1)
        p.fillRect(r, Qt.black)
        p.setClipRect(r)
        w, h = r.width(), r.height()
        count = min(110, max(28, w // 4))
        step = (w - 1) / (count - 1)
        p.setPen(QColor(GREEN))
        for y in range(r.bottom() - 9, 0, -10):
            p.drawLine(r.left(), y, r.right(), y)
        x = r.right() - round(self.phase * step) % 10
        while x > 0:
            p.drawLine(x, 1, x, r.bottom())
            x -= 10
        pts = list(self.values)[-count:]
        for i, color in enumerate(self.colors if self.secondary else self.colors[:1]):
            path = QPolygon()
            p.setPen(QColor(color))
            for j, row in enumerate(reversed(pts)):
                if i >= len(row) or row[i] is None:
                    if len(path):
                        p.drawPolyline(path)
                        p.drawPoint(path[0])
                        path = QPolygon()
                    continue
                frac = max(0, min(1, row[i] / self.limit))
                path.append(QPoint(r.right() - round(j * step), r.bottom() - round(frac * (h - 1))))
            if len(path):
                p.drawPolyline(path)
                p.drawPoint(path[0])


class Meter(QWidget):
    def __init__(self):
        super().__init__()
        self.value, self.kernel, self.text = None, None, "—"
        self.setMinimumSize(62, 62)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set(self, val, text, kernel=None):
        self.value, self.text, self.kernel = val, text, kernel
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        bevel(p, self.rect(), "#808080", "#fff")
        p.fillRect(self.rect().adjusted(1, 1, -1, -1), Qt.black)
        w, h = self.width(), self.height()
        layers = max(2, (h - 32) // 4)
        bar = min(19, (w - 16) // 2)
        for i in range(layers):
            c = "#004000"
            if self.value is not None and i < round(layers * self.value / 100):
                c = LIME
            if self.kernel is not None and i < round(layers * self.kernel / 100):
                c = RED
            for x in (w // 2 - 1 - bar, w // 2 + 1):
                p.fillRect(x, h - 26 - i * 4, bar, 3, QColor(c))
        p.setPen(QColor(LIME))
        p.drawText(QRect(1, h - 22, w - 2, 20), Qt.AlignCenter, self.text)


class Stats(QGroupBox):
    def __init__(self, title, keys):
        super().__init__(title)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(11, 6, 11, 7)
        self.grid.setSpacing(1)
        self.fields = []
        for i, k in enumerate(keys):
            self.grid.addWidget(QLabel(k), i, 0)
            label = QLabel("—")
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.grid.addWidget(label, i, 1)
            self.fields.append(label)
        self.grid.setColumnStretch(1, 1)

    def set(self, *vals):
        for lbl, val in zip(self.fields, vals):
            lbl.setText(str(val))


class CpuGrid(QWidget):
    def __init__(self):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(2)
        self.all = History()
        self.charts = []
        self.ids = []
        self.grid.addWidget(self.all, 0, 0)
        self.per_core = False
        self.kernel = False

    def rebuild(self):
        while self.grid.count():
            self.grid.takeAt(0).widget().hide()
        if not self.per_core or not self.charts:
            self.grid.addWidget(self.all, 0, 0)
            self.all.show()
        else:
            cols = ceil(sqrt(len(self.charts) * 2))
            for n in range(cols, cols + 6):
                if len(self.charts) % n == 0:
                    cols = n
                    break
            for i, chart in enumerate(self.charts):
                self.grid.addWidget(chart, i // cols, i % cols)
                chart.show()

    def sample(self, cpu, ids, clocks):
        if self.ids != ids:
            self.ids = ids[:]
            for ch in self.charts:
                ch.deleteLater()
            self.charts = [History() for _ in cpu[1:]]
            for ch in self.charts:
                ch.setMinimumSize(15, 15)
            self.rebuild()
        for i, (chart, (v, k)) in enumerate(zip([self.all] + self.charts, cpu)):
            chart.secondary = self.kernel
            chart.add(v, k)
            if i or not self.per_core:
                chart.setToolTip(
                    ("CPU " + str(ids[i - 1]) if i else "All processors")
                    + "   "
                    + line(v, "%")
                    + "    Kernel   "
                    + line(k, "%")
                    + ("    " + line(clocks[i - 1], " GHz", 2) if i else "")
                )


class Performance(QWidget):
    def __init__(self):
        super().__init__()
        self.main = layout(self, 9, 5)
        self.processor = QWidget()
        row = layout(self.processor, 0, 8, True)
        self.model = QLabel()
        self.model.setTextFormat(Qt.PlainText)
        self.model.setMinimumWidth(40)
        self.model.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.speed = QLabel()
        self.speed.setToolTip(
            "Average of reported logical CPU frequencies, including idle CPUs, and the fastest current reading."
        )
        row.addWidget(self.model, 1)
        row.addWidget(self.speed)
        self.main.addWidget(self.processor)
        self.thermal_strip = QWidget()
        self.sensor_history = {}
        thermal = layout(self.thermal_strip, 0, 5, True)
        self.temperatures = QLabel()
        self.temperatures.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.temperatures.setTextFormat(Qt.RichText)
        self.sensors = QPushButton("&Temperatures...")
        thermal.addWidget(self.temperatures, 1)
        thermal.addWidget(self.sensors)
        self.main.addWidget(self.thermal_strip)
        self.thermal_strip.hide()
        self.cpu, self.memory = Meter(), Meter()
        self.history = CpuGrid()
        self.memhistory = History()
        self.graph = QGridLayout()
        self.graph.setContentsMargins(0, 0, 0, 0)
        self.graph.setVerticalSpacing(4)
        self.graph.setHorizontalSpacing(10)
        self.graph.addWidget(framed("CPU Usage", self.cpu), 0, 0)
        self.cpu_box = framed("CPU Usage History", self.history)
        self.graph.addWidget(self.cpu_box, 0, 1)
        self.graph.addWidget(framed("Mem Usage", self.memory), 1, 0)
        self.mem_box = framed("Physical Memory Usage History", self.memhistory)
        self.graph.addWidget(self.mem_box, 1, 1)
        self.graph.setColumnMinimumWidth(0, 91)
        self.graph.setColumnStretch(1, 1)
        self.graph.setRowStretch(0, 5)
        self.graph.setRowStretch(1, 4)
        self.main.addLayout(self.graph, 1)
        self.details = QWidget()
        cols = layout(self.details, 0, 10, True)
        left = QVBoxLayout()
        mid = QVBoxLayout()
        right = QVBoxLayout()
        self.totals = Stats("Totals", ["Handles", "Threads", "Processes"])
        self.commit = Stats("Commit Charge (MB)", ["Total", "Limit", "Swap in use"])
        self.physical = Stats("Physical Memory (MB)", ["Total", "Available", "System Cache"])
        self.kernelmem = Stats("Kernel Memory (MB)", ["Slab", "Reclaimable", "Nonreclaimable"])
        self.system = Stats("System", ["Up Time", "Processors", "I/O Read", "I/O Write"])
        left.addWidget(self.totals)
        left.addWidget(self.commit)
        mid.addWidget(self.physical)
        mid.addWidget(self.kernelmem)
        right.addWidget(self.system, 1)
        self.resources = QPushButton("&Resource Monitor...")
        right.addWidget(self.resources)
        for col in (left, mid, right):
            cols.addLayout(col, 1)
        self.main.addWidget(self.details)
        self.totals.setToolTip("Handles shows the system-wide Linux allocated file handle count.")
        self.commit.setToolTip(
            "Linux Committed_AS and CommitLimit, plus used swap. Overcommit can exceed the limit."
        )
        self.physical.setToolTip(
            "Available includes reclaimable memory. Cache includes reclaimable slab."
        )

    def sample(self, s):
        cpu, mem = s["cpu"], s["mem"]
        ids = s.get("cpu_ids", list(range(len(cpu) - 1)))
        clocks = s.get("ghz", [None] * len(ids))
        self.history.sample(cpu, ids, clocks)
        self.model.setText(s["cpu_model"])
        self.model.setToolTip(s["cpu_model"])
        readings = s.get("temperatures", [])
        previous, self.sensor_history = self.sensor_history, {}
        for row in readings:
            key = row["id"]
            series = previous.get(key, deque(maxlen=180))
            series.append((row["celsius"],))
            self.sensor_history[key] = series
        self.thermal_strip.setVisible(bool(readings) and not getattr(self.window(), "compact", False))
        self.thermal_strip.setToolTip(
            "<qt>"
            + "<br>".join(
                escape(row["name"]) + "  " + temperature_text(row["celsius"]) for row in readings
            )
            + "</qt>"
        )
        self.temperatures.setText(
            "&nbsp;".join(
                f'{escape(row["name"])}&nbsp; {temperature_text(row["celsius"])} &nbsp; &nbsp;'
                for row in highlights(readings)
            )
        )
        valid = [n for n in clocks if n is not None]
        average = sum(valid) / len(valid) if valid else None
        self.speed.setText(
            f"{len(ids)} logical CPUs     Average  {line(average,' GHz',2)}     Fastest  {line(max(valid,default=None),' GHz',2)}"
        )
        self.cpu.set(cpu[0][0], line(cpu[0][0], "%"), cpu[0][1] if self.history.kernel else None)
        self.cpu.setToolTip(s["cpu_model"])
        used = percent(mem["InUse"], mem["MemTotal"])
        self.memory.set(used, size(mem["InUse"]))
        self.memory.setToolTip(size(mem["InUse"]) + " / " + size(mem["MemTotal"]))
        self.memhistory.add(used)
        self.totals.set(s["handles"], sum(p["threads"] for p in s["processes"]), len(s["processes"]))

        def values(*keys):
            return [str(mem.get(k, 0) // 1048576) for k in keys]

        self.physical.set(*values("MemTotal", "MemAvailable", "Cache"))
        self.commit.set(*values("Committed_AS", "CommitLimit", "SwapUsed"))
        self.kernelmem.set(*values("Slab", "SReclaimable", "SUnreclaim"))
        days, secs = divmod(int(s["uptime"]), 86400)

        def bandwidth(key):
            values = [d[key] for d in s["disks"] if d[key] is not None]
            return fmt(sum(values) if values else None, "rate")

        self.system.set(
            f"{days}:{duration(secs).zfill(8)}",
            len(cpu) - 1,
            bandwidth("read_rate"),
            bandwidth("write_rate"),
        )


class Network(QWidget):
    def __init__(self):
        super().__init__()
        main = layout(self)
        self.box = QGroupBox("Network Utilization")
        h = layout(self.box, 0)
        h.setContentsMargins(9, 6, 9, 7)
        self.chart = History()
        self.chart.secondary = True
        self.chart.colors = [LIME, RED, YELLOW]
        h.addWidget(self.chart, 1)
        self.caption = QLabel()
        h.addWidget(self.caption)
        main.addWidget(self.box, 2)
        self.table = Table("Networking", N_COLUMNS, lambda r: r["name"], "name")
        self.table.selectionUpdated.connect(self.changed)
        main.addWidget(self.table, 1)
        self.all = QCheckBox("Show &virtual adapters")
        self.all.toggled.connect(self.populate)
        main.addWidget(self.all)
        self.adapters = []
        self.current = None
        self.history = {}

    def sample(self, s):
        self.adapters = s["net"]
        self.history = {
            r["name"]: self.history.get(r["name"], deque(maxlen=180)) for r in self.adapters
        }
        for r in self.adapters:
            hist = self.history[r["name"]]
            tx, rx = r["tx"], r["rx"]
            hist.append(((tx + rx) if tx is not None and rx is not None else None, tx, rx))
        self.populate()

    def populate(self):
        rows = [a for a in self.adapters if self.all.isChecked() or a["physical"]]
        self.table.fill(rows or self.adapters)
        if not self.table.item() and (rows or self.adapters):
            best = max(
                rows or self.adapters,
                key=lambda r: (r["status"] == "Connected", (r["rx"] or 0) + (r["tx"] or 0)),
            )
            self.table.pick(lambda r: r["name"] == best["name"])

    def changed(self):
        r = self.table.item()
        if not r:
            self.current = None
            self.chart.values = deque(maxlen=180)
            self.chart.update()
            self.box.setTitle("Network Utilization")
            self.caption.clear()
            return
        self.current = r["name"]
        hist = self.history[self.current]
        peak = max([x[0] or 0 for x in hist] + [1024])
        power = 10 ** int(log10(peak))
        self.chart.limit = ceil(peak / power) * power
        self.chart.values = hist
        self.chart.phase += 1
        self.chart.update()
        self.box.setTitle(self.current + "   " + r.get("ip", ""))
        self.caption.setText(
            "Scale   "
            + size(self.chart.limit)
            + "/s       Total (green)   "
            + fmt(hist[-1][0], "rate")
            + "       Sent (red)   "
            + fmt(r["tx"], "rate")
            + "       Received (yellow)   "
            + fmt(r["rx"], "rate")
        )


class Graphics(QWidget):
    def __init__(self):
        super().__init__()
        main = layout(self, 8, 5)
        head = QHBoxLayout()
        self.combo = QComboBox()
        self.combo.setMinimumWidth(260)
        head.addWidget(self.combo)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.RichText)
        head.addWidget(self.detail, 1, Qt.AlignRight)
        main.addLayout(head)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        main.addWidget(self.error)
        self.meter = Meter()
        self.meter.setMinimumWidth(68)
        self.charts = [History() for _ in range(4)]
        self.charts[0].secondary = True
        self.charts[0].colors = [LIME, YELLOW]
        self.charts[0].setToolTip("GPU utilization in green, memory controller activity in yellow.")
        plots = QGridLayout()
        plots.setHorizontalSpacing(7)
        plots.setVerticalSpacing(3)
        plots.addWidget(framed("GPU Usage", self.meter), 0, 0, 2, 1)
        self.boxes = []
        for i, c in enumerate(self.charts):
            box = framed("", c)
            self.boxes.append(box)
            plots.addWidget(box, i // 2, 1 + i % 2)
        plots.setColumnStretch(1, 1)
        plots.setColumnStretch(2, 1)
        main.addLayout(plots, 5)
        self.summary = QLabel()
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        main.addWidget(self.summary)
        self.table = Table("GPU", G_COLUMNS, lambda r: (r["pid"], r.get("start")), "vram", True)
        main.addWidget(self.table, 6)
        buttons = QHBoxLayout()
        self.go = QPushButton("&Go To Process")
        self.kill = QPushButton("&End Process")
        self.killtree = QPushButton("End Process &Tree")
        buttons.addWidget(self.go)
        buttons.addStretch()
        buttons.addWidget(self.killtree)
        buttons.addWidget(self.kill)
        main.addLayout(buttons)
        self.data = []
        self.index = {}
        self.histories = {}
        self.selection = None
        self.combo.currentIndexChanged.connect(self.redraw)
        self.table.selectionUpdated.connect(self.buttons)
        self.buttons()

    def buttons(self):
        row = self.table.item()
        for b in (self.kill, self.killtree, self.go):
            b.setEnabled(bool(row and row.get("start") is not None))

    def sample(self, s):
        self.data = s["gpus"]
        self.index = s["index"]
        names = [f"GPU {d['index']}  –  {d['name']}" for d in self.data]
        if [self.combo.itemText(i) for i in range(self.combo.count())] != names:
            self.combo.blockSignals(True)
            self.combo.clear()
            self.combo.addItems(names)
            self.combo.blockSignals(False)
        error = s.get("gpu_error", "")
        self.error.setText(error or ("No NVIDIA GPU detected." if not self.data else ""))
        self.error.setVisible(bool(self.error.text()))
        for d in self.data:
            hist = self.histories.setdefault(
                d["uuid"] or d["index"], [deque(maxlen=180) for i in range(4)]
            )
            for i, (queue, v) in enumerate(
                zip(hist, [d["gpu"], percent(d["used"], d["total"]), d["encoder"], d["decoder"]])
            ):
                queue.append((v, d["memory"]) if i == 0 else (v,))
        self.redraw()

    def redraw(self):
        ix = self.combo.currentIndex()
        if ix < 0 or ix >= len(self.data):
            self.table.fill([])
            self.detail.clear()
            self.summary.clear()
            self.meter.set(None, "—")
            for chart, box in zip(self.charts, self.boxes):
                chart.values = deque()
                chart.update()
                box.setTitle("")
            return
        d = self.data[ix]
        if self.selection != d["uuid"]:
            self.table.clearSelection()
            self.selection = d["uuid"]
        hist = self.histories[d["uuid"] or d["index"]]
        for chart, box, queue, title in zip(
            self.charts,
            self.boxes,
            hist,
            ["GPU Usage History", "Video Memory", "Video Encode", "Video Decode"],
        ):
            chart.values = queue
            chart.phase += 1
            chart.update()
            box.setTitle(
                title
                + "   "
                + (
                    size(d["used"]) + " / " + size(d["total"])
                    if title == "Video Memory"
                    else line(queue[-1][0], "%")
                )
            )
        self.meter.set(d["gpu"], line(d["gpu"], "%"))
        self.detail.setText(
            (temperature_text(d.get("temp")) + "&nbsp; &nbsp; " if d.get("temp") is not None else "")
            + f"Fan  {line(d['fan'],'%')} &nbsp; &nbsp; Power  {line(d['watts'],' W')} / {line(d['limit'],' W')}"
        )
        self.summary.setText(
            f"Core  {line(d['core_clock'],' MHz')}      Memory  {line(d['mem_clock'],' MHz')}      Memory I/O  {line(d['memory'],'%')}      State  P{line(d['pstate'])}      Driver  {d['driver'] or '—'}"
        )
        self.combo.setToolTip(
            f"PCI bus   {d['bus']}\nPCIe Gen {d['pcie_gen']} x{d['pcie_width']}\n{d['uuid']}"
        )
        rows = []
        for pid, g in d["processes"].items():
            row = dict(self.index.get(pid, {"pid": pid, "name": g["name"]}))
            row.update(
                gpu=g["gpu"],
                vram=g["used"],
                engine=g["type"],
                memory=g["memory"],
                encoder=g["encoder"],
                decoder=g["decoder"],
            )
            rows.append(row)
        self.table.fill(rows)


class _TemperatureValue(QStyledItemDelegate):
    """Keep the value's color legible even on the selected row."""

    def paint(self, painter, option, index):
        if not option.state & QStyle.State_Selected:
            return super().paint(painter, option, index)
        painter.save()
        painter.fillRect(option.rect, QColor("#d7ebff"))
        painter.setPen(index.data(Qt.ForegroundRole))
        painter.drawText(option.rect.adjusted(3, 0, -4, 0), Qt.AlignRight | Qt.AlignVCenter, index.data())
        painter.restore()


class SensorPanel(Dialog):
    """A live sensor list with observed extrema since the dialog opened."""

    def __init__(self, parent, recent=None):
        super().__init__(parent, "Temperatures")
        self.resize(726, 495)
        self.setMinimumSize(520, 320)
        # show_panel immediately refreshes the latest sample. Seed only earlier points.
        self.history = {
            key: deque(list(points)[:-1], maxlen=180) for key, points in (recent or {}).items()
        }
        self.extrema = {}
        self.chart = History()
        self.box = framed("Temperature History", self.chart)
        self.content.addWidget(self.box, 2)
        self.table = Table(
            "Temperatures",
            [
                ("name", "Sensor", 188, ""),
                ("celsius", "Current", 83, "temperature"),
                ("low", "Minimum", 82, "temperature"),
                ("high", "Maximum", 83, "temperature"),
                ("source", "Source", 150, ""),
            ],
            lambda r: r["id"],
            "name",
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        for column in (1, 2, 3):
            self.table.setItemDelegateForColumn(column, _TemperatureValue(self.table))
        self.table.selectionUpdated.connect(self.changed)
        self.content.addWidget(self.table, 4)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.content.addWidget(self.note)
        legend = QLabel(
            'Color scale &nbsp; <b style="color:#006332">Below 60 °C</b> &nbsp; '
            '<b style="color:#864600">60–79 °C</b> &nbsp; <b style="color:#b31316">80 °C and up</b>'
        )
        legend.setToolTip(
            "Display colors only. Each device has its own thermal limits. "
            "Minimum and maximum are measured while this window is open."
        )
        self.content.addWidget(legend)
        self.buttons("Close", None)

    def refresh(self, snapshot):
        rows = snapshot.get("temperatures", [])
        if not rows:
            self.close()
            return
        prior = self.history
        self.history = {}
        display = []
        for r in rows:
            key = r["id"]
            temp = r["celsius"]
            series = prior.get(key, deque(maxlen=180))
            series.append((temp,))
            self.history[key] = series
            lo, hi = self.extrema.get(key, (temp, temp)) if key in prior else (temp, temp)
            self.extrema[key] = min(temp, lo), max(temp, hi)
            display.append(dict(r, low=self.extrema[key][0], high=self.extrema[key][1]))
        self.extrema = {r["id"]: self.extrema[r["id"]] for r in rows}
        self.chart.phase += 1
        self.table.fill(display)
        if not self.table.item():
            self.table.pick(lambda r: r["id"] == rows[0]["id"])

    def changed(self):
        r = self.table.item()
        if not r:
            return
        self.chart.values = self.history[r["id"]]
        peak = max(r["high"], max(t for t, in self.chart.values))
        self.chart.limit = max(100, 10 * ceil(peak / 10))
        self.chart.update()
        self.box.setTitle(f'{r["name"]}   0–{self.chart.limit} °C')
        age = f'   •   SMART sample {int(r["age"])} s old' if "age" in r else ""
        self.note.setText("Minimum and maximum since opening this window." + age)
