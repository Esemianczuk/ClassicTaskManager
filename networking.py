"""Classic Networking subtabs. Socket and adapter counters stay independent."""

from collections import deque
from math import ceil, log10

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QWidget,
)

from charts import History, LIME, RED, YELLOW, Network as AdapterNetwork, layout
from columns import A_NET_COLUMNS, fmt
from tables import Table


def _sum(rows, field):
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values) if values else None


def _point(row):
    return row["total"], row["tx"], row["rx"]


class Applications(QWidget):
    def __init__(self):
        super().__init__()
        self.history = {}
        self.rows = {}
        self.phase = 0
        main = layout(self, 7, 5)
        self.box = QGroupBox("TCP Activity")
        graph = layout(self.box, 0, 4)
        graph.setContentsMargins(8, 5, 8, 6)
        self.chart = History()
        self.chart.secondary = True
        self.chart.colors = [LIME, RED, YELLOW]
        self.chart.setToolTip(
            "Live TCP data rates. Green is total traffic, red is sent and yellow is received. "
            "A new socket needs two readings. UDP reports socket counts only."
        )
        graph.addWidget(self.chart, 1)
        self.caption = QLabel()
        self.caption.setMinimumWidth(0)
        self.caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        graph.addWidget(self.caption)
        main.addWidget(self.box, 4)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Application, user or PID")
        self.search.setMaximumWidth(280)
        label = QLabel("&Find")
        label.setBuddy(self.search)
        filters.addWidget(label)
        filters.addWidget(self.search, 1)
        self.local = QCheckBox("Include &local traffic")
        self.local.setChecked(True)
        self.local.setToolTip("Include connections within this machine, including loopback.")
        filters.addWidget(self.local)
        filters.addStretch()
        self.reset = QPushButton("All Applications")
        filters.addWidget(self.reset)
        main.addLayout(filters)
        self.table = Table("Network Applications", A_NET_COLUMNS, lambda r: r["id"], "total", True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setToolTip(
            "TCP counts connected data sockets. Listening counts TCP listeners. UDP counts sockets. "
            "Process counts include socket owners only. Byte totals cover currently open TCP sockets."
        )
        main.addWidget(self.table, 6)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.go = QPushButton("&Go To Process")
        self.connections = QPushButton("&Connections...")
        bottom = QHBoxLayout()
        bottom.addWidget(self.note, 1)
        bottom.addWidget(self.go)
        bottom.addWidget(self.connections)
        main.addLayout(bottom)
        self.local.toggled.connect(self.populate)
        self.search.textChanged.connect(self.populate)
        self.search.returnPressed.connect(self.first)
        self.table.selectionUpdated.connect(self.changed)
        self.reset.clicked.connect(self.clear)
        self.warning = ""
        self.populate()

    def first(self):
        if self.table.data_model.rows:
            self.table.selectRow(0)
            self.table.setFocus()

    def clear(self):
        self.search.clear()
        self.table.clearSelection()

    def sample(self, s):
        self.phase += 1
        self.warning = s.get("net_warning", "")
        prior, self.history = self.history, {}
        for local, key in [(True, "net_apps"), (False, "net_external")]:
            rows = s.get(key, [])
            self.rows[local] = rows
            # Keep separate histories so a scope change doesn't mix the two series.
            for row in rows:
                identity = local, row["id"]
                history = self.history[identity] = prior.get(identity, deque(maxlen=180))
                history.append(_point(row))
            identity = local, None
            history = self.history[identity] = prior.get(identity, deque(maxlen=180))
            history.append(tuple(_sum(rows, k) for k in ("total", "tx", "rx")))
        self.populate()

    def populate(self):
        rows = self.rows.get(self.local.isChecked(), [])
        query = self.search.text().casefold().strip()
        if query:
            rows = [
                r
                for r in rows
                if any(query in str(r.get(k) or "").casefold() for k in ("name", "pid", "user"))
            ]
        self.table.fill(rows)

    def changed(self):
        row = self.table.item()
        self.go.setEnabled(bool(row and row.get("start") is not None))
        self.reset.setEnabled(bool(row or self.search.text()))
        identity = self.local.isChecked(), row["id"] if row else None
        hist = self.history.get(identity, ())
        peak = max([v[0] or 0 for v in hist] + [1024])
        power = 10 ** int(log10(peak))
        self.chart.limit = ceil(peak / power) * power
        self.chart.values = hist
        self.chart.phase = self.phase
        self.chart.update()
        label = row["name"] if row else "All Applications"
        self.box.setTitle("TCP Activity   " + label[:48].replace("&", "&&"))
        total, tx, rx = hist[-1] if hist else (None, None, None)
        self.caption.setText(
            "     ".join(
                name + "  " + fmt(rate, "rate")
                for name, rate in (
                    ("Scale", self.chart.limit),
                    ("Total (green)", total),
                    ("Sent (red)", tx),
                    ("Received (yellow)", rx),
                )
            )
        )
        note = self.warning or "TCP rates   •   UDP socket counts"
        self.note.setText(
            self.note.fontMetrics().elidedText(note, Qt.ElideRight, max(200, self.width() - 265))
        )
        self.note.setToolTip(note + "\nTraffic with no single verified owner is listed as Unattributed.")


class Networking(QWidget):
    def __init__(self):
        super().__init__()
        main = layout(self, 5, 0)
        self.tabs = QTabWidget()
        main.addWidget(self.tabs)
        self.apps = Applications()
        self.adapters = AdapterNetwork()
        self.tabs.addTab(self.apps, "Applications")
        self.tabs.addTab(self.adapters, "Adapters")

    @property
    def table(self):
        return self.tabs.currentWidget().table

    def sample(self, s):
        self.apps.sample(s)
        self.adapters.sample(s)
