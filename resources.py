"""Modeless disk and network detail views for the classic Task Manager."""

import queue
import re
import socket
import threading
import time

import psutil
from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QShortcut,
    QSplitter,
    QTableView,
    QTabWidget,
    QVBoxLayout,
)

from classic import Dialog


def _size(n):
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1024 or unit == "PB":
            return f"{n:,.0f} B" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


def _pct(n):
    return f"{n:.1f}%"


def _rate(n):
    return f"{n:,.0f}"


def _pid(n):
    return str(n)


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
            if any(re.fullmatch(re.escape(d) + r"(?:p?\d+)?", name) for d in active):
                try:
                    total, _, available, percent = psutil.disk_usage(point)
                except (OSError, psutil.Error):
                    pass
            rows.append((point, point, name, fs, total, available, percent))
    return rows


class _Rows(QAbstractTableModel):
    """Each row starts with a stable, non-display key for selection tracking."""

    def __init__(self, columns, view):
        super().__init__(view)
        self.columns = columns
        self.rows = []
        self.source = []
        self.query = ""
        self.sort_key = 0
        self.desc = False

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section][0]

    def data(self, index, role=Qt.DisplayRole):
        col = index.column()
        if not index.isValid() or index.row() >= len(self.rows):
            return
        value = self.rows[index.row()][col + 1]
        fmt = self.columns[col][2]
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignVCenter | (Qt.AlignLeft if fmt is str else Qt.AlignRight))
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return fmt(value) if value is not None else "—"

    def sort(self, column, order):
        self.sort_key = column + 1
        self.desc = order == Qt.DescendingOrder
        self.update_rows(self.source, self.query)

    def update_rows(self, rows, query=""):
        self.source, self.query = rows, query.casefold()
        key = self.sort_key
        if self.query:
            rows = [
                r for r in rows if any(self.query in str(v).casefold() for v in r[1:] if v is not None)
            ]

        def order(row):
            value = row[key]
            return (
                (value is not None) == self.desc,
                value.casefold() if isinstance(value, str) else value,
            )

        self.parent().replace(sorted(rows, key=order, reverse=self.desc))


class _Table(QTableView):
    def __init__(self, columns, sort=0, descending=False):
        super().__init__()
        self.setModel(_Rows(columns, self))
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(16)
        self.verticalHeader().setDefaultSectionSize(19)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.horizontalHeader().setSectionsMovable(True)
        self.horizontalHeader().setSortIndicator(
            sort, Qt.DescendingOrder if descending else Qt.AscendingOrder
        )
        self.setSortingEnabled(True)
        self.setMinimumHeight(50)
        for i, (_, width, _) in enumerate(columns):
            self.setColumnWidth(i, width)
        QShortcut(QKeySequence.Copy, self, self.copy, context=Qt.WidgetShortcut)

    def identity(self):
        selected = self.selectionModel().selectedRows()
        if selected:
            return self.model().rows[selected[0].row()][0]

    def replace(self, rows):
        model = self.model()
        if rows == model.rows:
            return
        selected = self.identity()
        position = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
        model.beginResetModel()
        model.rows = rows
        model.endResetModel()
        if selected is not None:
            for i, row in enumerate(rows):
                if row[0] == selected:
                    self.selectRow(i)
                    break
        self.verticalScrollBar().setValue(position[0])
        self.horizontalScrollBar().setValue(position[1])

    def copy(self):
        selected = self.selectionModel().selectedRows()
        if selected:
            model = self.model()
            QApplication.clipboard().setText(
                "\t".join(model.index(selected[0].row(), i).data() for i in range(model.columnCount()))
            )


class ResourceMonitor(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Resource Monitor")
        self.setMinimumSize(600, 420)
        self.resize(810, 560)
        self._processes = {}
        self._active = set()
        self._last = {}
        self._running = set()
        self._results = queue.SimpleQueue()
        self._poll_results = QTimer(self)
        self._poll_results.timeout.connect(self._received)
        self._errors = {}
        self.tabs = QTabWidget()
        self.content.addWidget(self.tabs, 1)
        self.io = _Table(
            [
                ("Image", 145, str),
                ("PID", 69, _pid),
                ("Read (B/sec)", 105, _rate),
                ("Write (B/sec)", 103, _rate),
                ("Total (B/sec)", 112, _rate),
                ("Read", 92, _size),
                ("Written", 90, _size),
            ],
            4,
            True,
        )
        self.devices = _Table(
            [
                ("Disk", 80, str),
                ("Read (B/sec)", 110, _rate),
                ("Write (B/sec)", 104, _rate),
                ("Reads/sec", 86, _rate),
                ("Writes/sec", 86, _rate),
                ("Active", 74, _pct),
                ("Read", 90, _size),
                ("Written", 86, _size),
            ]
        )
        self.volumes = _Table(
            [
                ("Mount Point", 235, str),
                ("Device", 115, str),
                ("File System", 92, str),
                ("Capacity", 100, _size),
                ("Available", 100, _size),
                ("Used", 70, _pct),
            ]
        )
        self.adapters = _Table(
            [
                ("Adapter", 125, str),
                ("IPv4 Address", 147, str),
                ("Receive (B/sec)", 120, _rate),
                ("Send (B/sec)", 110, _rate),
                ("Errors", 60, _rate),
                ("Dropped", 70, _rate),
                ("Status", 86, str),
            ],
            2,
            True,
        )
        self.sockets = _Table(
            [
                ("Image", 122, str),
                ("PID", 66, _pid),
                ("Protocol", 69, str),
                ("Local Address", 174, str),
                ("Remote Address", 178, str),
                ("State", 103, str),
            ]
        )
        self._page(
            "&Disk",
            [
                ("Processes with Disk I/O", self.io),
                ("Physical Disks", self.devices),
                ("Local Volumes", self.volumes),
            ],
            [147, 126, 147],
        )
        self._page(
            "&Network",
            [("TCP and UDP Endpoints", self.sockets), ("Network Adapters", self.adapters)],
            [266, 164],
        )
        self.tabs.currentChanged.connect(self._tab_changed)
        line = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setClearButtonEnabled(True)
        self.filter.setMaximumWidth(230)
        label = QLabel("&Find")
        label.setBuddy(self.filter)
        self.note = QLabel()
        line.addWidget(label)
        line.addWidget(self.filter, 1)
        line.addWidget(self.note)
        line.addStretch()
        self.content.addLayout(line)
        self.filter.textChanged.connect(self._filter)
        QShortcut(QKeySequence.Find, self, self.filter.setFocus)
        self.buttons("Close", None)
        buttons = self.content.itemAt(self.content.count() - 1).layout()
        self.summary = QLabel()
        buttons.insertWidget(0, self.summary)
        self.go = QPushButton("&Go To Process")
        self.go.setAutoDefault(False)
        self.go.clicked.connect(self._go)
        buttons.insertWidget(2, self.go)
        for table in (self.io, self.sockets):
            table.selectionModel().selectionChanged.connect(self._selection)
            table.doubleClicked.connect(self._go)
            table.setContextMenuPolicy(Qt.CustomContextMenu)
            table.customContextMenuRequested.connect(self._menu)
        self._tab_changed()

    def _page(self, title, groups, heights):
        splitter = QSplitter(Qt.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(4)
        for name, table in groups:
            group = QGroupBox(name)
            layout = QVBoxLayout(group)
            layout.setContentsMargins(5, 5, 5, 4)
            layout.addWidget(table)
            splitter.addWidget(group)
        splitter.setSizes(heights)
        self.tabs.addTab(splitter, title)

    def _table(self):
        return self.io if self.tabs.currentIndex() == 0 else self.sockets

    def _target(self):
        identity = self._table().identity()
        if identity and identity[0] and identity[1] is not None:
            proc = self._processes.get(identity[0])
            if proc and proc["start"] == identity[1]:
                return identity[0]

    def _selection(self):
        self.go.setEnabled(self._target() is not None)

    def _go(self):
        pid = self._target()
        if pid is not None:
            self.parent().go_process(pid)
            self.close()

    def _menu(self, pos):
        table = self._table()
        index = table.indexAt(pos)
        if index.isValid():
            table.selectRow(index.row())
            menu = QMenu(self)
            menu.addAction("Go To Process", self._go).setEnabled(self.go.isEnabled())
            menu.addAction("Copy\tCtrl+C", table.copy)
            menu.exec_(table.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def _tab_changed(self):
        if self._table() is self.io:
            self.filter.setPlaceholderText("Image name or PID")
        else:
            self.filter.setPlaceholderText("Image, PID, address or port")
        self._update_note()
        self._filter()
        self._selection()
        self._poll()

    def _filter(self):
        model = self._table().model()
        model.update_rows(model.source, self.filter.text().strip())
        self._selection()

    def _update_note(self):
        disk = self._table() is self.io
        error = self._errors.get("disks" if disk else "net", "")
        if error:
            text = "Volume scan failed." if disk else "Socket scan failed."
        else:
            text = (
                "Space is queried only on active local disks."
                if disk
                else "Linux may hide socket owners from other users."
            )
        self.note.setText(text)
        self.note.setToolTip(error)

    def _poll(self):
        disk = self._table() is self.io
        name = "disks" if disk else "net"
        if not self._processes or name in self._running:
            return
        now = time.monotonic()
        if now - self._last.get(name, -100) < (8 if disk and self._active else 2):
            return
        self._running.add(name)
        self._last[name] = now
        query, args = (_mounts, self._active) if disk else (_connections, self._processes)
        results = self._results

        def run():
            try:
                result, error = query(args), ""
            except Exception as exc:
                result, error = [], str(exc)
            # Only interact with the queue. The user may have closed and
            # destroyed this window while the kernel was enumerating sockets.
            results.put((name, result, error))

        threading.Thread(target=run, daemon=True, name="resource-" + name).start()
        self._poll_results.start(50)

    def _received(self):
        try:
            name, rows, error = self._results.get_nowait()
        except queue.Empty:
            return
        self._running.discard(name)
        if not self._running:
            self._poll_results.stop()
        table = self.volumes if name == "disks" else self.sockets
        table.model().update_rows(rows, self.filter.text().strip() if table is self.sockets else "")
        self._errors[name] = error
        self._update_note()
        self._selection()

    def refresh(self, snapshot):
        self._processes = {p["pid"]: p for p in snapshot["processes"]}
        disks = snapshot["disks"]
        self._active = {d["name"] for d in disks if d["reads"] or d["writes"]}
        rows = []
        for p in self._processes.values():
            if p["read"] is None and p["write"] is None:
                continue
            r, w = p["read_rate"], p["write_rate"]
            total = r + w if r is not None and w is not None else None
            rows.append(((p["pid"], p["start"]), p["name"], p["pid"], r, w, total, p["read"], p["write"]))
        self.io.model().update_rows(rows, self.filter.text().strip())
        self.devices.model().update_rows(
            [
                (
                    d["name"],
                    d["name"],
                    d["read_rate"],
                    d["write_rate"],
                    d["reads"],
                    d["writes"],
                    d["busy"],
                    d["read"],
                    d["write"],
                )
                for d in disks
            ]
        )
        self.adapters.model().update_rows(
            [
                (n["name"], n["name"], n["ip"], n["rx"], n["tx"], n["errors"], n["drops"], n["status"])
                for n in snapshot["net"]
            ]
        )
        cpu = snapshot["cpu"][0][0]
        mem = snapshot["mem"]
        cpu_text = _pct(cpu) if cpu is not None else "—"
        self.summary.setText(
            f"CPU Usage: {cpu_text}     Physical Memory: "
            f"{_size(mem['InUse'])} / {_size(mem['MemTotal'])}"
        )
        self._selection()
        self._poll()
