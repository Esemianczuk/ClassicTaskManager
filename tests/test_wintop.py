"""Exercise the same keyboard, mouse and modal paths as the live curses loop."""

import curses
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here.parent), str(here)]
from test_winplots import sample
from wintop import Wintop
from winlist import PROC, PERF, DISKS, GPU
from wincanvas import length


def fixture():
    s = sample()
    s.update(window_error="", gpu_error="", users=[], services=[], windows=[])
    s["net"][0]["physical"] = True
    s["gpus"][0]["processes"] = {}
    s["processes"] = [
        dict(name="demo", pid=n, start=n + 1, user="demo", uid=1000, kernel=False, cpu=x, threads=2)
        for n, x in ((101, 40), (102, 18), (103, 65))
    ]
    s["index"] = {r["pid"]: r for r in s["processes"]}
    return s


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.ui = Wintop()
        self.s = fixture()
        self.ui.apply(self.s)

    def click(self, x, y, right=False):
        state = curses.BUTTON3_PRESSED if right else curses.BUTTON1_PRESSED
        with patch("curses.getmouse", return_value=(0, x, y, 0, state)):
            self.ui.mouse(self.ui.draw(122, 40))

    def test_cpu_menu_and_double_click(self):
        u = self.ui
        u.keys("4")
        self.assertEqual(u.page, PERF)
        self.click(30, 8, True)
        self.assertIn("One Graph Per Logical CPU", "\n".join(u.draw(122, 40).lines()))
        u.keys("down")
        u.keys("enter")
        self.assertTrue(u.options["per_core"])
        self.click(30, 8)
        self.click(30, 8)
        self.assertTrue(u.compact)
        self.assertIn("Restore", u.draw(122, 40).lines()[-1])
        u.keys("esc")
        self.assertFalse(u.compact)
        u.keys("7")
        self.click(30, 8, True)
        self.assertEqual(u.popup["title"], "Select GPU")
        self.assertEqual(len(u.popup["items"]), 1)
        self.assertIn("RTX 4090", u.popup["items"][0][0])

    def test_sort_select_and_reuse(self):
        u = self.ui
        self.assertIsNone(u.view.cursor)
        u.keys("down")
        self.assertEqual(u.view.item()["pid"], 103)
        u.keys("s")
        u.keys("enter")
        self.assertEqual(u.view.item()["pid"], 103)
        self.assertEqual(u.view.pos, 2)
        self.s["index"][103]["start"] += 1
        u.apply(self.s)
        self.assertIsNone(u.view.item())
        u.keys("delete")
        self.assertIsNone(u.popup)

    def test_filter_editor_and_clear(self):
        u = self.ui
        u.keys("/")
        for key in ["p", "i", "d", ":", "1", "2", "2", "left", "backspace", "0", "enter"]:
            u.keys(key)
        self.assertEqual(u.view.query, "pid:102")
        self.assertEqual(u.view.item()["pid"], 102)
        u.keys("esc")
        self.assertEqual(len(u.view.rows), 3)

    def test_confirmation_opens_on_cancel_and_blocks_underlying_clicks(self):
        u = self.ui
        submitted = Mock()
        u.ask("End Process", ["Confirm ending a process?"], submitted, "End Process")
        self.click(50, 2)
        self.assertEqual(u.page, PROC)
        u.keys("enter")
        submitted.assert_not_called()
        u.ask("End Process", ["Confirm ending a process?"], submitted, "End Process")
        u.keys("left")
        u.keys("enter")
        submitted.assert_called_once_with()

    def test_checklist_apply_and_cancel(self):
        u = self.ui
        original = u.view.columns[:]
        u.keys("f8")
        u.keys(" ")
        u.keys("esc")
        self.assertEqual(u.view.columns, original)
        u.keys("f8")
        u.keys(" ")
        u.keys("enter")
        self.assertEqual(u.view.columns, original[1:])
        apply = Mock()
        u.checklist("Affinity", [(f"CPU {i}", i) for i in range(64)], [0], apply, grid=True)
        u.draw(80, 24)
        u.keys("right")
        u.keys(" ")
        u.keys("enter")
        apply.assert_called_once_with([0, 1])

    def test_no_clipping_at_terminal_sizes(self):
        for basic in (True, False):
            u = Wintop(ascii=basic)
            u.apply(self.s)
            for width, height in [(58, 16), (80, 24), (122, 40)]:
                for page in range(8):
                    u.tab(page)
                    self.check_frame(u, width, height)
                    u.keys("v")
                    self.check_frame(u, width, height)
                    u.keys("esc")
                    if page in (PERF, GPU, DISKS):
                        u.keys("z")
                        self.check_frame(u, width, height)
                        u.keys("z")

    def check_frame(self, u, width, height):
        lines = u.draw(width, height).lines()
        self.assertEqual(len(lines), height)
        self.assertTrue(all(length(line) <= width for line in lines))
        if u.ascii:
            self.assertTrue("".join(lines).isascii())


if __name__ == "__main__":
    unittest.main()
