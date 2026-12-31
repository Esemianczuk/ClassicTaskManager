"""Small built-in list views with stable process identities and numeric sorting."""

from datetime import datetime
from PyQt5.QtCore import Qt, QAbstractTableModel, QModelIndex, QItemSelectionModel, pyqtSignal, QSize
from PyQt5.QtGui import QPixmap, QIcon, QColor
from PyQt5.QtWidgets import (
    QTableView,
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QApplication,
    QListWidget,
    QListWidgetItem,
    QLabel,
)
from classic import Dialog


def size(n):
    if n is None:
        return "—"
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"]:
        if abs(n) < 1024 or unit == "PB":
            return (f"{n:.0f}" if unit == "B" or n >= 100 else f"{n:.1f}") + " " + unit
        n /= 1024


def duration(seconds):
    total = int(seconds)
    h, rest = divmod(total, 3600)
    return f"{h}:{rest//60:02}:{rest%60:02}"


def fmt(v, kind):
    if v is None:
        return "—" if kind in ("pct", "rate", "kb", "size", "number", "speed") else ""
    if kind == "command":
        from properties import _safe_command

        return _safe_command(v)
    if kind == "pct":
        return f"{v:.1f}%" if v >= 0.1 or v == 0 else "<0.1%"
    if kind == "kb":
        return f"{v//1024:,} K"
    if kind == "size":
        return size(v)
    if kind == "rate":
        return size(v) + "/s"
    if kind == "cpu_time":
        return duration(v)
    if kind == "stamp":
        return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    if kind == "speed":
        return f"{v/1000:g} Gbps" if v >= 1000 else f"{v:g} Mbps"
    if kind == "number":
        return f"{v:,}"
    if kind == "desktop":
        return "All" if v == -1 else str(v + 1)
    return str(v)


# key, caption, width, format. Negative widths denote initially hidden columns.
P_COLUMNS = [
    ("name", "Image Name", 148, ""),
    ("pid", "PID", 73, "id"),
    ("user", "User Name", 93, ""),
    ("cpu", "CPU", 63, "pct"),
    ("rss", "Mem Usage", 102, "kb"),
    ("gpu", "GPU", 63, "pct"),
    ("vram", "GPU Memory", 104, "size"),
    ("status", "Status", 90, ""),
    ("engine", "GPU Engine", -110, ""),
    ("ppid", "Parent PID", -88, "id"),
    ("time", "CPU Time", -96, "cpu_time"),
    ("command", "Command Line", -520, "command"),
    ("exe", "Image Path Name", -350, ""),
    ("threads", "Threads", -78, "number"),
    ("nice", "Nice", -55, "id"),
    ("priority", "Priority", -70, "id"),
    ("read_rate", "I/O Read/s", -100, "rate"),
    ("write_rate", "I/O Write/s", -100, "rate"),
    ("read", "I/O Read Bytes", -118, "size"),
    ("write", "I/O Write Bytes", -118, "size"),
    ("started", "Start Time", -156, "stamp"),
    ("vms", "Virtual Memory", -125, "kb"),
    ("peak", "Peak Mem Usage", -132, "kb"),
    ("shared", "Shared Memory", -126, "kb"),
    ("faults", "Page Faults", -96, "number"),
    ("fds", "Open FDs", -85, "number"),
    ("session", "Session ID", -91, "id"),
    ("uid", "User ID", -78, "id"),
]
G_COLUMNS = [
    ("name", "Image Name", 137, ""),
    ("pid", "PID", 74, "id"),
    ("engine", "Type", 54, ""),
    ("gpu", "GPU", 63, "pct"),
    ("vram", "GPU Memory", 106, "size"),
    ("memory", "Mem I/O", 73, "pct"),
    ("encoder", "Encode", 72, "pct"),
    ("decoder", "Decode", 72, "pct"),
    ("user", "User Name", 82, ""),
    ("cpu", "CPU", -63, "pct"),
    ("rss", "Mem Usage", -102, "kb"),
    ("command", "Command Line", -540, "command"),
    ("status", "Status", -94, ""),
    ("ppid", "Parent PID", -82, "id"),
]
W_COLUMNS = [
    ("title", "Task", 292, ""),
    ("status", "Status", 111, ""),
    ("cpu", "CPU", 68, "pct"),
    ("rss", "Memory", 99, "size"),
    ("gpu", "GPU", 68, "pct"),
    ("vram", "GPU Memory", 113, "size"),
    ("members", "Processes", -93, "number"),
    ("root_pid", "Group PID", -92, "id"),
    ("pid", "PID", -75, "id"),
    ("app", "Application", -130, ""),
    ("desktop", "Desktop", -90, "desktop"),
]
S_COLUMNS = [
    ("name", "Name", 212, ""),
    ("pid", "PID", 76, "id"),
    ("description", "Description", 288, ""),
    ("status", "Status", 100, ""),
    ("scope", "Group", 80, ""),
]
U_COLUMNS = [
    ("name", "User", 146, ""),
    ("sid", "ID", 55, ""),
    ("status", "Status", 82, ""),
    ("client", "Client Name", 117, ""),
    ("kind", "Session", 86, ""),
    ("seat", "Seat", 80, ""),
    ("started", "Logon Time", 155, "stamp"),
    ("leader", "Leader PID", -82, "id"),
]
N_COLUMNS = [
    ("name", "Adapter Name", 178, ""),
    ("usage", "Network Utilization", 133, "pct"),
    ("speed", "Link Speed", 100, "speed"),
    ("status", "State", 104, ""),
    ("tx", "Sent", 100, "rate"),
    ("rx", "Received", 100, "rate"),
    ("ip", "IP Address", -150, ""),
    ("received", "Bytes Received", -110, "size"),
    ("sent", "Bytes Sent", -112, "size"),
    ("errors", "Errors", -70, "number"),
    ("drops", "Dropped", -78, "number"),
]


class Model(QAbstractTableModel):
    def __init__(self, view, columns):
        super().__init__(view)
        self.columns = columns
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def headerData(self, section, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.columns[section][1]

    def data(self, index, role):
        if not index.isValid() or index.row() >= len(self.rows):
            return
        row = self.rows[index.row()]
        key, _, _, kind = self.columns[index.column()]
        if role == Qt.DisplayRole:
            return fmt(row.get(key), kind)
        if role == Qt.TextAlignmentRole:
            return int(
                Qt.AlignVCenter
                | (Qt.AlignRight if kind and kind not in ("stamp", "command") else Qt.AlignLeft)
            )
        if role == Qt.DecorationRole and index.column() == 0 and row.get("icon") is not None:
            return QIcon(QPixmap.fromImage(row["icon"]))
        if role == Qt.ForegroundRole and row.get("status") in ("Not Responding", "Failed"):
            return QColor("#a00000")
        if role == Qt.ToolTipRole:
            if key in ("cpu", "rss", "gpu", "vram", "members", "root_pid") and row.get("usage_tip"):
                return row["usage_tip"]
            if key == "name" and row.get("exe"):
                from html import escape

                return "<qt>" + escape(row["exe"][:1800]) + "</qt>"
            if key == "engine":
                return "G = Graphics, C = Compute. A process using both is counted once."
            if key in ("gpu", "encoder", "decoder", "memory") and row.get(key) is None:
                return "No utilization sample from the driver for this process."
            from html import escape

            return "<qt>" + escape(fmt(row.get(key), kind)) + "</qt>"


class Table(QTableView):
    selectionUpdated = pyqtSignal()

    def __init__(self, name, columns, identity, sort_key, desc=False, multi=False):
        super().__init__()
        self.name = name
        # The original two-column Applications header cannot be restored as six columns.
        self.settings_name = name + ("-v2" if name == "Applications" else "")
        self.key = identity
        self.data_model = Model(self, columns)
        self.setModel(self.data_model)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(
            QAbstractItemView.ExtendedSelection if multi else QAbstractItemView.SingleSelection
        )
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(16)
        self.verticalHeader().setDefaultSectionSize(20 if multi else 18)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.setIconSize(QSize(16, 16))
        h = self.horizontalHeader()
        h.setSectionsMovable(True)
        h.setHighlightSections(False)
        h.setMinimumSectionSize(36)
        h.setFixedHeight(22)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.setSortIndicatorShown(True)
        h.setSectionsClickable(True)
        h.setContextMenuPolicy(Qt.CustomContextMenu)
        h.customContextMenuRequested.connect(self.headers)
        for i, (k, title, w, kind) in enumerate(columns):
            self.setColumnWidth(i, abs(w))
            self.setColumnHidden(i, w < 0)
            if k == sort_key:
                h.setSortIndicator(i, Qt.DescendingOrder if desc else Qt.AscendingOrder)
        h.sortIndicatorChanged.connect(self.resort)
        self.selectionModel().selectionChanged.connect(self.changed)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setAccessibleName(name)
        self.updating = False
        self.setMinimumSize(140, 72)

    def changed(self):
        if not self.updating:
            self.selectionUpdated.emit()

    def minimumSizeHint(self):
        return QSize(140, 80)

    def selected(self):
        rows = self.data_model.rows
        return [rows[i.row()] for i in self.selectionModel().selectedRows() if i.row() < len(rows)]

    def item(self):
        return next(iter(self.selected()), None)

    def pick(self, condition):
        self.clearSelection()
        for i, row in enumerate(self.data_model.rows):
            if condition(row):
                self.selectRow(i)
                self.scrollTo(self.data_model.index(i, 0), QAbstractItemView.EnsureVisible)
                return True
        return False

    def resort(self):
        self.fill(self.data_model.rows)

    def fill(self, source):
        m = self.data_model
        h = self.horizontalHeader()
        col = h.sortIndicatorSection()
        key = m.columns[max(col, 0)][0]
        reverse = h.sortIndicatorOrder() == Qt.DescendingOrder

        def order(r):
            val = r.get(key)
            return (
                val is not None if reverse else val is None,
                val.casefold() if isinstance(val, str) else val,
            )

        rows = sorted(source, key=order, reverse=reverse)
        selected = {self.key(r) for r in self.selected()}
        old_pos = self.currentIndex().row()
        current = self.key(m.rows[old_pos]) if 0 <= old_pos < len(m.rows) else None
        v, hpos = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
        self.updating = True
        if len(rows) == len(m.rows) and all(self.key(a) == self.key(b) for a, b in zip(rows, m.rows)):
            m.rows = rows
            self.viewport().update()
        else:
            m.beginResetModel()
            m.rows = rows
            m.endResetModel()
            sm = self.selectionModel()
            if selected:
                for i, row in enumerate(rows):
                    if self.key(row) in selected:
                        index = m.index(i, 0)
                        sm.select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
                        if self.key(row) == current:
                            sm.setCurrentIndex(index, QItemSelectionModel.NoUpdate)
            self.verticalScrollBar().setValue(v)
            self.horizontalScrollBar().setValue(hpos)
        self.updating = False
        self.selectionUpdated.emit()

    def headers(self, pos):
        menu = QMenu(self)
        menu.addAction("Select &Columns...", self.columns)
        menu.addAction(
            "&Size Column to Fit",
            lambda: self.resizeColumnToContents(self.horizontalHeader().logicalIndexAt(pos)),
        )
        menu.addSeparator()
        for i, (_, title, *_) in enumerate(self.data_model.columns):
            act = menu.addAction(title)
            act.setCheckable(True)
            act.setChecked(not self.isColumnHidden(i))
            act.setEnabled(i > 0)
            act.triggered.connect(lambda on, n=i: self.setColumnHidden(n, not on))
        menu.exec_(self.horizontalHeader().mapToGlobal(pos))
        menu.deleteLater()

    def columns(self):
        dialog = Dialog(self.window(), "Select Columns")
        dialog.content.addWidget(QLabel("Select the columns to show on the " + self.name + " tab."))
        choices = QListWidget()
        for i, (_, title, *_) in enumerate(self.data_model.columns):
            item = QListWidgetItem(title)
            item.setCheckState(Qt.Unchecked if self.isColumnHidden(i) else Qt.Checked)
            if i == 0:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            choices.addItem(item)
        dialog.content.addWidget(choices)
        dialog.buttons()
        dialog.resize(360, min(545, 150 + len(self.data_model.columns) * 21))
        if dialog.exec_():
            for i in range(choices.count()):
                self.setColumnHidden(i, choices.item(i).checkState() != Qt.Checked)
        dialog.deleteLater()

    def copy(self):
        h = self.horizontalHeader()
        ids = [h.logicalIndex(i) for i in range(h.count()) if not self.isColumnHidden(h.logicalIndex(i))]
        cols = [self.data_model.columns[i] for i in ids]
        text = ["\t".join(c[1] for c in cols)]
        for row in self.selected():
            text.append("\t".join(fmt(row.get(k), kind) for k, _, _, kind in cols))
        QApplication.clipboard().setText("\n".join(text))
