"""Window tests. Run integration only on an isolated Xvfb + EWMH desktop.

Example from the application directory on Ubuntu Budgie:

  xvfb-run -a dbus-run-session -- sh -c '
    export HOME=$(mktemp -d) XDG_RUNTIME_DIR=$(mktemp -d)
    export LIBGL_ALWAYS_SOFTWARE=1 GSETTINGS_BACKEND=memory
    budgie-wm --x11 --sm-disable & wm=$!
    sleep 2
    CTM_TEST_XVFB=1 /usr/bin/python3 -m unittest discover -s tests -p test_windows.py
    result=$?
    kill "$wm"
    exit "$result"'
"""

import importlib.util
import os
import struct
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import windows


class WindowData(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("PyQt5"), "Desktop icon decoding requires PyQt5")
    def test_argb(self):
        # Small, full-size, then truncated oversize image.
        raw = struct.pack("=IIIII", 1, 1, 0xFF000000, 32, 32)
        raw += struct.pack("=I", 0xFF336699) * 1024
        raw += struct.pack("=II", 1024, 1024)
        image = windows._icon(raw)
        self.assertEqual(image.width(), 32)
        self.assertEqual(image.height(), 32)
        self.assertEqual(image.pixel(0, 0), 0xFF336699)
        for broken in (b"", b"bad", b"\xff" * 16, b"\x00" * 16):
            self.assertIsNone(windows._icon(broken))

    def test_missing_qt_does_not_break_icon_fallback(self):
        with patch.dict(sys.modules, {"PyQt5.QtCore": None, "PyQt5.QtGui": None}):
            self.assertIsNone(windows._icon(struct.pack("=III", 1, 1, 0xFF336699)))

    def test_tiling(self):
        area = (0, 35, 1001, 601)
        vertical = list(windows._rectangles(area, 3, "vertical"))
        self.assertEqual(vertical[0][:2], (0, 35))
        self.assertEqual(sum(box[2] for box in vertical), 1001)
        self.assertTrue(all(box[3] == 601 for box in vertical))
        horizontal = list(windows._rectangles(area, 3, "horizontal"))
        self.assertEqual(sum(box[3] for box in horizontal), 601)
        self.assertEqual(horizontal[-1][1] + horizontal[-1][3], 636)

    def test_display_is_optional(self):
        with patch.dict(os.environ, {"DISPLAY": ""}):
            monitor = windows.WindowMonitor()
            self.assertEqual(monitor.sample(), [])
            self.assertTrue(monitor.error)
            monitor.close()

    def test_identity_without_xres(self):
        props = {
            "WM_CLASS": b"test\0Example\0",
            "_NET_WM_NAME": b"My window",
            "WM_NAME": b"",
            "WM_CLIENT_MACHINE": b"localhost",
            "_NET_WM_PID": b"",
        }
        d = Mock(spec=windows._Display)
        d.read.side_effect = lambda xid, name: props[name]
        d.request_owner.return_value = None
        d.owner.side_effect = lambda cookie, values: windows._Display.owner(d, cookie, values)
        anonymous = {"xid": 123, "pid": None, "title": "My window", "app": "Example"}
        windows._validate(d, 123, anonymous)
        for change in ({"title": "Other title"}, {"app": "Other class"}, {"xid": 321}):
            with self.assertRaises(RuntimeError):
                windows._validate(d, 123, {**anonymous, **change})
        props["_NET_WM_PID"] = struct.pack("=I", os.getpid())
        self.assertEqual(d.owner(None, props), (os.getpid(), False))
        with self.assertRaises(RuntimeError):
            windows._validate(d, 123, anonymous)
        with self.assertRaises(RuntimeError):
            windows._validate(
                d, 123, {**anonymous, "pid": os.getpid(), "start": windows._proc(os.getpid())[1]}
            )


@unittest.skipUnless(os.environ.get("CTM_TEST_XVFB") == "1", "Requires private Xvfb session")
class WindowIntegration(unittest.TestCase):
    def setUp(self):
        from PyQt5.QtGui import QColor, QIcon, QPixmap
        from PyQt5.QtWidgets import QApplication, QWidget

        self.qt = QApplication.instance() or QApplication(["ctm-window-test"])
        self.qt.setQuitOnLastWindowClosed(False)
        self.widgets = []
        for label in ("CTM test α", "CTM test β"):
            widget = QWidget()
            widget.setWindowTitle(label)
            pixmap = QPixmap(32, 32)
            pixmap.fill(QColor("#336699"))
            widget.setWindowIcon(QIcon(pixmap))
            widget.resize(250, 180)
            widget.show()
            self.widgets.append(widget)
            self.addCleanup(widget.close)
        self.monitor = windows.WindowMonitor()
        self.addCleanup(self.monitor.close)
        self.ids = [int(w.winId()) for w in self.widgets]
        self.until(lambda: all(x in self.rows() for x in self.ids))

    def rows(self):
        return {r["xid"]: r for r in self.monitor.sample()}

    def test_terminal_without_qt_or_icon_requests(self):
        # The fixture creates real Qt windows. Observe one from a separate
        # Python process with site-packages disabled and reject any Qt import.
        script = """
import sys

class NoQt:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("PyQt"):
            raise AssertionError(fullname)

sys.meta_path.insert(0, NoQt())
import windows
request = windows._Display.request

def checked_request(self, xid, name, *args):
    assert name != "_NET_WM_ICON"
    return request(self, xid, name, *args)

windows._Display.request = checked_request
xid, pid = map(int, sys.argv[1:])
monitor = windows.WindowMonitor(icons=False)
try:
    for _ in range(2):
        rows = {row["xid"]: row for row in monitor.sample()}
        assert xid in rows, monitor.error
        row = rows[xid]
        assert row["pid"] == pid and row["verified"] and row["start"] is not None
        assert row["icon"] is None and not monitor._cache
        windows.validate_window(xid, row)
finally:
    monitor.close()
"""
        subprocess.run(
            [sys.executable, "-B", "-S", "-c", script, str(self.ids[0]), str(os.getpid())],
            cwd=Path(windows.__file__).resolve().parent,
            check=True,
            timeout=10,
        )

    def until(self, test, timeout=3):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.qt.processEvents()
            if test():
                return
            time.sleep(0.02)
        self.fail("Window manager did not complete the request.")

    def test_actions(self):
        one, two = self.ids
        first, second = self.widgets
        row = self.rows()[one]
        self.assertEqual(row["pid"], os.getpid())
        self.assertTrue(row["verified"])
        self.assertEqual(row["start"], windows._proc(os.getpid())[1])
        self.assertEqual(row["title"], "CTM test α")
        self.assertEqual(row["icon"].pixel(0, 0), 0xFF336699)
        self.assertEqual(row["status"], "Running")
        windows.window_action(one, "switch", expected=row)
        self.until(first.isActiveWindow)
        windows.window_action(two, "front")
        self.until(second.isActiveWindow)
        windows.window_action(one, "minimize")
        self.until(lambda: self.rows()[one]["minimized"])
        windows.window_action(one, "restore")
        self.until(lambda: not self.rows()[one]["minimized"])
        windows.window_action(one, "maximize")
        self.until(first.isMaximized)
        windows.arrange(self.ids, "vertical", expected=[row, self.rows()[two]])
        self.until(
            lambda: not first.isMaximized()
            and abs(first.frameGeometry().right() + 1 - second.frameGeometry().left()) <= 2
        )
        windows.arrange(self.ids, "horizontal")
        self.until(lambda: abs(first.frameGeometry().bottom() + 1 - second.frameGeometry().top()) <= 2)
        windows.arrange(self.ids, "cascade")
        self.until(lambda: first.x() < second.x() and first.y() < second.y())
        windows.window_action(one, "close", expected=row)
        self.until(lambda: not first.isVisible() and one not in self.rows())
        self.assertTrue(second.isVisible())
        with self.assertRaises(RuntimeError):
            windows.window_action(one, "close", expected=row)

    def test_stale_identity(self):
        one, two = self.ids
        rows = self.rows()
        row = rows[one]
        windows.validate_window(one, row)
        for changed in (
            {"pid": os.getpid() + 1},
            {"start": row["start"] + 1},
            {"start": None},
            {"xid": two},
            {"verified": False},
        ):
            with self.assertRaises(RuntimeError):
                windows.window_action(one, "close", expected={**row, **changed})
        with patch.object(windows, "_restore") as restore:
            with self.assertRaises(RuntimeError):
                windows.arrange(self.ids, "cascade", expected=[row, {**rows[two], "start": 0}])
            with self.assertRaises(RuntimeError):
                windows.arrange(self.ids, "cascade", expected=[row])
            restore.assert_not_called()
        self.qt.processEvents()
        self.assertTrue(self.widgets[0].isVisible())

    def test_declared_pid_is_not_authoritative(self):
        one = self.ids[0]
        # Change the synthetic widget's client-supplied hint on private Xvfb.
        subprocess.run(
            ["xprop", "-id", str(one), "-f", "_NET_WM_PID", "32c", "-set", "_NET_WM_PID", "1"], check=True
        )
        row = self.rows()[one]
        self.assertEqual(row["pid"], os.getpid())
        self.assertTrue(row["verified"])
        windows.validate_window(one, row)

    def test_ping(self):
        one, _ = self.ids
        self.assertIn(one, self.monitor._pending)
        self.until(lambda: self.rows()[one]["status"] == "Running" and one not in self.monitor._pending)
        self.monitor._next_probe.clear()
        self.rows()
        # Simulate five seconds without a GUI event loop.
        stamp, first, last = self.monitor._pending[one]
        self.monitor._pending[one] = stamp, first - 5, last - 5
        self.assertEqual(self.rows()[one]["status"], "Not Responding")
        self.until(lambda: self.rows()[one]["status"] == "Running")
