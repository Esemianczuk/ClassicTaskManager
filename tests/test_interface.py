"""UI regression tests. Run with xvfb-run -a and CTM_TEST_UI=1."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actions
import processes
import sampling
import tables
import taskmgr
from PyQt5.QtCore import Qt, QTimer, QSettings
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton


class DataTests(unittest.TestCase):
    def test_pinned_helper(self):
        helper = Path(processes.__file__)
        self.assertEqual(hashlib.sha256(helper.read_bytes()).hexdigest(), actions.HELPER_HASH)
        with tempfile.TemporaryDirectory() as work:
            changed = Path(work) / "copy.py"
            changed.write_bytes(helper.read_bytes() + b"\n")
            for path, error in [(helper, "Invalid PID"), (changed, "helper changed")]:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        "-B",
                        "-c",
                        actions.PINNED_LAUNCHER,
                        str(path),
                        "--control",
                        "0",
                        "0",
                        "kill",
                        "null",
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)

    def test_gpu_merge(self):
        procs = [dict(pid=18), dict(pid=22)]
        devs = [
            dict(index=2, processes={18: dict(type="G", used=120, gpu=7)}),
            dict(index=3, processes={18: dict(type="C", used=230, gpu=73)}),
        ]
        index = sampling.associate(procs, devs)
        self.assertEqual(index[18]["vram"], 350)
        self.assertEqual(index[18]["gpu"], 73)
        self.assertNotIn("gpu", index[22])

    def test_clocks_match_cpu_ids_and_fallback(self):
        from system_info import cpu_frequencies, cpu_delta

        def read(path):
            if path == "/proc/cpuinfo":
                return "processor : 2\ncpu MHz : 2710.500\nprocessor : 7\ncpu MHz : 3400.00"
            if "/cpu7/" in path:
                return "4832500"
            return ""

        with patch("system_info.read", side_effect=read):
            self.assertEqual(cpu_frequencies([7, 2, 12]), [4.8325, 2.7105, None])
        self.assertEqual(cpu_delta(None, (10, 4, 1)), (None, None))

    def test_hidden_arguments(self):
        text = tables.fmt("test --token secretvalue --size 2", "command")
        self.assertNotIn("secretvalue", text)
        self.assertIn("--size 2", text)


@unittest.skipUnless(os.environ.get("CTM_TEST_UI") == "1", "Run on a private display")
class InterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = taskmgr.start_app()
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = QSettings(str(Path(tmp.name) / "settings.ini"), QSettings.IniFormat)
        self.w = taskmgr.TaskManager(self.settings)
        self.w.show()
        self.addCleanup(self.w.close)
        self.until(lambda: self.w.snapshot)

    def until(self, check):
        end = time.monotonic() + 6
        while not check():
            self.assertLess(time.monotonic(), end)
            QTest.qWait(30)

    def test_pages_and_pausing(self):
        w = self.w
        self.assertEqual(w.tabs.count(), 8)
        w.set_speed(0)
        self.assertFalse(w.timer.isActive())
        prior = w.snapshot
        QTest.qWait(1050)
        self.assertIs(w.snapshot, prior)
        w.poll(True)
        self.until(lambda: w.snapshot is not prior)
        w.toggle_kernel(True)
        w.toggle_cores(True)
        self.assertEqual(len(w.perf.history.charts), len(w.snapshot["cpu"]) - 1)
        self.assertTrue(w.perf.history.kernel)
        size = w.size()
        w.toggle_compact()
        self.assertFalse(w.caption.isVisible())
        w.resize(320, 260)
        w.toggle_compact()
        self.assertTrue(w.caption.isVisible())
        self.assertEqual(w.size(), size)
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            QTest.qWait(50)
            self.assertFalse(w.grab().isNull())
        w.go_process(os.getpid())
        self.assertEqual(w.proc.item()["pid"], os.getpid())
        w.search.setText("pid:" + str(os.getpid()))
        self.assertEqual(len(w.proc.data_model.rows), 1)
        for open_panel in (
            lambda: w.properties(w.proc.item()),
            lambda: w.family(w.proc.item()),
            w.resources,
        ):
            open_panel()
            panel = next(iter(w.panels))
            QTest.qWait(90)
            self.assertTrue(panel.isVisible())
            panel.close()
            self.assertFalse(w.panels)

    def test_cpu_popup_and_live_speed(self):
        from PyQt5.QtGui import QContextMenuEvent

        w = self.w
        w.tabs.setCurrentWidget(w.perf)
        self.assertIn("GHz", w.perf.speed.text())
        self.assertEqual(len(w.snapshot["cpu_ids"]), len(w.snapshot["ghz"]))

        def invoke(widget, which):
            point = widget.rect().center()
            event = QContextMenuEvent(QContextMenuEvent.Mouse, point, widget.mapToGlobal(point))
            self.app.sendEvent(widget, event)
            self.until(w.cpu_popup.isVisible)
            action = w.cpu_popup.actions()[which]
            QTest.mouseClick(w.cpu_popup, Qt.LeftButton, pos=w.cpu_popup.actionGeometry(action).center())
            self.until(lambda: not w.cpu_popup.isVisible())

        invoke(w.perf.history.all, 1)
        self.assertTrue(w.perf.history.per_core)
        self.assertTrue(w.cpu_group.actions()[1].isChecked())
        self.assertTrue(all(c.isVisible() for c in w.perf.history.charts))
        self.assertIn("GHz", w.perf.history.charts[-1].toolTip())
        invoke(w.perf.history.charts[-1], 0)
        self.assertTrue(w.perf.history.all.isVisible())
        self.assertFalse(w.perf.history.per_core)
        invoke(w.perf.cpu, 1)
        self.assertTrue(w.perf.history.per_core)

    def test_application_header_sorts_numeric_fields(self):
        w = self.w
        w.set_speed(0)
        w.tabs.setCurrentWidget(w.app_page)
        t = w.apps
        rows = [
            dict(
                xid=n,
                pid=n,
                start=1,
                title=str(n),
                status="Running",
                cpu=n,
                rss=n * 2**29,
                gpu=n,
                vram=n * 2**27,
            )
            for n in (10, 2, 90)
        ]
        t.fill(rows)
        t.pick(lambda row: row["pid"] == 2)
        h = t.horizontalHeader()
        from PyQt5.QtCore import QPoint

        for column, field in enumerate(("cpu", "rss", "gpu", "vram"), 2):
            self.assertFalse(t.isColumnHidden(column))
            directions = []
            for _ in range(2):
                QTest.mouseClick(
                    h.viewport(), Qt.LeftButton, pos=QPoint(h.sectionViewportPosition(column) + 13, 10)
                )
                desc = h.sortIndicatorOrder() == Qt.DescendingOrder
                directions.append(desc)
                self.assertEqual(h.sortIndicatorSection(), column)
                values = [r[field] for r in t.data_model.rows]
                self.assertEqual(values, sorted(values, reverse=desc))
                self.assertEqual(t.item()["pid"], 2)
            self.assertNotEqual(*directions)

    def test_identity_and_safe_confirmations(self):
        w = self.w
        w.set_speed(0)
        w.tabs.setCurrentWidget(w.process_page)
        # Synthetic data never reaches real controls.
        row = dict(w.snapshot["index"][os.getpid()], pid=9999991, start=121, name="CTM test")
        w.proc.fill([row])
        w.proc.selectRow(0)
        w.proc.fill([dict(row, start=122)])
        self.assertIsNone(w.proc.item())
        w.proc.selectRow(0)
        w.proc.fill([dict(row, start=122, cpu=1)])
        self.assertEqual(w.proc.item()["start"], 122)
        calls = []
        with patch("processes.control", side_effect=lambda *args: calls.append(args) or []):

            def cancel():
                dlg = self.app.activeModalWidget()
                QTest.keyClick(dlg, Qt.Key_Return)

            QTimer.singleShot(100, cancel)
            w.end_proc.click()
            self.assertFalse(calls)
            self.assertEqual(w.active_jobs, 0)

            def confirm():
                dlg = self.app.activeModalWidget()
                for b in dlg.findChildren(QPushButton):
                    if b.text() == "End Process Tree":
                        b.click()
                        return
                dlg.reject()

            with patch("processes.tree", return_value=[(9999991, 122, "CTM test")]):
                QTimer.singleShot(100, confirm)
                QTest.keyClick(w.proc, Qt.Key_Delete, Qt.ShiftModifier)
                self.until(lambda: w.active_jobs == 0)
            self.assertEqual(calls, [(9999991, 122, "kill_tree", None)])


if __name__ == "__main__":
    unittest.main()
