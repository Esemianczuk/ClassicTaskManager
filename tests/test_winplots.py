"""Graph geometry and telemetry tests. No curses setup or live host required."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from winplots import Plots


class StrictCanvas:
    """Fail on out-of-panel writes before the real terminal could clip them."""

    def __init__(self, w, h, ascii_only):
        self.rect = (7, 4, w, h)
        self.ascii_only = ascii_only
        self.writes = []

    def check(self, x, y, w, h, text):
        left, top, width, height = self.rect
        if not (left <= x < x + w <= left + width and top <= y < y + h <= top + height):
            raise AssertionError((self.rect, x, y, w, h, text))
        if not text.isprintable() or (self.ascii_only and not text.isascii()):
            raise AssertionError(repr(text))

    def box(self, x, y, w, h, title=""):
        self.check(x, y, w, h, title)
        if len(title) > w - 5:
            raise AssertionError((w, title))
        self.writes.append(("box", title))

    def text(self, x, y, s, style="face"):
        self.check(x, y, len(s), 1, s)
        self.writes.append((style, s))

    def fill(self, x, y, w, h, char=" ", style="face"):
        self.check(x, y, w, h, char)

    def strings(self, style=None):
        return [value for key, value in self.writes if not style or key == style]


def sample():
    gb = 1024**3
    return {
        "cpu": [(72.1, 12)] + [(i + 10, 5) for i in range(64)],
        "cpu_ids": list(range(64)),
        "ghz": [4.25] * 64,
        "cpu_model": "Example CPU",
        "uptime": 7200,
        "handles": 130,
        "mem": {"InUse": 36 * gb, "MemTotal": 128 * gb, "MemAvailable": 92 * gb},
        "disks": [
            {
                "name": "sda",
                "model": "Example SSD",
                "type": "SSD",
                "capacity": 2 * 1024 * gb,
                "busy": 100,
                "read_rate": gb / 8,
                "write_rate": gb / 16,
                "iops": 420,
                "inflight": 1,
            }
        ],
        "net": [
            {
                "name": "ens3",
                "status": "Connected",
                "speed": 1000,
                "rx": gb / 16,
                "tx": 1024,
                "usage": 54,
                "received": gb,
                "sent": 530,
                "errors": 0,
                "drops": 0,
            }
        ],
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 4090",
                "uuid": "private-id",
                "total": 24 * gb,
                "used": 3 * gb,
                "gpu": 77,
                "memory": 25,
                "encoder": 100,
                "decoder": 100,
                "core_clock": 2300,
                "temp": 64,
                "watts": 240,
                "limit": 450,
                "fan": 33,
                "pstate": 2,
            }
        ],
        "processes": [{"threads": 13}],
    }


class PlotTests(unittest.TestCase):
    def test_bounds_and_ascii(self):
        for ascii_only in (False, True):
            p = Plots(ascii=ascii_only)
            s = sample()
            s["cpu_model"] = "CPU\x1b[2J\n\t日本"
            s["gpus"][0]["name"] += " \u200b"
            for _ in range(7):
                p.sample(s)
            for w, h in (
                (0, 0),
                (1, 1),
                (4, 2),
                (20, 7),
                (44, 9),
                (62, 11),
                (76, 13),
                (80, 18),
                (92, 23),
                (111, 28),
                (130, 32),
                (190, 54),
            ):
                c = StrictCanvas(w, h, ascii_only)
                p.performance(c, *c.rect, per_core=True, kernel=True)
                p.performance(c, *c.rect)
                for fn in (p.graphics, p.drives, p.network):
                    for height in (1, 4, 6, min(h, 21)):
                        c = StrictCanvas(w, height, ascii_only)
                        fn(c, *c.rect)

    def test_all_cores_and_clocks(self):
        p = Plots()
        p.sample(sample())
        for w, h in ((76, 13), (86, 19), (120, 29), (190, 54)):
            c = StrictCanvas(w, h, False)
            p.performance(c, *c.rect, per_core=True, kernel=True)
            # Exactly one real sample in each of the 64 plots plus RAM.
            glyphs = [s for s in c.strings("graph") if "\u2800" <= s[0] <= "\u28ff"]
            self.assertEqual(len(glyphs), 65)
            if h >= 29:
                self.assertEqual(c.strings("white"), [f"{i:02}" for i in range(64)])
                self.assertEqual(len(c.strings("cyan")), 64)
                self.assertGreaterEqual(len(c.strings("red")), 64)
            self.assertIn("4.25 GHz", " ".join(c.strings()))

    def test_panels_display_correct_values(self):
        p = Plots()
        p.sample(sample())
        for fn, expected in (
            (p.graphics, ["RTX 4090", "3.0 GB / 24.0 GB", "Enc 100%", "Dec 100%", "77%"]),
            (p.network, ["ens3", "Connected", "Receive 64.0 MB/s", "Send 1.0 KB/s"]),
            (p.drives, ["sda", "Example SSD", "Read 128 MB/s", "Active 100%", "IOPS"]),
        ):
            c = StrictCanvas(76, 6, False)
            fn(c, *c.rect)
            text = " ".join(c.strings())
            for word in expected:
                self.assertIn(word, text)
            self.assertNotIn("private-id", text)

    def test_hotplug_gaps_and_no_synthetic_history(self):
        p = Plots()
        s = sample()
        s["cpu_ids"] = [4, 12]
        s["cpu"] = [(43, 3), (28, 4), (61, 7)]
        p.sample(s)
        s["cpu_ids"] = [12, 16]
        s["cpu"] = [(None, None), (None, None), (15, 3)]
        p.sample(s)
        self.assertNotIn(("core", 4), p.history)
        self.assertEqual(list(p.history["core", 12]), [(61, 7), (None, None)])
        self.assertEqual(list(p.history["core", 16]), [(15, 3)])
        old = p.disks["sda"][1]
        s["disks"][0]["model"] = "Replacement"
        s["net"] = []
        p.sample(s)
        self.assertNotIn(old, p.history)
        self.assertNotIn(("net", "ens3"), p.history)
        for _ in range(500):
            p.sample(s)
        before = {k: list(v) for k, v in p.history.items()}
        c = StrictCanvas(101, 20, False)
        p.performance(c, *c.rect)
        p.graphics(c, *c.rect)
        p.drives(c, *c.rect, selected_name="missing")
        self.assertTrue(all(len(hist) <= 192 for hist in p.history.values()))
        self.assertEqual(before, {k: list(v) for k, v in p.history.items()})
        self.assertIn("No counters", " ".join(c.strings()))

    def test_no_data(self):
        p = Plots()
        c = StrictCanvas(76, 13, False)
        p.performance(c, *c.rect)
        p.sample({"gpu_error": "Driver unavailable"})
        p.graphics(c, *c.rect)
        p.drives(c, *c.rect)
        p.network(c, *c.rect)
        self.assertIn("Driver unavailable", c.strings())


if __name__ == "__main__":
    unittest.main()
