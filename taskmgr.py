#!/usr/bin/python3
"""Classic Task Manager for Linux desktop sessions."""
import os
import sys
import signal
from PyQt5.QtCore import (
    Qt,
    QSettings,
    QTimer,
    QThread,
    QMetaObject,
    QEvent,
    QStandardPaths,
    pyqtSignal,
    QPoint,
)
from PyQt5.QtGui import QFont, QKeySequence, QCursor
from PyQt5.QtWidgets import (
    QApplication,
    QWidget,
    QTabWidget,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QMenuBar,
    QMenu,
    QActionGroup,
    QCheckBox,
    QLineEdit,
    QFrame,
    QShortcut,
    QSystemTrayIcon,
    QSizeGrip,
)
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
import classic
from actions import Actions, item, Receiver
from sampling import Sampler
from drives import Drives
from dialogs import message
from networking import Networking
from charts import Performance, Graphics, SensorPanel, layout, History, Meter, line
from tables import Table, P_COLUMNS, S_COLUMNS, W_COLUMNS, U_COLUMNS, size

TITLE = "Task Manager"
SPEEDS = {"&High": 500, "&Normal": 1000, "&Low": 4000, "&Paused": 0}


def check(menu, label, state, fn=None):
    a = menu.addAction(label)
    a.setCheckable(True)
    a.setChecked(state)
    if fn:
        a.toggled.connect(fn)
    return a


def button(label, fn):
    b = QPushButton(label)
    b.clicked.connect(lambda _=False: fn())
    return b


def choices(menu, values, selected, fn):
    group = QActionGroup(menu)
    for title, value in values.items():
        a = check(menu, title, value == selected)
        a.setData(value)
        group.addAction(a)
    group.triggered.connect(lambda a: fn(a.data()))
    return group


class TaskManager(Actions, classic.Chrome, QWidget):
    request = pyqtSignal(bool)

    def __init__(self, settings=None):
        super().__init__()
        self.prefs = settings or QSettings("ClassicTaskManager", "TaskManager")
        self.receiver = Receiver(self)
        self.receiver.done.connect(self.control_done)
        self.active_jobs = 0
        self.commands = set()
        self.delayed = None
        self.defer = QTimer(self)
        self.defer.setSingleShot(True)
        self.defer.timeout.connect(self.apply_delayed)
        self.panels = set()
        self.snapshot = {}
        self.in_flight = False
        self.pending = False
        self.closing = False
        self.tray = None
        self.bold_font = QFont(QApplication.font())
        self.bold_font.setBold(True)
        self.speed = self.prefs.value("update", 1000, type=int)
        if self.speed not in (500, 1000, 4000):
            self.speed = 1000
        self.setWindowIcon(classic.icon())
        self.setup_frame(TITLE)
        self.setMinimumSize(630, 498)
        self.main = layout(self.body, 0, 0)
        self.bar = QMenuBar()
        self.bar.setNativeMenuBar(False)
        self.main.addWidget(self.bar)
        self.wrapper = QWidget()
        self.pad = layout(self.wrapper, 0)
        self.pad.setContentsMargins(6, 5, 6, 6)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(False)
        self.tabs.setUsesScrollButtons(True)
        self.pad.addWidget(self.tabs)
        self.main.addWidget(self.wrapper, 1)
        self.build_tabs()
        self.build_status()
        self.build_menu()
        self.build_tray()
        self.build_shortcuts()
        for t in self.tables.values():
            state = self.prefs.value("columns/" + t.settings_name)
            if state:
                t.horizontalHeader().restoreState(state)
            t.customContextMenuRequested.connect(lambda pos, table=t: self.context(table, pos))
        self.tabs.currentChanged.connect(self.tab_changed)
        self.tabs.setCurrentIndex(
            max(0, min(self.tabs.count() - 1, self.prefs.value("tab", 3, type=int)))
        )
        self.tab_changed()
        if self.top.isChecked():
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.resize(823, 603)
        if self.prefs.contains("geometry"):
            self.restoreGeometry(self.prefs.value("geometry"))
        else:
            desktop = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            self.move(desktop.availableGeometry().center() - self.rect().center())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(self.speed)
        self.thread = QThread(self)
        self.worker = Sampler()
        self.worker.moveToThread(self.thread)
        self.request.connect(self.worker.poll)
        self.worker.ready.connect(self.receive)
        self.worker.failed.connect(self.failed)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.start()
        QApplication.instance().installEventFilter(self)
        self.poll(True)

    def pref(self, key, default=False):
        return self.prefs.value(key, default, type=bool)

    def page(self, title):
        page = QWidget()
        self.tabs.addTab(page, title)
        return page, layout(page, 9, 8)

    def build_tabs(self):
        self.app_page, v = self.page("Applications")
        self.apps = Table(
            "Applications", W_COLUMNS, lambda r: (r["xid"], r["pid"], r.get("start")), "title", multi=True
        )
        self.apps.horizontalHeader().setStretchLastSection(True)
        self.apps.doubleClicked.connect(lambda: self.app_action("switch"))
        self.app_error = QLabel()
        self.app_error.hide()
        v.addWidget(self.app_error)
        v.addWidget(self.apps, 1)
        bottom = QHBoxLayout()
        self.end_task = button("&End Task", lambda: self.app_action("close"))
        self.switch = button("&Switch To", lambda: self.app_action("switch"))
        bottom.addStretch()
        for b in (self.end_task, self.switch, button("&New Task...", self.new_task)):
            b.setMinimumWidth(94)
            bottom.addWidget(b)
        v.addLayout(bottom)
        self.apps.selectionUpdated.connect(self.update_buttons)

        self.process_page, v = self.page("Processes")
        self.proc = Table("Processes", P_COLUMNS, lambda r: (r["pid"], r["start"]), "cpu", True)
        self.proc.doubleClicked.connect(lambda: self.properties(self.proc.item()))
        v.addWidget(self.proc, 1)
        bottom = QHBoxLayout()
        self.all_users = QCheckBox("Show processes from all &users")
        self.all_users.setChecked(self.pref("allUsers", True))
        self.all_users.toggled.connect(self.populate_processes)
        bottom.addWidget(self.all_users)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find process  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip(
            "Find a program, PID, path, argument or owner. Use pid:123, ppid:123 or uid:1000 for an exact match."
        )
        self.search.setMaximumWidth(270)
        self.search.setAccessibleName("Find process")
        self.search.textChanged.connect(self.populate_processes)
        self.search.returnPressed.connect(self.focus_match)
        bottom.addWidget(self.search, 1)
        bottom.addStretch()
        self.tree_button = button(
            "End Process &Tree", lambda: self.do_action(self.proc.item(), "kill_tree")
        )
        self.end_proc = button("&End Process", lambda: self.do_action(self.proc.item(), "kill"))
        bottom.addWidget(self.tree_button)
        bottom.addWidget(self.end_proc)
        self.proc.selectionUpdated.connect(self.update_buttons)
        v.addLayout(bottom)

        self.service_page, v = self.page("Services")
        self.svc = Table("Services", S_COLUMNS, lambda r: (r["scope"], r["name"]), "name")
        self.svc.doubleClicked.connect(
            lambda: (
                self.go_process(self.svc.item()["pid"])
                if self.svc.item() and self.svc.item()["pid"]
                else None
            )
        )
        self.svc_error = QLabel()
        self.svc_error.setTextFormat(Qt.PlainText)
        self.svc_error.setWordWrap(True)
        self.svc_error.hide()
        v.addWidget(self.svc_error)
        v.addWidget(self.svc, 1)
        bottom = QHBoxLayout()
        self.service_search = QLineEdit()
        self.service_search.setPlaceholderText("Find service  (Ctrl+F)")
        self.service_search.setAccessibleName("Find service")
        self.service_search.setClearButtonEnabled(True)
        self.service_search.textChanged.connect(self.populate_services)
        self.service_search.setMaximumWidth(265)
        bottom.addWidget(self.service_search)
        bottom.addStretch()
        self.service_buttons = []
        for action in ("start", "stop", "restart"):
            b = button(
                action.capitalize() + " Service", lambda a=action: self.service_action(self.svc.item(), a)
            )
            self.service_buttons.append(b)
            bottom.addWidget(b)
        self.svc.selectionUpdated.connect(self.update_buttons)
        v.addLayout(bottom)

        self.perf = Performance()
        self.perf.resources.clicked.connect(self.resources)
        self.perf.sensors.clicked.connect(self.show_sensors)
        self.tabs.addTab(self.perf, "Performance")
        self.net = Networking()
        self.net.adapters.all.setChecked(self.pref("virtual"))
        self.net.apps.local.setChecked(self.pref("networkLocal", True))
        self.net.apps.go.clicked.connect(self.network_process)
        self.net.apps.connections.clicked.connect(lambda: self.resources(network=True))
        self.net.apps.table.doubleClicked.connect(lambda: self.properties(self.network_target()))
        self.tabs.addTab(self.net, "Networking")
        self.user_page, v = self.page("Users")
        self.users = Table("Users", U_COLUMNS, lambda r: (r["sid"], r["leader"]), "name")
        v.addWidget(self.users, 1)
        bottom = QHBoxLayout()
        self.user_buttons = []
        bottom.addStretch()
        for title, action in [
            ("Show Processes", "process"),
            ("Switch To", "activate"),
            ("Lock", "lock-session"),
            ("Log Off...", "terminate-session"),
        ]:
            b = button(title, lambda a=action: self.user_action(self.users.item(), a))
            bottom.addWidget(b)
            self.user_buttons.append(b)
        self.users.selectionUpdated.connect(self.update_buttons)
        v.addLayout(bottom)
        self.gpu = Graphics()
        self.gpu.table.doubleClicked.connect(lambda: self.properties(self.gpu.table.item()))
        self.gpu.go.clicked.connect(
            lambda: self.go_process(self.gpu.table.item()["pid"]) if self.gpu.table.item() else None
        )
        self.gpu.kill.clicked.connect(lambda: self.do_action(self.gpu.table.item(), "kill"))
        self.gpu.killtree.clicked.connect(lambda: self.do_action(self.gpu.table.item(), "kill_tree"))
        self.tabs.addTab(self.gpu, "GPU")
        self.drives = Drives()
        self.tabs.addTab(self.drives, "Drives")
        self.tables = {
            self.drives: self.drives.table,
            self.app_page: self.apps,
            self.process_page: self.proc,
            self.service_page: self.svc,
            self.user_page: self.users,
            self.gpu: self.gpu.table,
            self.net: self.net.apps.table,
            self.net.adapters: self.net.adapters.table,
        }
        self.update_buttons()

    def build_status(self):
        self.status = QWidget()
        bar = layout(self.status, 0, 2, True)
        self.status_fields = []
        for initial, weight in [
            ("Processes: —", 10),
            ("CPU Usage: —", 12),
            ("GPU Usage: —", 12),
            ("Commit Charge: —", 21),
        ]:
            label = QLabel(initial)
            label.setFrameStyle(QFrame.Panel | QFrame.Sunken)
            label.setLineWidth(1)
            label.setIndent(4)
            label.setFixedHeight(20)
            bar.addWidget(label, weight)
            self.status_fields.append(label)
        bar.addWidget(QSizeGrip(self))
        self.main.addWidget(self.status)

    def build_menu(self):
        file = self.bar.addMenu("&File")
        item(file, "&New Task (Run...)\tCtrl+N", self.new_task)
        file.addSeparator()
        item(file, "E&xit Task Manager\tAlt+F4", self.close)
        opts = self.bar.addMenu("&Options")
        self.top = check(opts, "&Always On Top", self.pref("top"), self.on_top)
        self.min_switch = check(opts, "&Minimize On Use", self.pref("minSwitch", True))
        self.tray_hide = check(opts, "&Hide When Minimized", self.pref("trayHide"))
        opts.addSeparator()
        self.kernel_threads = check(
            opts, "Show &Kernel Threads", self.pref("kernelThreads"), self.populate_processes
        )
        view = self.bar.addMenu("&View")
        item(view, "&Refresh Now\tF5", lambda: self.poll(True))
        self.speed_menu = view.addMenu("&Update Speed")
        self.speeds = choices(self.speed_menu, SPEEDS, self.speed, self.set_speed)
        view.addSeparator()
        self.columns_action = item(view, "Select &Columns...", self.columns)
        self.sensors_action = item(view, "Temperatures...", self.show_sensors)
        self.sensors_action.setVisible(False)
        self.cpu_menu = view.addMenu("CPU &History")
        self.perf.history.per_core = self.pref("perCore")
        self.cpu_group = choices(
            self.cpu_menu,
            {"&All CPUs (one graph)": False, "&Logical CPUs (one graph per CPU)": True},
            self.perf.history.per_core,
            self.toggle_cores,
        )
        self.perf.history.kernel = self.pref("kernelTimes")
        self.kernel_times = check(
            view, "Show &Kernel Times", self.perf.history.kernel, self.toggle_kernel
        )
        self.cpu_popup = QMenu(self)
        self.cpu_popup.addActions(self.cpu_group.actions())
        self.cpu_popup.addSeparator()
        self.cpu_popup.addAction(self.kernel_times)
        view.addSeparator()
        item(view, "&Resource Monitor...", self.resources)
        self.win_menu = self.bar.addMenu("&Windows")
        self.win_menu.aboutToShow.connect(lambda: self.window_menu(self.win_menu, self.apps.selected()))
        helpmenu = self.bar.addMenu("&Help")
        item(helpmenu, "Task Manager &Help\tF1", self.help)
        item(
            helpmenu,
            "&About Task Manager",
            lambda: message(
                self,
                "About Task Manager",
                "Classic Task Manager 1.1\n\nLinux / X11 edition\n\nBuilt with Qt, procfs, systemd and NVIDIA NVML.",
            ),
        )

    def build_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_hide.setEnabled(False)
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray_menu = QMenu(self)
        item(self.tray_menu, "&Restore", self.restore)
        item(self.tray_menu, "New &Task...", self.new_task)
        self.tray_menu.addAction(self.top)
        self.tray_menu.addSeparator()
        item(self.tray_menu, "E&xit Task Manager", self.close)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(
            lambda reason: (
                self.restore()
                if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick)
                else None
            )
        )
        self.tray.show()

    def build_shortcuts(self):
        for key, fn in [
            ("Ctrl+N", self.new_task),
            ("Ctrl+F", self.find),
            ("F5", lambda: self.poll(True)),
            ("F1", self.help),
            ("Alt+Space", lambda: self.caption.system_menu(self.mapToGlobal(QPoint(4, 24)))),
            ("Ctrl+Shift+F", self.toggle_compact),
        ]:
            QShortcut(QKeySequence(key), self, activated=fn)

    def help(self):
        message(
            self,
            "Task Manager Help",
            "Double-click a graph or the tab border for a compact view. Double-click again to restore.\n\n"
            "Ctrl+N runs a task. Ctrl+F finds a process. F5 samples once, even while paused. Right-click a row or a column header for more commands.\n\n"
            "End Task asks a window to close. Delete on Processes or GPU ends the whole program. Shift+Delete ends its tree. Both require confirmation. Suspending a process retains its GPU memory.\n\n"
            "GPU types are G for graphics and C for compute. A dash means no counter was available. CPU percentages use the entire machine.\n\n"
            "Right-click the CPU graph to see all logical processors or show kernel time in red. Hover for GHz. View → Temperatures lists detected sensors. On Networking, Applications shows TCP rates and socket counts. Adapters shows interface traffic. Use Ctrl+Tab to change tabs.",
        )

    def update_buttons(self):
        apps = len(self.apps.selected())
        self.end_task.setEnabled(apps > 0)
        self.switch.setEnabled(apps == 1)
        row = self.proc.item()
        for btn in (self.end_proc, self.tree_button):
            btn.setEnabled(bool(row and not row["kernel"] and row["pid"] not in (1, os.getpid())))
        svc = self.svc.item()
        for i, b in enumerate(self.service_buttons):
            b.setEnabled(bool(svc and (i == 2 or (svc["active"] == "active") == (i == 1))))
        for b in self.user_buttons:
            b.setEnabled(bool(self.users.item()))

    def tab_changed(self):
        tab = self.tabs.currentWidget()
        self.win_menu.menuAction().setVisible(tab == self.app_page)
        self.columns_action.setVisible(tab in self.tables)
        self.cpu_menu.menuAction().setVisible(tab == self.perf)
        self.kernel_times.setVisible(tab == self.perf)
        if tab == self.process_page:
            self.populate_processes()
        if tab == self.service_page:
            self.populate_services()

    def toggle_cores(self, value):
        for action in self.cpu_group.actions():
            action.setChecked(action.data() == bool(value))
        self.perf.history.per_core = bool(value)
        self.perf.history.rebuild()

    def toggle_kernel(self, value):
        history = self.perf.history
        history.kernel = value
        for c in [history.all] + history.charts:
            c.secondary = value
            c.update()
        if self.snapshot:
            self.perf.cpu.kernel = self.snapshot["cpu"][0][1] if value else None
            self.perf.cpu.update()

    def current_table(self):
        tab = self.tabs.currentWidget()
        return self.net.table if tab == self.net else self.tables.get(tab)

    def columns(self):
        tab = self.current_table()
        if tab:
            tab.columns()

    def on_top(self, state):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, state)
        self.show()

    def set_speed(self, value):
        self.speed = value
        if value:
            self.timer.start(value)
            self.poll(True)
        else:
            self.timer.stop()
        self.setWindowTitle(TITLE if value else TITLE + " – Paused")
        self.caption.update()

    def show_sensors(self):
        if not self.snapshot.get("temperatures"):
            return
        for panel in self.panels:
            if isinstance(panel, SensorPanel):
                panel.showNormal()
                panel.raise_()
                panel.activateWindow()
                return
        self.show_panel(SensorPanel(self, self.perf.sensor_history))

    def network_target(self):
        row = self.net.apps.table.item()
        if row and row.get("start") is not None:
            r = self.snapshot.get("index", {}).get(row["pid"])
            if r and r["start"] == row["start"]:
                return r

    def network_process(self):
        target = self.network_target()
        if target:
            self.go_process(target["pid"])

    def toggle_compact(self):
        self.compact = not self.compact
        for q in (
            self.caption,
            self.bar,
            self.tabs.tabBar(),
            self.status,
            self.perf.details,
            self.perf.processor,
        ):
            q.setVisible(not self.compact)
        self.perf.thermal_strip.setVisible(bool(self.snapshot.get("temperatures")) and not self.compact)
        if self.compact:
            self.pad.setContentsMargins(0, 0, 0, 0)
            self.standard_size = self.size()
            self.perf.mem_box.setTitle("Memory History")
            self.perf.cpu_box.setTitle("CPU History")
            self.setMinimumSize(260, 210)
        else:
            self.pad.setContentsMargins(6, 5, 6, 6)
            self.perf.mem_box.setTitle("Physical Memory Usage History")
            self.perf.cpu_box.setTitle("CPU Usage History")
            self.setMinimumSize(630, 498)
            self.resize(self.standard_size)
        self.restyle()

    def eventFilter(self, obj, event):
        if not isinstance(obj, QWidget) or obj.window() != self:
            return False
        if event.type() == QEvent.ContextMenu and self.tabs.currentWidget() == self.perf:
            if obj in (self.perf.cpu, self.perf.cpu_box) or self.perf.cpu_box.isAncestorOf(obj):
                self.cpu_popup.popup(event.globalPos())
                return True
        if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            if (
                isinstance(obj, (History, Meter))
                or obj in (self.wrapper, self.tabs, self.status, self.perf, self.tabs.tabBar())
                or (self.compact and obj in (self, self.body, self.tabs.currentWidget()))
            ):
                self.toggle_compact()
                return True
        if self.compact and event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            if isinstance(obj, (Meter, History)) or obj in (self.wrapper, self.tabs, self.perf):
                self.windowHandle().startSystemMove()
        if event.type() == QEvent.KeyPress:
            k, mod = event.key(), event.modifiers()
            if k == Qt.Key_Escape:
                if obj in (self.search, self.service_search, self.net.apps.search) and obj.text():
                    obj.clear()
                elif self.compact:
                    self.toggle_compact()
                else:
                    self.close()
                return True
            table = self.current_table()
            if not table or obj not in (table, table.viewport()):
                return False
            if k == Qt.Key_C and mod == Qt.ControlModifier:
                table.copy()
                return True
            if k in (Qt.Key_Menu, Qt.Key_F10) and (k == Qt.Key_Menu or mod == Qt.ShiftModifier):
                self.context(table, table.visualRect(table.currentIndex()).center())
                return True
            if k in (Qt.Key_Delete, Qt.Key_Return, Qt.Key_Enter) and not event.isAutoRepeat():
                row = table.item()
                if not row:
                    return False
                if table == self.apps:
                    self.app_action("close" if k == Qt.Key_Delete else "switch")
                elif table == self.net.apps.table:
                    if k != Qt.Key_Delete:
                        self.properties(self.network_target())
                elif table in (self.proc, self.gpu.table):
                    if k == Qt.Key_Delete:
                        self.do_action(row, "kill_tree" if mod & Qt.ShiftModifier else "kill")
                    else:
                        self.properties(row)
                return True
        return False

    def context(self, table, pos):
        idx = table.indexAt(pos)
        if not idx.isValid():
            return
        if not table.selectionModel().isRowSelected(idx.row()):
            table.selectRow(idx.row())
        r = table.data_model.rows[idx.row()]
        pt = table.viewport().mapToGlobal(pos)
        if table in (self.proc, self.gpu.table):
            self.process_menu(r, pt)
            return
        menu = QMenu(self)
        if table == self.apps:
            self.window_menu(menu, table.selected())
        elif table == self.svc:
            self.service_menu(menu, r)
        elif table == self.users:
            for label, act in [
                ("Show Processes", "process"),
                ("Switch To", "activate"),
                ("Lock", "lock-session"),
                ("Log Off...", "terminate-session"),
            ]:
                item(menu, label, lambda a=act: self.user_action(r, a))
        elif table in (self.net.apps.table, self.net.adapters.table):
            if table == self.net.apps.table:
                target = self.network_target()
                item(menu, "&Go To Process", self.network_process, target)
                item(menu, "Show Process &Tree...", lambda: self.family(target), target)
                item(menu, "P&roperties", lambda: self.properties(target), target)
                item(menu, "Process &Actions...", lambda: self.process_menu(target, pt), target)
            item(menu, "Network Connections...", lambda: self.resources(network=True))
        menu.addSeparator()
        item(menu, "&Copy\tCtrl+C", table.copy)
        menu.exec_(pt)
        menu.deleteLater()

    def find(self):
        if self.current_table() == self.net.apps.table:
            edit = self.net.apps.search
        elif self.tabs.currentWidget() == self.service_page:
            edit = self.service_search
        else:
            self.tabs.setCurrentWidget(self.process_page)
            edit = self.search
        edit.setFocus()
        edit.selectAll()

    def focus_match(self):
        if self.proc.data_model.rows:
            self.proc.selectRow(0)
            self.proc.setFocus()

    def populate_processes(self):
        if not self.snapshot:
            return
        q = self.search.text().strip().casefold()
        key, sep, ident = q.partition(":")
        exact = sep and key in ("pid", "ppid", "uid") and ident.isdigit()
        all_users = self.all_users.isChecked()
        kernel = self.kernel_threads.isChecked()
        uid = os.geteuid()

        def matches(r):
            if (not all_users and r["uid"] != uid) or (r["kernel"] and not kernel):
                return False
            if exact:
                return str(r[key]) == ident
            return not q or any(
                q in str(r[k] or "").casefold() for k in ("name", "pid", "user", "exe", "command")
            )

        self.proc.fill([r for r in self.snapshot["processes"] if matches(r)])

    def populate_services(self):
        q = self.service_search.text().strip().casefold()
        self.svc.fill(
            [
                r
                for r in self.snapshot.get("services", [])
                if not q
                or q in (r["name"] + " " + r["description"] + " " + str(r["pid"] or "")).casefold()
            ]
        )

    def poll(self, force=False):
        if self.closing:
            return
        if self.in_flight:
            self.pending |= force
            return
        self.in_flight = True
        self.request.emit(force)

    def failed(self, reason):
        self.in_flight = False
        self.status_fields[0].setText("Update failed")
        self.status_fields[0].setToolTip(reason)
        print(reason, file=sys.stderr)

    def receive(self, s):
        self.in_flight = False
        if self.closing:
            return
        if self.pending:
            self.pending = False
            self.poll(True)
        # Avoid reordering a selected row under a click or an open context menu.
        self.delayed = s
        self.apply_delayed()

    def apply_delayed(self):
        if not self.delayed or self.closing:
            return
        if QApplication.mouseButtons() or QApplication.activePopupWidget():
            if not self.defer.isActive():
                self.defer.start(160)
            return
        s, self.delayed = self.delayed, None
        self.snapshot = s
        self.perf.sample(s)
        self.sensors_action.setVisible(bool(s.get("temperatures")))
        self.net.sample(s)
        self.gpu.sample(s)
        self.drives.sample(s)
        self.app_error.setText(s["window_error"])
        self.app_error.setVisible(bool(s["window_error"]))
        apps = []
        for r in s["windows"]:
            if r["pid"] == os.getpid() or r["xid"] == int(self.winId()):
                continue
            apps.append(r)
        self.apps.fill(apps)
        if self.tabs.currentWidget() == self.process_page:
            self.populate_processes()
        if self.tabs.currentWidget() == self.service_page:
            self.populate_services()
        self.users.fill(s["users"])
        self.svc_error.setText("  ".join(s["warnings"]))
        self.svc_error.setVisible(bool(s["warnings"]))
        self.tabs.setTabToolTip(2, "\n".join(s["warnings"]) or "Loaded system and user services")
        self.tabs.setTabToolTip(5, "\n".join(s["warnings"]) or "Login sessions")
        cpu = s["cpu"][0][0]
        gpu = max((g["gpu"] for g in s["gpus"] if g["gpu"] is not None), default=None)
        mem = s["mem"]
        fields = [
            f"Processes: {len(s['processes'])}",
            "CPU Usage: " + line(cpu, "%"),
            "GPU Usage: " + line(gpu, "%"),
            f"Commit Charge: {mem['Committed_AS']//1048576}M / {mem['CommitLimit']//1048576}M",
        ]
        for label, txt in zip(self.status_fields, fields):
            label.setText(txt)
        self.status_fields[0].setToolTip("All processes, including kernel threads")
        self.status_fields[3].setToolTip(
            "Physical Memory: " + size(mem["InUse"]) + " / " + size(mem["MemTotal"])
        )
        if self.tray:
            self.tray.setIcon(classic.icon(cpu or 0))
            self.tray.setToolTip("\n".join(fields))
        for panel in list(self.panels):
            panel.refresh(s)

    def restore(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (
            event.type() == QEvent.WindowStateChange
            and self.isMinimized()
            and self.tray
            and self.tray_hide.isChecked()
        ):
            QTimer.singleShot(0, self.hide)
        if event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange) and hasattr(
            self, "caption"
        ):
            self.caption.update()

    def closeEvent(self, event):
        if self.closing:
            return
        if self.active_jobs or self.commands:
            event.ignore()
            self.setWindowTitle("Task Manager – Waiting for action to finish")
            QTimer.singleShot(300, self.close)
            return
        self.closing = True
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)
        if self.tray:
            self.tray.hide()
        for dialog in list(self.panels):
            dialog.close()
        for key, value in {
            "top": self.top.isChecked(),
            "minSwitch": self.min_switch.isChecked(),
            "trayHide": self.tray_hide.isChecked(),
            "kernelThreads": self.kernel_threads.isChecked(),
            "allUsers": self.all_users.isChecked(),
            "perCore": self.perf.history.per_core,
            "kernelTimes": self.perf.history.kernel,
            "virtual": self.net.adapters.all.isChecked(),
            "networkLocal": self.net.apps.local.isChecked(),
            "tab": self.tabs.currentIndex(),
            "update": self.speed or 1000,
            "geometry": self.saveGeometry(),
        }.items():
            self.prefs.setValue(key, value)
        for table in self.tables.values():
            self.prefs.setValue("columns/" + table.settings_name, table.horizontalHeader().saveState())
        self.prefs.sync()
        QMetaObject.invokeMethod(self.worker, "shutdown", Qt.BlockingQueuedConnection)
        self.thread.quit()
        self.thread.wait()
        event.accept()


def start_app():
    # Keep the launch-time hint out of programs started via New Task.
    os.environ.pop("BAMF_DESKTOP_FILE_HINT", None)
    app = QApplication([sys.argv[0], "-name", "ClassicTaskManager"])
    app.setApplicationName("ClassicTaskManager")
    app.setDesktopFileName("classic-task-manager")
    app.setQuitOnLastWindowClosed(True)
    classic.init_fonts()
    classic.apply_style()
    app.setWindowIcon(classic.icon())
    return app


def main():
    app = start_app()
    folder = QStandardPaths.writableLocation(QStandardPaths.RuntimeLocation)
    path = os.path.join(
        folder, "classic-task-manager-" + os.getenv("DISPLAY", "").replace("/", "_") + ".sock"
    )
    client = QLocalSocket()
    client.connectToServer(path)
    if client.waitForConnected(300):
        client.disconnectFromServer()
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(path):
        QLocalServer.removeServer(path)
        if not server.listen(path):
            print(server.errorString(), file=sys.stderr)
            return 1
    manager = TaskManager()

    def activate():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        manager.restore()

    server.newConnection.connect(activate)
    app.aboutToQuit.connect(manager.close)
    signal.signal(signal.SIGINT, lambda *_: manager.close())
    signal.signal(signal.SIGTERM, lambda *_: manager.close())
    manager.show()
    result = app.exec_()
    server.close()
    return result


if __name__ == "__main__":
    sys.exit(main())
