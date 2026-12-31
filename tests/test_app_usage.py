"""Synthetic application ownership tests. No live windows or process actions."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_usage import summarize


def proc(pid, ppid=1, **values):
    return {
        "pid": pid,
        "ppid": ppid,
        "start": 10 * pid,
        "uid": 1000,
        "session": 5,
        "name": "example",
        "exe": "/opt/example",
        "cpu": 1.5,
        "rss": 2048,
        **values,
    }


def win(pid, **values):
    return {
        "pid": pid,
        "start": 10 * pid,
        "xid": pid + 500,
        "app": "Example",
        "verified": True,
        "title": "Example",
        **values,
    }


class UsageTests(unittest.TestCase):
    def test_multiple_windows_and_helpers(self):
        processes = [
            proc(12, 11, gpu=17, vram=2100),
            proc(10, gpu=3, vram=800),
            proc(11, 10, exe="/opt/helper"),
            proc(13, 12, cpu=3.5),
        ]
        windows = [win(12), win(10), win(10, xid=900)]
        rows = summarize(windows, processes)
        self.assertEqual([r["xid"] for r in rows], [512, 510, 900])
        for x, row in enumerate(rows):
            self.assertIsNot(row, windows[x])
            for key in ("pid", "start", "verified", "xid"):
                self.assertEqual(row[key], windows[x][key])
            self.assertEqual((row["root_pid"], row["root_start"]), (10, 100))
            self.assertEqual(row["members"], 4)
            self.assertEqual((row["cpu"], row["rss"]), (8, 8192))
            self.assertEqual((row["gpu"], row["vram"]), (20, 2900))
            self.assertIn("3 windows", row["usage_tip"])
        self.assertNotIn("members", windows[0])
        self.assertNotIn("usage_tip", processes[0])

    def test_terminal_workloads_and_separate_graphical_children(self):
        processes = [
            proc(10, exe="/opt/terminal"),
            proc(11, 10, exe="/bin/shell", session=11),
            proc(12, 11, exe="/opt/build", session=11),
            proc(13, 11, exe="/opt/editor", session=11),
            proc(14, 13, exe="/opt/plugin", session=11, gpu=42, vram=36),
        ]
        terminal, editor = summarize(
            [win(10, app="Terminal"), win(13, app="Editor")], processes
        )
        self.assertEqual((terminal["members"], terminal["cpu"]), (3, 4.5))
        self.assertIsNone(terminal["gpu"])
        self.assertEqual(
            (editor["members"], editor["root_pid"], editor["gpu"]), (2, 13, 42)
        )

    def test_independent_launches_and_shared_runtimes(self):
        for change in (
            {"exe": "/other/example"},
            {"session": 9},
            {"uid": 1001},
            {"exe": None},
        ):
            rows = summarize([win(10), win(11)], [proc(10), proc(11, 10, **change)])
            self.assertEqual([r["root_pid"] for r in rows], [10, 11])
        rows = summarize(
            [win(10), win(11), win(12, app="DifferentApp")],
            [proc(10), proc(11), proc(12, 10)],
        )
        self.assertEqual([r["root_pid"] for r in rows], [10, 11, 12])
        self.assertTrue(all(r["members"] == 1 for r in rows))

    def test_pid_reuse_and_unverified_owners(self):
        windows = [
            win(10, verified=False),
            win(10, start=99),
            win(10, start=None),
            win(11),
            win(12),
            win(13),
        ]
        for row in summarize(
            windows, [proc(10), proc(11, state="Z"), proc(12, kernel=True)]
        ):
            self.assertEqual(row["members"], 0)
            self.assertTrue(row["usage_tip"])
            for key in ("root_pid", "root_start", "cpu", "rss", "gpu", "vram"):
                self.assertIsNone(row[key])
        # A child older than its putative parent cannot belong to that tree.
        rows = summarize([win(10)], [proc(10), proc(11, 10, start=99)])
        self.assertEqual(rows[0]["members"], 1)
        # An ambiguous sample cannot safely establish a window owner.
        rows = summarize([win(10)], [proc(10), proc(10, start=99)])
        self.assertEqual(rows[0]["members"], 0)

    def test_partial_and_unavailable_readings(self):
        rows = summarize(
            [win(10)],
            [
                proc(10, cpu=None, rss=0, gpu=0, vram=1024),
                proc(11, 10, cpu=3, rss=None, engine="G", vram=128),
            ],
        )
        row = rows[0]
        self.assertEqual(
            (row["cpu"], row["rss"], row["gpu"], row["vram"]), (3, 0, 0, 1152)
        )
        self.assertIn("Partial", row["usage_tip"])
        for key in ("cpu", "rss", "gpu", "vram"):
            self.assertIsNone(
                summarize([win(10)], [proc(10, cpu=None, rss=None)])[0][key]
            )

    def test_percentages_and_repeated_rows(self):
        sample = proc(10, cpu=60, rss=4, gpu=81, vram=1)
        result = summarize(
            [win(10)], [sample, sample, proc(11, 10, cpu=42, gpu=30, vram=1)]
        )[0]
        self.assertEqual(
            (result["members"], result["cpu"], result["gpu"]), (2, 100, 100)
        )
        self.assertEqual((result["rss"], result["vram"]), (2052, 2))

    def test_malformed_parent_cycle_and_deep_tree(self):
        loop = [proc(10, 11), proc(11, 10, start=100)]
        self.assertEqual(summarize([win(10)], loop)[0]["members"], 1)
        chain = [proc(pid, pid - 1) for pid in range(10, 2010)]
        self.assertEqual(summarize([win(10)], reversed(chain))[0]["members"], 2000)
