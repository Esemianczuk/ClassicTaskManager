"""Bounded asynchronous polling. Only one snapshot may be in flight."""

import time
import traceback
from PyQt5.QtCore import QObject, pyqtSignal, pyqtSlot
from system_info import SystemMonitor, services, sessions
from processes import ProcessMonitor
from gpu import GpuMonitor
from windows import WindowMonitor
from app_usage import summarize


def associate(rows, gpus):
    index = {r["pid"]: r for r in rows}
    multiple = len(gpus) > 1
    for dev in gpus:
        for pid, reading in dev["processes"].items():
            r = index.get(pid)
            if not r:
                continue
            if reading["used"] is not None:
                r["vram"] = (r.get("vram") or 0) + reading["used"]
            if reading["gpu"] is not None:
                r["gpu"] = max(r.get("gpu") or 0, reading["gpu"])
            label = (str(dev["index"]) + " " if multiple else "") + reading["type"]
            r["engine"] = ", ".join(filter(bool, [r.get("engine"), label]))
    return index


class Sampler(QObject):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.system = None
        self.last_services = 0
        self.warnings = []
        self.units = []
        self.users = []

    @pyqtSlot(bool)
    def poll(self, force):
        try:
            if not self.system:
                self.processes = ProcessMonitor()
                self.gpu = GpuMonitor()
                self.windows = WindowMonitor()
                self.system = SystemMonitor()
            s = self.system.sample()
            s["processes"] = self.processes.sample()
            s["gpus"] = self.gpu.sample()
            s["gpu_error"] = self.gpu.error
            s["index"] = associate(s["processes"], s["gpus"])
            s["windows"] = summarize(self.windows.sample(), s["processes"])
            s["window_error"] = self.windows.error
            if force or time.monotonic() - self.last_services >= 5:
                self.last_services = time.monotonic()
                self.units, self.warnings = services()
                try:
                    self.users = sessions()
                except Exception as exc:
                    self.users = []
                    self.warnings.append("Sessions: " + str(exc))
            s.update(services=self.units, users=self.users, warnings=self.warnings)
            self.ready.emit(s)
        except Exception:
            self.failed.emit(traceback.format_exc())

    @pyqtSlot()
    def shutdown(self):
        if self.system:
            self.windows.close()
            self.gpu.close()
