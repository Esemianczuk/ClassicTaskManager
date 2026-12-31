"""Terminal table and cell tests. Uses synthetic records, no desktop session."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wincanvas import Canvas, clean, fit, length
from winlist import (
    APPS,
    DISKS,
    GPU,
    NET,
    PROC,
    SVC,
    USERS,
    View,
    matches,
    records,
    value,
)


def row(i):
    return {
        "name": "example" + str(i),
        "pid": 4000000 + i,
        "xid": 123 + i,
        "start": 10 + i,
        "user": "person",
        "status": "Suspended",
        "title": "Sample document " + str(i),
        "cpu": 100.0,
        "gpu": 100.0,
        "encoder": 100.0,
        "decoder": 100.0,
        "memory": 100.0,
        "rss": 15 * 2**30,
        "vram": 2**30,
        "engine": "C+G",
        "device": "card 0",
        "model": "Example SSD",
        "capacity": 2**40,
        "type": "NVMe",
        "busy": 100.0,
        "read_rate": 2**30,
        "write_rate": 2**20,
        "iops": 87654,
        "queue": 0.75,
        "latency": 1.23,
    }


class LayoutTests(unittest.TestCase):
    def test_default_layouts_and_scrollbar(self):
        for width, height in [(80, 24), (122, 40)]:
            for page, keys in (
                (APPS, "title status cpu rss gpu vram"),
                (PROC, "name pid user cpu rss gpu vram status"),
                (GPU, "name pid engine gpu vram memory encoder decoder user"),
                (DISKS, "name model type capacity busy read_rate write_rate iops"),
            ):
                with self.subTest(width=width, page=page):
                    view = View(page)
                    rows = [row(i) for i in range(60)]
                    if page == APPS:
                        for item in rows:
                            item["status"] = "Not Responding"
                    view.update(rows, first=True)
                    table_width = width - 4
                    table_height = height - 11
                    c = Canvas(width, height)
                    c.fill(0, 0, width, height, "#")
                    view.draw(c, 2, 5, table_width, table_height)
                    fields = view.visible(table_width - 1)
                    expected = keys.split()
                    if page == DISKS and width > 100:
                        expected += ["queue", "latency"]
                    self.assertEqual([col[0] for col in fields], expected)
                    self.assertEqual(sum(col[-1] for col in fields), table_width - 1)
                    self.assertTrue(all(n >= 7 for k, t, kind, n in fields if kind == "pct"))
                    text = c.lines()[6]
                    self.assertTrue(text.startswith("##") and text.endswith("##"))
                    self.assertIn("100.0%", text)
                    self.assertNotIn("…", text)
                    if page == APPS:
                        self.assertIn("Not Responding", text)
                    self.assertEqual(c.at(2, 5), ("sort", expected[0]))
                    self.assertEqual(c.at(2, 6), ("row", 0))
                    self.assertEqual(c.at(width - 3, 5 + table_height - 1), ("row", len(rows) - 1))
                    view.choose(len(rows) - 1)
                    view.draw(c, 2, 5, table_width, table_height)
                    self.assertEqual(c.at(2, 5 + table_height - 1), ("row", len(rows) - 1))

    def test_tiny_and_horizontal(self):
        for page in (APPS, PROC, DISKS, GPU, NET, SVC, USERS):
            view = View(page)
            view.columns = list(view.available)
            for width in (0, 4, 11, 12, 24, 57, 77, 118, 180):
                view.left = 0
                fields = view.visible(width)
                self.assertEqual(sum(f[3] for f in fields), width)
                if width >= 57:
                    view.left = 10_000
                    keys = [f[0] for f in view.visible(width)]
                    self.assertEqual(keys, [view.columns[0], view.columns[-1]])
                    view.sort(keys[-1])
                    self.assertIn(keys[-1], [f[0] for f in view.visible(width)])

    def test_filtered_selection_and_refresh(self):
        a, b, c = row(1), row(2), row(3)
        view = View(PROC)
        view.update([a, b, c], first=True)
        view.choose(1)
        view.marked.add(view.cursor)
        view.update([b, c, a])
        self.assertIs(view.item(), b)
        view.sort("name")
        self.assertIs(view.item(), b)
        # A reused PID is a different task.
        replacement = dict(b, start=500)
        view.update([a, replacement, c])
        self.assertIsNone(view.item())
        self.assertFalse(view.marked)
        view.update([c, a, replacement])
        self.assertEqual(view.pos, -1)
        view.move(0)
        self.assertIsNone(view.item())
        view.move(1)
        self.assertIsNotNone(view.item())
        view.choose(-1)
        self.assertIsNone(view.item())
        view.query = "pid:" + str(c["pid"])
        view.update([a, b, c], first=True)
        self.assertIs(view.item(), c)
        view.update([c, dict(c)])
        self.assertIsNone(view.item())

    def test_sort_and_unknown_values(self):
        values = (11, 2, "105", None, float("nan"), "unknown")
        rows = [dict(row(i), cpu=v) for i, v in enumerate(values)]
        view = View(PROC)
        view.update(rows)
        self.assertEqual([r["cpu"] for r in view.rows[:3]], ["105", 11, 2])
        view.sort("cpu")
        self.assertEqual([r["cpu"] for r in view.rows[:3]], [2, 11, "105"])
        for r in view.rows[3:]:
            self.assertEqual(value(r, "cpu", "pct"), "—")
        self.assertEqual(value({"usage": 0}, "usage", "pct"), "0.0%")
        self.assertEqual(value({"queue": 0.75}, "queue", "number"), "0.75")
        self.assertEqual(value({"started": 10**30}, "started", "stamp"), "—")

    def test_gpu_device_change_and_interrupted_sample(self):
        base = row(1)
        pid = base["pid"]
        sample = {
            "index": {pid: base},
            "gpus": [
                {"uuid": "first", "processes": {pid: {"type": "G", "used": 0}}},
                {"uuid": "second", "processes": {pid: {"type": "C", "used": 2**30}}},
            ],
        }
        view = View(GPU)
        view.update(records(GPU, sample, {"device": 0}), first=True)
        self.assertEqual(view.item()["vram"], 0)
        self.assertIsNone(view.item()["gpu"])
        view.update(records(GPU, sample, {"device": 1}))
        self.assertIsNone(view.item())
        sample["index"] = {}
        orphan = records(GPU, sample, {"device": 0})[0]
        self.assertIsNone(orphan.get("start"))
        self.assertEqual(base["engine"], "C+G")


class TextTests(unittest.TestCase):
    def test_commands_and_control_codes(self):
        data = dict(
            row(2),
            title="doc\r\n\u2028\u202e\x1b[2J\x07\x9b!",
            command="tool --token NOT_FOR_OUTPUT --size 8",
        )
        self.assertFalse(matches(data, "not_for_output"))
        self.assertTrue(matches(data, "--size"))
        for ascii_only in (True, False):
            view = View(APPS)
            view.available["command"] = ("command", "Command Line", 123, "command")
            view.columns = ["title", "command"]
            view.update([data])
            c = Canvas(122, 4, ascii=ascii_only)
            view.draw(c, 0, 0, 122, 4)
            line = c.lines()[1]
            self.assertNotIn("NOT_FOR_OUTPUT", line)
            self.assertIn("hidden", line)
            self.assertTrue(line.isprintable())
            self.assertNotIn("\u202e", line)
            if ascii_only:
                self.assertTrue(all(s.isascii() for s in c.lines()))

    def test_cell_widths_and_overlays(self):
        self.assertEqual(fit("hello", 0), "")
        self.assertEqual(fit("hello", -1), "")
        self.assertEqual(clean("cafe\u0301"), "café")
        self.assertEqual(length(fit("測試AB", 5)), 5)
        c = Canvas(7, 2)
        c.text(0, 0, "A界B")
        c.text(1, 1, "測試")
        c.text(2, 0, "X")
        c.fill(1, 1, 1, 1, "Y")
        self.assertEqual(c.lines(), ["A XB", " Y 試"])
        c.text(-1, 0, "界Z")
        c.text(6, 0, "界")
        self.assertEqual(length("".join(c.chars[0])), 7)
        c.hit(-1, -1, 20, 20, "overlay")
        self.assertIsNone(c.at(7, 1))
        self.assertEqual(c.at(0, 0), "overlay")

    def test_ascii_paint_is_printable(self):
        c = Canvas(80, 24, ascii=True)
        c.text(0, 0, "\x1b]52;c;example\x07\n\r\x00\u2029磁盤")
        c.box(1, 2, 63, 5, "Test ▲ ▼ …")
        view = View(PROC)
        view.update([row(i) for i in range(40)], first=True)
        view.draw(c, 2, 8, 76, 15)

        class Terminal:
            def addstr(self, y, x, s, style):
                if not s.isascii() or not s.isprintable() or x + len(s) > 80:
                    raise AssertionError(repr(s))

            def noutrefresh(self):
                pass

        with patch("wincanvas.curses.doupdate"):
            c.paint(Terminal(), {})


if __name__ == "__main__":
    unittest.main()
