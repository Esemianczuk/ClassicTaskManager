"""Run from the application directory with python3 -m unittest discover -s tests."""

import ctypes
import csv
import shutil
import subprocess
import unittest
from unittest import mock

import gpu


class GpuTests(unittest.TestCase):
    def test_no_driver(self):
        monitor = gpu.GpuMonitor()
        with mock.patch("gpu.C.CDLL", side_effect=OSError("no GPU")) as load:
            self.assertEqual(monitor.sample(), [])
            self.assertIn("no GPU", monitor.error)
            self.assertEqual(monitor.sample(), [])
            load.assert_called_once()
        monitor.close()

    @mock.patch("gpu._name", return_value="sample")
    def test_contexts_and_latest_utilization(self, name):
        c = [gpu._Process(1, 1024), gpu._Process(2, 2**64 - 1)]
        g = [gpu._Process(1, 1024), gpu._Process(3, 0)]
        readings = [
            gpu._Usage(1, 52, 9, 0, 2**32 - 1, 3),
            gpu._Usage(1, 51, 2, 0, 1, 1),
            gpu._Usage(4, 48, 99, 0, 1, 1),
        ]
        rows = gpu._clients([("G", g), ("C", c)], readings)
        self.assertEqual(set(rows), {1, 2, 3})
        self.assertEqual(
            rows[1], dict(type="C+G", name="sample", used=1024, gpu=9, memory=0, encoder=None, decoder=3)
        )
        self.assertIsNone(rows[2]["used"])
        self.assertIsNone(rows[3]["gpu"])
        self.assertEqual(rows[3]["used"], 0)

    def test_list_grows_while_sampling(self):
        def query(data, length):
            count = ctypes.cast(length, ctypes.POINTER(ctypes.c_uint))
            if count[0] < 125:
                count[0] = 125
                return gpu._INSUFFICIENT_SIZE
            count[0] = 2
            data[1].pid = 321
            return 0

        entries, status = gpu._read_array(gpu._Process, query)
        self.assertEqual(status, 0)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[1].pid, 321)

    @unittest.skipUnless(shutil.which("nvidia-smi"), "nvidia-smi unavailable")
    def test_live_inventory(self):
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=uuid,name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if result.returncode:
            self.skipTest("No running NVIDIA driver")
        devices = {
            uuid: (name, total)
            for uuid, name, total in csv.reader(result.stdout.splitlines(), skipinitialspace=True)
        }
        monitor = gpu.GpuMonitor()
        self.addCleanup(monitor.close)
        for _ in range(2):
            boards = monitor.sample()
            self.assertEqual({b["uuid"] for b in boards}, devices.keys(), monitor.error)
            for board in boards:
                name, total = devices[board["uuid"]]
                self.assertEqual(board["name"], name)
                if total.isdigit():
                    self.assertEqual(board["total"] // 2**20, int(total))
                for pid, row in board["processes"].items():
                    self.assertGreater(pid, 0)
                    self.assertIn(row["type"], ("C", "G", "C+G"))
                    if row["used"] is not None:
                        self.assertGreaterEqual(row["used"], 0)
                    for metric in ("gpu", "memory", "encoder", "decoder"):
                        self.assertTrue(row[metric] is None or row[metric] in range(101))


if __name__ == "__main__":
    unittest.main()
