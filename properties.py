"""Modeless, read-only process inspector. Only the selected tab reads procfs."""

import os
import re
import shlex
import time

from PyQt5.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QRunnable,
    QThreadPool,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QShortcut,
    QSizePolicy,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import processes
from classic import Dialog

_MISSING = "—"
_SENSITIVE = re.compile(
    r"pass(word|wd|phrase)?$|token|secret|credential|authoriz|auth$|api.?key|"
    r"private.?key|access.?key|cookie|bearer|session.?id|client.?key",
    re.I,
)
_SCRIPTS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "node", "perl", "ruby"}
_STDIN = ("Standard input", "Standard output", "Standard error")


def _safe_command(command):
    """Mask common secret arguments and embedded scripts. Never read environ."""
    if not command:
        return _MISSING
    try:
        args = shlex.split(command)
    except ValueError:
        return _MISSING
    result = []
    hide = False
    for arg in args:
        if hide:
            result.append("[hidden]")
            hide = False
            continue
        name, sep, _ = arg.partition("=")
        if (
            (name in ("-e", "--eval", "--command") or re.fullmatch(r"-[a-zA-Z]*c", name))
            and result
            and (
                os.path.basename(result[-1]) in _SCRIPTS
                or os.path.basename(args[0]) in _SCRIPTS
                or os.path.basename(args[0]).startswith("python")
            )
        ):
            result.append(name)
            result.append("[script hidden]")
            break
        if (name.startswith("-") or sep) and _SENSITIVE.search(name):
            result.append(name + ("=[hidden]" if sep else ""))
            hide = not sep
        elif _SENSITIVE.search(arg) and (":" in arg or " " in arg):
            result.append("[hidden]")
        elif "://" in arg and ("@" in arg or "?" in arg):
            result.append("[URL hidden]")
        elif re.search(r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|eyJ)[A-Za-z0-9._-]{12,}", arg):
            result.append("[hidden]")
        else:
            result.append(arg)
    return shlex.join(result)


def _size(value):
    if value is None:
        return _MISSING
    return f"{value / 1024:,.0f} K"


def _clock(seconds):
    if seconds is None:
        return _MISSING
    minutes, sec = divmod(int(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{sec:02d}"


def _percent(value):
    return _MISSING if value is None else f"{value:.1f}%"


def _link(path):
    return os.readlink(path).encode(errors="replace").decode().translate(processes._CLEAN)


def _details(path, tab, command):
    if tab == 0:
        try:
            cwd = _link(path + "/cwd")
        except OSError:
            cwd = _MISSING
        return cwd, _safe_command(command)
    if tab == 1:
        memory = {}
        with open(path + "/smaps_rollup", "rb") as source:
            next(source, None)
            for line in source:
                key, _, value = line.partition(b":")
                if value.strip().endswith(b"kB"):
                    memory[key.decode()] = int(value.split()[0]) * 1024
        memory["private"] = memory.get("Private_Clean", 0) + memory.get("Private_Dirty", 0)
        memory["shared"] = memory.get("Shared_Clean", 0) + memory.get("Shared_Dirty", 0)
        with open(path + "/status", "rb") as source:
            for line in source:
                key, _, value = line.partition(b":")
                if key.startswith(b"Vm") and value.strip().endswith(b"kB"):
                    memory[key.decode()] = int(value.split()[0]) * 1024
        return memory
    rows = []
    if tab == 2:
        for tid in os.listdir(path + "/task"):
            try:
                name, fields = processes._stat(path + "/task/" + tid)
            except (FileNotFoundError, ProcessLookupError):
                continue
            state = fields[0].decode()
            duration = (int(fields[11]) + int(fields[12])) / processes._HZ
            rows.append(
                (
                    int(tid),
                    name,
                    processes._STATES.get(state, state),
                    duration,
                    int(fields[16]),
                    int(fields[36]),
                )
            )
    if tab == 3:
        for fd in os.listdir(path + "/fd"):
            try:
                target = _link(path + "/fd/" + fd)
            except (FileNotFoundError, ProcessLookupError):
                continue
            n = int(fd)
            if n < 3:
                kind = _STDIN[n]
            else:
                kind = next(
                    (
                        label
                        for prefix, label in (
                            ("socket:", "Socket"),
                            ("pipe:", "Pipe"),
                            ("anon_inode:", "Kernel object"),
                            ("/dev/", "Device"),
                            ("/memfd:", "Memory file"),
                        )
                        if target.startswith(prefix)
                    ),
                    "Path",
                )
            rows.append((n, kind, target))
    return rows


class _Results(QObject):
    ready = pyqtSignal(int, object, str)


class _Read(QRunnable):
    def __init__(self, key, tab, command):
        super().__init__()
        self.key, self.tab, self.command = key, tab, command
        self.results = _Results()

    def run(self):
        data, message = None, ""
        try:
            processes._check(*self.key)
            try:
                data = _details(f"/proc/{self.key[0]}", self.tab, self.command)
            except PermissionError:
                message = "Access denied. Linux restricts this information for the selected process."
            except (OSError, ValueError, IndexError):
                message = "Details are unavailable for this process."
            processes._check(*self.key)
        except (FileNotFoundError, ProcessLookupError):
            data, message = None, "exited"
        except OSError:
            data, message = None, "Process details are unavailable."
        self.results.ready.emit(self.tab, data, message)


class _List(QAbstractTableModel):
    """Keep numeric sorts numeric and preserve the selected ID during updates."""

    def __init__(self, table, headers):
        super().__init__(table)
        self.table, self.headers = table, headers
        self.rows, self.all_rows = [], []
        self.column, self.descending, self.query = 0, False, ""
        table.setModel(self)
        table.sortByColumn(0, Qt.AscendingOrder)
        table.setSortingEnabled(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(19)
        table.verticalHeader().setMinimumSectionSize(16)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        shortcut = QShortcut(QKeySequence.Copy, table)
        shortcut.setContext(Qt.WidgetShortcut)
        shortcut.activated.connect(self.copy)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[section]

    def data(self, index, role):
        if not index.isValid():
            return None
        value = self.rows[index.row()][index.column()]
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return _clock(value) if isinstance(value, float) else str(value)
        if role == Qt.TextAlignmentRole and not isinstance(value, str):
            return Qt.AlignRight | Qt.AlignVCenter

    def copy(self):
        lines = [
            "\t".join(
                self.data(self.index(index.row(), col), Qt.DisplayRole)
                for col in range(len(self.headers))
            )
            for index in self.table.selectionModel().selectedRows()
        ]
        if lines:
            QApplication.clipboard().setText("\n".join(lines))

    def search(self, text):
        self.query = text.strip().casefold()
        self.update_rows(self.all_rows)

    def sort(self, column, order):
        if column >= 0:
            self.column, self.descending = column, order == Qt.DescendingOrder
            self.update_rows(self.all_rows)

    def update_rows(self, rows):
        self.all_rows = rows
        shown = (
            rows
            if not self.query
            else [row for row in rows if any(self.query in str(cell).casefold() for cell in row)]
        )
        result = sorted(shown, key=lambda row: row[self.column], reverse=self.descending)
        if self.rows == result:
            return
        selection = self.table.selectionModel()
        selected = {self.rows[index.row()][0] for index in selection.selectedRows()}
        scroll = self.table.verticalScrollBar()
        offset = scroll.value()
        self.beginResetModel()
        self.rows = result
        self.endResetModel()
        if selected:
            for i, row in enumerate(self.rows):
                if row[0] in selected:
                    selection.select(self.index(i, 0), selection.Select | selection.Rows)
        scroll.setValue(offset)


class Properties(Dialog):
    """Call show() once and refresh(snapshot) for each subsequent system sample."""

    def __init__(self, parent, row):
        super().__init__(parent, f"{row['name']} Properties")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.key = row["pid"], row["start"]
        self.row, self.busy, self.exited = row, False, False
        self.labels, self.lists, self.messages = {}, {}, {}
        self.notice = QLabel("This process has exited. The last sample is shown.")
        self.notice.hide()
        self.content.addWidget(self.notice)
        self.tabs = QTabWidget()
        self.content.addWidget(self.tabs, 1)
        general = self._page("&General")
        image = QGroupBox("Image")
        general.addWidget(image)
        grid = QGridLayout(image)
        grid.setContentsMargins(10, 16, 10, 10)
        self.exe, self.cwd = QLineEdit(), QLineEdit()
        self.command = QPlainTextEdit()
        self.command.setToolTip("Recognized sensitive arguments and scripts are hidden.")
        self.command.setFixedHeight(61)
        for i, (title, field) in enumerate(
            (("Path", self.exe), ("Current folder", self.cwd), ("Command line", self.command))
        ):
            field.setReadOnly(True)
            grid.addWidget(QLabel(title), i, 0, Qt.AlignTop if i == 2 else Qt.AlignVCenter)
            grid.addWidget(field, i, 1)
        self._group(
            general,
            "Process",
            [
                ("pid", "Process ID"),
                ("ppid", "Parent process ID"),
                ("user", "User name"),
                ("started", "Started"),
                ("status", "Status"),
                ("nice", "Nice level"),
                ("threads", "Threads"),
                ("fds", "File descriptors"),
            ],
        )
        self._group(
            general,
            "Activity",
            [
                ("cpu", "CPU usage"),
                ("time", "CPU time"),
                ("read_rate", "Read speed"),
                ("write_rate", "Write speed"),
                ("gpu", "GPU usage"),
                ("vram", "Video memory"),
                ("engine", "GPU engine"),
                ("session", "Session ID"),
            ],
        )
        general.addStretch()
        memory = self._page("&Memory")
        self._group(
            memory,
            "Memory usage",
            [
                ("rss", "Working set"),
                ("peak", "Peak working set"),
                ("vms", "Virtual size"),
                ("faults", "Page faults"),
                ("read", "Total read"),
                ("write", "Total written"),
            ],
        )
        self.details = [
            ("private", "Private pages"),
            ("shared", "Shared pages"),
            ("Private_Clean", "Private clean"),
            ("Private_Dirty", "Private dirty"),
            ("Shared_Clean", "Shared clean"),
            ("Shared_Dirty", "Shared dirty"),
            ("Anonymous", "Anonymous"),
            ("AnonHugePages", "Huge pages"),
            ("Pss", "Proportional set"),
            ("Pss_File", "File PSS"),
            ("Pss_Anon", "Anonymous PSS"),
            ("Pss_Shmem", "Shared PSS"),
            ("Swap", "Swap"),
            ("Locked", "Locked"),
        ]
        self._group(memory, "Memory mappings", self.details)
        address_space = [
            ("VmPeak", "Peak virtual size"),
            ("VmData", "Data"),
            ("VmStk", "Stack"),
            ("VmExe", "Executable"),
            ("VmLib", "Libraries"),
            ("VmPTE", "Page tables"),
        ]
        self._group(memory, "Address space", address_space)
        self.details.extend(address_space)
        memory.addWidget(QLabel("Proportional set size (PSS) divides shared pages among their users."))
        self.messages[1] = QLabel()
        memory.addWidget(self.messages[1])
        memory.addStretch()
        self._table(
            2,
            "&Threads",
            ["Thread ID", "Name", "Status", "CPU Time", "Nice", "Last CPU"],
            [86, 166, 105, 92, 58],
        )
        self._table(3, "&Open Files", ["FD", "Type", "File or Object Name"], [63, 119])
        self.buttons("Close", None)
        self.setMinimumSize(615, 495)
        self.resize(675, 527)
        self.tabs.currentChanged.connect(self._load)
        self.refresh({"processes": [row]})

    def _page(self, title):
        page = QWidget()
        self.tabs.addTab(page, title)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        return layout

    def _group(self, layout, title, pairs):
        box = QGroupBox(title)
        grid = QGridLayout(box)
        grid.setContentsMargins(10, 18, 10, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        for i, (key, title) in enumerate(pairs):
            row, col = i // 2, i % 2 * 2
            grid.addWidget(QLabel(title), row, col)
            value = QLabel(_MISSING)
            value.setTextFormat(Qt.PlainText)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.labels[key] = value
            grid.addWidget(value, row, col + 1)
        layout.addWidget(box)

    def _table(self, tab, title, headers, widths):
        page = self._page(title)
        search = QLineEdit()
        search.setPlaceholderText("Find a thread…" if tab == 2 else "Find a file or descriptor…")
        search.setClearButtonEnabled(True)
        page.addWidget(search)
        table = QTableView()
        page.addWidget(table, 1)
        model = _List(table, headers)
        self.lists[tab] = model
        search.textChanged.connect(model.search)
        for column, width in enumerate(widths):
            table.setColumnWidth(column, width)
        self.messages[tab] = QLabel("Reading…")
        page.addWidget(self.messages[tab])

    def _load(self):
        if self.busy or self.exited:
            return
        self.busy = True
        work = _Read(self.key, self.tabs.currentIndex(), self.row.get("command"))
        work.results.ready.connect(self._ready, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(work)

    @pyqtSlot(int, object, str)
    def _ready(self, tab, data, message):
        self.busy = False
        if self.exited:
            return
        if message == "exited":
            self._ended()
            return
        if tab == 0 and data:
            cwd, command = data
            if self.cwd.text() != cwd:
                self.cwd.setText(cwd)
                self.cwd.home(False)
            if self.command.toPlainText() != command:
                self.command.setPlainText(command)
        elif tab == 1:
            for key, _ in self.details:
                self.labels[key].setText(_size((data or {}).get(key)))
            self.messages[tab].setText(message)
        elif tab in self.lists:
            self.lists[tab].update_rows(data or [])
            self.messages[tab].setText(
                message or (f"{len(data):,} threads" if tab == 2 else f"{len(data):,} open descriptors")
            )
        if tab != self.tabs.currentIndex():
            self._load()

    def _ended(self):
        self.exited = True
        self.notice.show()
        for label in self.messages.values():
            if label.text() == "Reading…":
                label.setText("No sample available.")

    def refresh(self, snapshot):
        if self.exited:
            return
        row = next((r for r in snapshot["processes"] if (r["pid"], r["start"]) == self.key), None)
        if row is None or row.get("state") in processes._DEAD:
            self._ended()
            return
        self.row = row
        path = row.get("exe") or _MISSING
        if path != self.exe.text():
            self.exe.setText(path)
            self.exe.home(False)
        for key in (
            "pid",
            "ppid",
            "user",
            "started",
            "status",
            "nice",
            "threads",
            "fds",
            "cpu",
            "time",
            "read_rate",
            "write_rate",
            "gpu",
            "vram",
            "engine",
            "session",
            "rss",
            "peak",
            "vms",
            "faults",
            "read",
            "write",
        ):
            value = row.get(key)
            if value is None:
                text = _MISSING
            elif key == "started":
                text = time.strftime("%x %X", time.localtime(value))
            elif key == "time":
                text = _clock(value)
            elif key in ("cpu", "gpu"):
                text = _percent(value)
            elif key in ("vram", "rss", "peak", "vms", "read", "write"):
                text = _size(value)
            elif key.endswith("_rate"):
                text = _size(value) + "/s"
            else:
                text = str(value)
            if self.labels[key].text() != text:
                self.labels[key].setText(text)
        self._load()
