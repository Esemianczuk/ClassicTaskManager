"""Qt adapter for the shared Linux sampler. Run polling on one worker thread."""

import traceback

from PyQt5.QtCore import QObject, pyqtSignal, pyqtSlot

from winmon import Monitor, associate

__all__ = ["Sampler", "associate"]


class Sampler(QObject):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.monitor = None

    @pyqtSlot(bool)
    def poll(self, force):
        try:
            if self.monitor is None:
                self.monitor = Monitor(icons=True)
            self.ready.emit(self.monitor.sample(force))
        except Exception:
            self.failed.emit(traceback.format_exc())

    @pyqtSlot()
    def shutdown(self):
        if self.monitor is not None:
            self.monitor.close()
            self.monitor = None
