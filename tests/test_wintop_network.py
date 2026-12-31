"""Headless terminal checks for TCP process groups, adapters and temperatures."""

import curses
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from test_wintop import fixture

from wincanvas import length
from winlist import ADAPTERS, DISKS, GPU, NET, PERF, PROC
from wintop import Wintop, tab_index


def traffic(name, pid, rx, tx):
    start = pid + 1 if pid else None
    return {
        "name": name,
        "id": (pid, start) if pid else ("unattributed",),
        "pid": pid,
        "start": start,
        "user": "tester" if pid else None,
        "rx": rx,
        "tx": tx,
        "total": rx + tx if rx is not None and tx is not None else None,
        "tcp": 3,
        "listeners": 1,
        "members": 1 if pid else None,
        "udp": 2,
        "received": 8192,
        "sent": 1024,
    }


def click(app, label, width=80, height=24):
    canvas = app.draw(width, height)
    y = next(i for i, s in enumerate(canvas.lines()) if label in s)
    x = canvas.lines()[y].index(label)
    with patch("curses.getmouse", return_value=(0, x, y, 0, curses.BUTTON1_PRESSED)):
        app.mouse(canvas)


def scoped():
    s = fixture()
    s["net_apps"] = [
        traffic("Editor", 101, 1024, 512),
        traffic("Browser", 102, 2048, 4096),
        traffic("Unattributed", None, None, None),
    ]
    s["net_external"] = [traffic("Browser", 102, 0, 512)]
    s["net_warning"] = "Some owners unavailable"
    s["net"].append(dict(s["net"][0], name="lo", physical=False))
    return s


def sensor(name, temp, kind):
    return {"id": name, "kind": kind, "source": "hwmon", "name": name, "celsius": temp}


class NetworkViews(unittest.TestCase):
    def setUp(self):
        self.s = scoped()
        self.app = Wintop(tab_index("network"), ascii=True)
        self.app.apply(self.s)

    def test_initial_scope_legacy_and_cli(self):
        app = self.app
        self.assertEqual(app.view.page, NET)
        self.assertIsNone(app.view.item())
        for width, height in ((58, 16), (80, 24), (122, 40)):
            text = app.draw(width, height).lines()
            self.assertEqual(len(text), height)
            self.assertTrue(all(s.isascii() and length(s) <= width for s in text))
            if width >= 80:
                joined = "\n".join(text)
                for label in (
                    "All Applications",
                    "TCP Receive",
                    "TCP Send",
                    "TCP Total",
                    "UDP sockets",
                    "TCP data sockets",
                    "Some owners unavailable",
                ):
                    self.assertIn(label, joined)
        self.assertEqual([r["name"] for r in app.view.rows], ["Browser", "Editor", "Unattributed"])
        app.apply(fixture())
        self.assertIn("No application socket data", "\n".join(app.draw(80, 24).lines()))
        adapters = Wintop(tab_index("adapters"))
        adapters.apply(fixture())
        self.assertEqual(adapters.page, NET)
        self.assertEqual(adapters.view.page, ADAPTERS)
        self.assertIn("ens3", "\n".join(adapters.draw(80, 24).lines()))
        adapters.keys("5")
        self.assertEqual(adapters.view.page, NET)

    def test_independent_choices_filters_and_history(self):
        app = self.app
        app.keys("down")
        self.assertEqual(app.view.item()["pid"], 102)
        click(app, "TCP Total/s")
        self.assertFalse(app.view.desc)
        self.assertEqual(app.view.pos, 1)
        self.assertEqual(app.view.rows[-1]["name"], "Unattributed")
        app.keys("/")
        for key in "pid:102":
            app.keys(key)
        app.keys("enter")
        app.view.columns.remove("listeners")
        click(app, "Adapters")
        self.assertEqual(app.view.page, ADAPTERS)
        self.assertEqual(app.view.query, "")
        self.assertEqual(len(app.view.rows), 1)
        click(app, "Show virtual")
        self.assertEqual(len(app.view.rows), 2)
        app.view.sort("rx")
        app.view.choose(1)
        app.apply(self.s)
        click(app, "Applications")
        self.assertEqual(app.view.query, "pid:102")
        self.assertNotIn("listeners", app.view.columns)
        self.assertEqual(app.view.key, "total")
        self.assertFalse(app.view.desc)
        self.assertEqual(app.view.item()["pid"], 102)
        self.assertIn("4.0 KB/s", " ".join(app.draw(80, 24).lines()))
        click(app, "Include local")
        self.assertEqual(app.view.item()["tx"], 512)
        key = app.view.cursor
        self.assertEqual(list(app.plots.history["net_apps", key]), [(2048, 4096, 6144)] * 2)
        self.assertEqual(list(app.plots.history["net_external", key]), [(0, 512, 512)] * 2)
        app.keys("l")
        app.keys("n")
        self.assertEqual(app.view.key, "rx")
        self.assertEqual(app.view.item()["name"], "lo")
        app.keys("n")
        self.assertEqual(app.view.item()["pid"], 102)

    def test_process_navigation_reuse_and_unknown(self):
        app = self.app
        app.keys("down")
        app.properties = Mock()
        app.keys("enter")
        app.properties.assert_called_once_with(self.s["index"][102])
        app.keys("j")
        self.assertEqual(app.page, PROC)
        self.assertEqual(app.view.item()["pid"], 102)
        app.keys("5")
        app.keys("f9")
        self.s["index"][102]["start"] += 1
        app.keys("enter")
        self.assertEqual(app.page, NET)
        self.assertIn("reused", app.notice)
        app.keys("end")
        app.keys("j")
        self.assertIn("No verified owner", app.notice)
        app.keys("enter")
        app.properties.assert_called_once()
        app.inspect = Mock()
        app.keys("r")
        self.assertEqual(app.inspect.call_args.args[1][0], "Connections")

    def test_missing_rates_stay_missing(self):
        self.s["net_apps"] = [traffic("Sockets", 101, None, None)]
        self.app.apply(self.s)
        self.assertEqual(self.app.plots.history["net_apps", None][-1], (None, None, None))
        self.assertNotIn("0 B/s", "\n".join(self.app.draw(80, 24).lines()[:14]))
        self.app.keys("down")
        self.app.keys("l")
        self.assertIsNone(self.app.view.item())


class Temperatures(unittest.TestCase):
    def setUp(self):
        self.s = fixture()
        self.s["temperatures"] = [
            sensor("CPU Tctl", 60, "cpu"),
            sensor("GPU 0", 32, "gpu"),
            sensor("Drive", 86, "drive"),
        ]
        self.s["gpus"][0]["temp"] = 32
        self.s["disks"][0]["temp"] = 86
        self.s["disks"].append(dict(self.s["disks"][0], name="sdb", temp=None))
        self.app = Wintop(PERF)
        self.app.apply(self.s)

    def colored(self, canvas, style):
        return "".join(
            c
            for chars, attrs in zip(canvas.chars, canvas.attrs)
            for c, s in zip(chars, attrs)
            if s == style
        )

    def test_numeric_color_only(self):
        app = self.app
        c = app.draw(80, 24)
        self.assertEqual(self.colored(c, "warm"), "60")
        self.assertEqual(self.colored(c, "cool"), "32")
        click(app, "Temperatures")
        c = app.draw(80, 24)
        self.assertEqual(self.colored(c, "warm_paper"), "60.0")
        self.assertEqual(self.colored(c, "cool_paper"), "32.0")
        self.assertEqual(self.colored(c, "hot_paper"), "86.0")
        self.assertIn("CPU Tctl", "\n".join(c.lines()))
        app.keys("esc")
        app.tab(GPU)
        self.assertEqual(self.colored(app.draw(80, 24), "cool"), "32")
        app.tab(DISKS)
        c = app.draw(80, 24)
        self.assertEqual(self.colored(c, "hot"), "86")
        self.assertEqual(self.colored(c, "hot_selected"), "86")
        self.assertIn("Temp", c.lines()[13])
        self.assertIn("IOPS", c.lines()[13])
        app.keys("down")
        self.assertEqual(self.colored(app.draw(122, 40), "hot_paper"), "86.0")
        self.assertEqual(self.colored(app.draw(122, 40), "hot"), "")

    def test_missing_data_and_ascii(self):
        app = Wintop(PERF, ascii=True)
        app.apply(self.s)
        app.keys("h")
        text = "\n".join(app.draw(80, 24).lines())
        self.assertTrue(text.isascii())
        self.assertIn("32.0C", text)
        app.keys("esc")
        self.s.pop("temperatures")
        self.s["disks"][0].pop("temp")
        self.s["gpus"][0]["temp"] = None
        app.apply(self.s)
        for page in (PERF, GPU, DISKS):
            app.tab(page)
            c = app.draw(80, 24)
            text = "\n".join(c.lines())
            self.assertNotIn("Temp", text)
            self.assertNotRegex(c.lines()[3], r"(?:^|\s)-\s*C(?:\s|$)")
            self.assertFalse(
                any(s.startswith(("warm", "hot", "cool")) for row in c.attrs for s in row)
            )
        self.assertNotIn("temp", app.view.available)


if __name__ == "__main__":
    unittest.main()
