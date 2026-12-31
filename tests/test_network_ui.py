"""Visual behavior checks for both Networking pages and optional sensor labels."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt5.QtCore import QSettings, Qt
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
import taskmgr
from networking import Networking
from charts import SensorPanel
from drives import _Activity
from tables import temperature_color


def row(pid, name, rate):
    return dict(
        id=(pid, 99),
        pid=pid,
        start=99,
        name=name,
        user="alice",
        rx=rate,
        tx=2,
        total=rate + 2,
        tcp=1,
        udp=0,
        listeners=0,
    )


@unittest.skipUnless(os.environ.get("CTM_TEST_UI") == "1", "requires private X server")
class NetworkUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or taskmgr.start_app()
        cls.app.setQuitOnLastWindowClosed(False)

    def test_nested_views_sort_selection_history_and_filter(self):
        n = Networking()
        self.addCleanup(n.close)
        n.resize(816, 460)
        n.show()
        self.assertEqual(n.tabs.tabText(0), "Applications")
        self.assertEqual(n.tabs.tabText(1), "Adapters")
        self.assertIs(n.table, n.apps.table)
        x, y = row(3, "One", 8), row(4, "Two", 110)
        snap = dict(net_apps=[x, y], net_external=[x], net=[])
        n.sample(snap)
        self.assertEqual(n.apps.chart.values[-1], (122, 4, 118))
        self.assertEqual(n.table.data_model.rows[0]["name"], "Two")
        n.table.selectRow(0)
        self.assertEqual(n.apps.chart.values[-1], (112, 2, 110))
        n.apps.local.setChecked(False)
        self.assertEqual(n.apps.chart.values[-1], (10, 2, 8))
        self.assertIsNone(n.table.item())
        self.assertFalse(n.apps.go.isEnabled())
        n.apps.local.setChecked(True)
        n.apps.search.setText("two")
        self.assertEqual(len(n.table.data_model.rows), 1)
        n.tabs.setCurrentIndex(1)
        self.assertIs(n.table, n.adapters.table)
        n.tabs.setCurrentIndex(0)
        self.assertEqual(n.apps.search.text(), "two")
        n.apps.clear()
        self.assertEqual(len(n.table.data_model.rows), 2)
        n.table.selectRow(0)
        n.sample(dict(net_apps=[dict(y, start=100, id=(4, 100))], net=[]))
        self.assertIsNone(n.table.item())
        self.assertFalse(n.apps.go.isEnabled())

    def test_real_page_actions_and_temperatures(self):
        with tempfile.TemporaryDirectory() as temp:
            w = taskmgr.TaskManager(QSettings(temp + "/tmp.ini", QSettings.IniFormat))
            try:
                w.show()
                for _ in range(200):
                    if w.snapshot:
                        break
                    QTest.qWait(25)
                self.assertTrue(w.snapshot)
                w.set_speed(0)
                w.tabs.setCurrentWidget(w.net)
                w.find()
                self.assertIs(w.focusWidget(), w.net.apps.search)
                me = w.snapshot["index"][os.getpid()]
                r = dict(row(me["pid"], "client", 40), start=me["start"], id=(me["pid"], me["start"]))
                w.net.sample(dict(net=[], net_apps=[r]))
                w.net.apps.table.selectRow(0)
                w.net.apps.go.click()
                self.assertIs(w.tabs.currentWidget(), w.process_page)
                self.assertEqual(w.proc.item()["pid"], me["pid"])
                w.tabs.setCurrentWidget(w.net)
                w.net.tabs.setCurrentIndex(1)
                self.assertIs(w.current_table(), w.net.adapters.table)
                w.net.tabs.setCurrentIndex(0)
                w.net.apps.connections.click()
                panel = next(iter(w.panels))
                self.assertEqual(panel.tabs.currentIndex(), 1)
                panel.close()
                w.receive(dict(w.snapshot, temperatures=[]))
                self.assertFalse(w.sensors_action.isVisible())
                self.assertTrue(w.perf.thermal_strip.isHidden())
                readings = [dict(name="CPU Tctl", kind="cpu", source="k10temp", id="1", celsius=42)]
                w.receive(dict(w.snapshot, temperatures=[dict(readings[0], celsius=38)]))
                w.receive(dict(w.snapshot, temperatures=readings))
                self.assertTrue(w.sensors_action.isVisible())
                self.assertIn(temperature_color(42), w.perf.temperatures.text())
                w.show_sensors()
                panel = next(p for p in w.panels if isinstance(p, SensorPanel))
                self.assertEqual(list(panel.chart.values), [(38,), (42,)])
                panel.refresh(dict(temperatures=[dict(readings[0], celsius=82)]))
                self.assertEqual(panel.table.item()["low"], 42)
                self.assertEqual(panel.table.item()["high"], 82)
                self.assertEqual(
                    panel.table.model().index(0, 1).data(Qt.ForegroundRole).name(), temperature_color(82)
                )
                panel.close()
            finally:
                w.close()

    def test_drives_and_colors(self):
        a = _Activity("sda")
        self.addCleanup(a.close)
        a.sample(dict(busy=3, temp=30))
        self.assertIn(temperature_color(30), a.temp.text())
        self.assertEqual(len({temperature_color(t) for t in (30, 65, 85)}), 3)
        a.sample(dict(busy=2))
        self.assertTrue(a.temp.isHidden())
        self.assertFalse(a.temp.text())
