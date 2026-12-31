"""Menu commands shared by the process, GPU and applications views."""

import json
import os
from pathlib import Path
from PyQt5.QtCore import QProcess, QUrl, QTimer, Qt, QObject, QRunnable, pyqtSignal, QThreadPool
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QMenu, QApplication
from dialogs import Run, message, Affinity
from properties import Properties
from resources import ResourceMonitor
import processes
from windows import window_action, arrange, validate_window

# Pin what the privileged interpreter executes, including across the authentication
# dialog. Reject links and non-regular files before reading the helper.
HELPER_HASH = "2b995fe99ab00e17d9b25e12da2057b883e0e921ac676b09e0f72ea7b2d520d2"
PINNED_LAUNCHER = (
    "import sys, hashlib, os, stat; sys.argv.pop(0); "
    "fd=os.open(sys.argv[0],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK); "
    "stat.S_ISREG(os.fstat(fd).st_mode) or sys.exit('Invalid action helper'); "
    "data=os.fdopen(fd,'rb').read(65537); "
    "hashlib.sha256(data).hexdigest()=="
    + repr(HELPER_HASH)
    + " or sys.exit('Task Manager helper changed. Reinstall the application.'); "
    "exec(compile(data, sys.argv[0], 'exec'))"
)


def item(menu, title, fn, enabled=True, checked=None):
    act = menu.addAction(title)
    act.setEnabled(bool(enabled))
    if checked is not None:
        act.setCheckable(True)
        act.setChecked(checked)
    act.triggered.connect(lambda _=False: fn())
    return act


class Receiver(QObject):
    done = pyqtSignal(object)


class Job(QRunnable):
    def __init__(self, args, receiver):
        super().__init__()
        self.args = args
        self.receiver = receiver

    def run(self):
        try:
            errors = processes.control(*self.args)
        except Exception as exc:
            errors = [str(exc)]
        try:
            self.receiver.done.emit((self.args, errors))
        except RuntimeError:
            pass


class Actions:
    def new_task(self):
        dlg = Run(self)
        dlg.exec_()
        dlg.deleteLater()

    def error(self, text):
        message(self, "Task Manager", text[:1600], warning=True)

    def show_panel(self, dialog):
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.panels.add(dialog)
        dialog.finished.connect(lambda _: self.panels.discard(dialog))
        dialog.show()
        if self.snapshot:
            dialog.refresh(self.snapshot)

    def resources(self):
        for panel in self.panels:
            if isinstance(panel, ResourceMonitor):
                panel.showNormal()
                panel.raise_()
                panel.activateWindow()
                return
        self.show_panel(ResourceMonitor(self))

    def properties(self, row):
        if row and row.get("start") is not None:
            self.show_panel(Properties(self, row))

    def family(self, row):
        if row and row.get("start") is not None:
            from family import Family

            self.show_panel(Family(self, row))

    def go_process(self, pid):
        r = self.snapshot.get("index", {}).get(pid)
        if not r:
            self.error("This process is no longer available.")
            return
        if r["uid"] != os.geteuid():
            self.all_users.setChecked(True)
        if r["kernel"]:
            self.kernel_threads.setChecked(True)
        self.search.clear()
        self.tabs.setCurrentWidget(self.process_page)
        self.populate_processes()
        if not self.proc.pick(lambda p: p["pid"] == pid):
            self.error("This process is no longer available.")
            return
        self.proc.setFocus()
        self.raise_()
        self.activateWindow()

    def go_gpu(self, pid):
        for i, g in enumerate(self.snapshot["gpus"]):
            if pid in g["processes"]:
                self.gpu.combo.setCurrentIndex(i)
                self.tabs.setCurrentWidget(self.gpu)
                self.gpu.table.pick(lambda p: p["pid"] == pid)
                self.gpu.table.setFocus()
                return
        self.error("This process no longer has a GPU context.")

    def go_service(self, pid):
        self.service_search.clear()
        self.tabs.setCurrentWidget(self.service_page)
        if not self.svc.pick(lambda s: s["pid"] == pid):
            self.error("No service currently owns this PID.")
            return
        self.svc.setFocus()

    def process_menu(self, row, pos):
        if not row or row.get("start") is None:
            return
        menu = QMenu(self)
        protected = row.get("kernel") or row["pid"] in processes._protected()
        available = not protected and row.get("state") not in ("X", "Z", "x")

        def act(label, action, value=None, enabled=True, which=menu, checked=None):
            return item(
                which, label, lambda: self.do_action(row, action, value), available and enabled, checked
            )

        act("&End Process\tDel", "kill")
        act("End Process &Tree\tShift+Del", "kill_tree")
        act("Request &Termination (SIGTERM)", "terminate")
        menu.addSeparator()
        stopped = row.get("state") in ("T", "t")
        act("&Suspend Process", "suspend", enabled=not stopped)
        act("&Resume Process", "resume", enabled=stopped)
        priority = menu.addMenu("Set &Priority")
        priority.setEnabled(available)
        for title, level in [
            ("High", -10),
            ("Above Normal", -5),
            ("Normal", 0),
            ("Below Normal", 5),
            ("Low", 10),
            ("Idle", 19),
        ]:
            act(f"{title}  ({level})", "nice", level, which=priority, checked=row.get("nice") == level)
        act("Set &Affinity...", "affinity")
        menu.addSeparator()
        item(menu, "Show Process &Tree...", lambda: self.family(row))
        item(
            menu,
            "Go To Parent Process",
            lambda: self.go_process(row["ppid"]),
            row.get("ppid") in self.snapshot["index"],
        )
        if self.tabs.currentWidget() == self.gpu:
            item(menu, "&Go To Process", lambda: self.go_process(row["pid"]))
        else:
            item(menu, "Go To &GPU", lambda: self.go_gpu(row["pid"]), row.get("engine"))
        item(
            menu,
            "Go To Ser&vice",
            lambda: self.go_service(row["pid"]),
            any(s["pid"] == row["pid"] for s in self.snapshot["services"]),
        )
        menu.addSeparator()
        item(
            menu,
            "Open &File Location",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(row["exe"]))),
            row.get("exe"),
        )
        item(menu, "Copy P&ID", lambda: QApplication.clipboard().setText(str(row["pid"])))
        item(menu, "P&roperties\tAlt+Enter", lambda: self.properties(row))
        menu.exec_(pos)
        menu.deleteLater()

    def do_action(self, row, action, value=None):
        if not row or row.get("start") is None:
            return
        pid, tick = row["pid"], row["start"]
        if row.get("kernel") or pid in processes._protected():
            self.error("This is a protected process.")
            return
        tag = f"{row['name']} (PID {pid})"
        detail = None
        try:
            if action == "affinity" and value is None:
                dlg = Affinity(
                    self, row, processes.get_affinity(pid, tick), sorted(processes._online_cpus())
                )
                ok = dlg.exec_()
                value = dlg.cpus()
                dlg.deleteLater()
                if not ok:
                    return
            elif action in ("kill", "kill_tree", "terminate", "suspend", "nice"):
                if action == "kill_tree":
                    members = processes.tree(pid, tick)
                    detail = "\n".join(f"{p:>8}     {name}" for p, _, name in members)
                    label = "End Process Tree"
                    body = (
                        f"End {tag} and all its descendants?\n\nThe tree currently contains {len(members)} "
                        "processes. New children will also be ended. Unsaved work will be lost."
                    )
                elif action == "kill":
                    label = "End Process"
                    body = f"End {tag} immediately?\n\nThe process will be forced to close. Unsaved work will be lost."
                elif action == "terminate":
                    label = "Terminate"
                    body = f"Send SIGTERM to {tag}? The program can handle or ignore this request."
                elif action == "suspend":
                    label = "Suspend"
                    body = f"Suspend {tag}? It will stop responding until resumed. Its memory stays allocated."
                else:
                    label = "Change Priority"
                    body = f"Change the priority of {tag} to nice {value}? This applies to all of its threads."
                if action in ("kill", "kill_tree", "terminate", "suspend"):
                    from properties import _safe_command

                    context = _safe_command(row.get("command")) if row.get("command") else row.get("exe")
                    if context:
                        body += "\n\n" + (context if len(context) < 185 else context[:182] + "…")
                if row.get("engine") and action in ("kill", "kill_tree", "terminate"):
                    body += "\n\nThis ends the entire program, including its GPU work."
                if not message(self, "Task Manager – " + label, body, label, detail):
                    return
            if action == "affinity" and not value:
                return
            args = (pid, tick, action, value)
            self.active_jobs += 1
            QThreadPool.globalInstance().start(Job(args, self.receiver))
        except (OSError, ValueError) as exc:
            self.error(str(exc))

    def control_done(self, result):
        self.active_jobs -= 1
        args, errors = result
        self.poll(True)
        if not errors:
            return
        failure = "\n".join(errors[:8])
        if ("[Errno 1]" in failure or "[Errno 13]" in failure) and os.path.exists("/usr/bin/pkexec"):
            if message(
                self,
                "Access Denied",
                f"Linux denied this action on PID {args[0]}. "
                "Retry this action once with administrator privileges?",
                "Authenticate...",
                failure,
            ):
                self.run_command(
                    [
                        "/usr/bin/pkexec",
                        "/usr/bin/python3",
                        "-I",
                        "-S",
                        "-B",
                        "-c",
                        PINNED_LAUNCHER,
                        str(Path(processes.__file__).resolve()),
                        "--control",
                        str(args[0]),
                        str(args[1]),
                        args[2],
                        json.dumps(args[3]),
                    ]
                )
            return
        self.error(failure)

    def run_command(self, args):
        proc = QProcess(self)
        self.commands.add(proc)
        proc.setProcessChannelMode(QProcess.MergedChannels)

        def failed(error):
            if error == QProcess.FailedToStart:
                self.commands.discard(proc)
                self.error(proc.errorString())
                proc.deleteLater()

        def finished(code, status):
            self.commands.discard(proc)
            response = bytes(proc.readAllStandardOutput()).decode(errors="replace").strip()
            proc.deleteLater()
            if code or status:
                self.error(response or f"Command failed with status {code}.")
            self.poll(True)
            QTimer.singleShot(800, lambda: self.poll(True))

        proc.finished.connect(finished)
        proc.errorOccurred.connect(failed)
        proc.start(args[0], args[1:])

    def app_action(self, action, selection=None):
        rows = selection if selection is not None else self.apps.selected()
        if not rows:
            return
        try:
            if action in ("horizontal", "vertical", "cascade"):
                arrange([r["xid"] for r in rows], action, expected=rows)
                return
            if action in ("process", "kill", "kill_tree"):
                validate_window(rows[0]["xid"], rows[0])
            if action == "process":
                if self.snapshot["index"].get(rows[0]["pid"], {}).get("start") != rows[0]["start"]:
                    self.error("The window’s original process is no longer available.")
                    return
                self.go_process(rows[0]["pid"])
                return
            if action in ("kill", "kill_tree"):
                row = self.snapshot["index"].get(rows[0]["pid"])
                if not rows[0].get("verified") or not row or row["start"] != rows[0].get("start"):
                    self.error("The window’s original process is no longer available.")
                    return
                self.do_action(row, action)
                return
            for r in rows:
                window_action(r["xid"], action, expected=r)
            if action == "switch" and self.min_switch.isChecked():
                self.showMinimized()
        except (RuntimeError, OSError, ValueError) as exc:
            self.error(str(exc))

    def window_menu(self, menu, rows):
        menu.clear()

        def command(label, action, enable):
            return item(menu, label, lambda: self.app_action(action, rows), enable)

        single = len(rows) == 1
        command("&Switch To", "switch", single).setFont(self.bold_font)
        command("&Bring To Front", "front", single)
        menu.addSeparator()
        command("Tile &Horizontally", "horizontal", len(rows) > 1)
        command("Tile &Vertically", "vertical", len(rows) > 1)
        command("&Cascade", "cascade", len(rows) > 1)
        menu.addSeparator()
        command("Mi&nimize", "minimize", rows)
        command("Ma&ximize", "maximize", rows)
        command("&Restore", "restore", rows)
        menu.addSeparator()
        command("&End Task\tDel", "close", rows)
        ok = single and rows[0].get("verified") and rows[0].get("start") is not None
        command("Force End &Process...", "kill", ok)
        command("End Process Tree...", "kill_tree", ok)
        command("&Go To Process", "process", ok)

    def service_action(self, r, action):
        if not r:
            return
        scope = r["scope"]
        unit = r["unit"]
        if not message(
            self,
            "Services",
            f"{action.capitalize()} the {scope.lower()} service {unit}?"
            + ("\n\nThis may interrupt running programs." if action != "start" else ""),
            action.capitalize(),
        ):
            return
        cmd = ["/usr/bin/systemctl", "--no-pager", "--no-block"]
        if scope == "User":
            cmd.append("--user")
        if action != "start":
            from system_info import services

            current = next((s for s in services()[0] if s["unit"] == unit and s["scope"] == scope), None)
            if not current or current["pid"] != r["pid"] or current["active"] != r["active"]:
                self.error("The service has changed. Refresh and select it again.")
                self.poll(True)
                return
        self.run_command(cmd + [action, "--", unit])

    def service_menu(self, menu, r):
        active = r["active"] == "active"
        for action in ["start", "stop", "restart"]:
            item(
                menu,
                action.capitalize() + " Service",
                lambda a=action: self.service_action(r, a),
                active if action == "stop" else not active if action == "start" else True,
            )
        menu.addSeparator()
        item(menu, "Go To &Process", lambda: self.go_process(r["pid"]), r["pid"])

    def user_action(self, r, action):
        if not r:
            return
        if action == "process":
            self.all_users.setChecked(True)
            self.search.setText("uid:" + str(r["uid"]))
            self.tabs.setCurrentWidget(self.process_page)
            return
        label = {"terminate-session": "Log Off", "lock-session": "Lock", "activate": "Switch To"}[action]
        body = f"{label} {r['name']} (session {r['sid']})?"
        if action == "terminate-session":
            body += "\n\nAll programs in that session will close. Unsaved data will be lost."
        if not message(self, "Users", body, label):
            return
        from system_info import sessions

        try:
            if not any(
                (s["sid"], s["leader"], s["started"]) == (r["sid"], r["leader"], r["started"])
                for s in sessions()
            ):
                raise RuntimeError("The selected session is no longer active.")
        except Exception as exc:
            self.error(str(exc))
            return
        self.run_command(["/usr/bin/loginctl", action, "--", r["sid"]])
