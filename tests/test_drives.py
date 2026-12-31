"""Block counter calculations and optional private-display Qt checks."""

import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockinfo as drives

_FIRST = (10, 0, 200, 300, 40, 0, 100, 500, 7, 400, 4000)
_SECOND = (14, 0, 216, 330, 42, 0, 108, 530, 3, 1300, 6600)


def _disk(counts, sequence="1"):
    return ("sda", "Test Disk", "SSD", 10**12, sequence, counts)


def _samples(*snapshots):
    monitor = drives.DriveMonitor()
    with patch.object(drives, "_devices", side_effect=list(snapshots)), patch.object(
        drives.time, "monotonic", side_effect=range(0, 2 * len(snapshots), 2)
    ), patch.object(drives, "_pressure", return_value=7.62):
        return [monitor.sample() for _ in snapshots]


class DiskTests(unittest.TestCase):
    def test_kernel_counter_deltas(self):
        first, second = _samples([_disk(_FIRST)], [_disk(_SECOND)])
        self.assertIsNone(first[0]["busy"])
        self.assertIsNone(first[0]["read_rate"])
        row = second[0]
        self.assertEqual(row["inflight"], 3)
        self.assertEqual(row["read"], 216 * 512)
        self.assertEqual(row["write"], 108 * 512)
        self.assertEqual(row["read_rate"], 4096)
        self.assertEqual(row["write_rate"], 2048)
        self.assertEqual(row["reads"], 2)
        self.assertEqual(row["writes"], 1)
        self.assertEqual(row["iops"], 3)
        self.assertEqual(row["busy"], 45)
        self.assertEqual(row["queue"], 1.3)
        self.assertEqual(row["latency"], 10)
        self.assertEqual(row["read_ms"], 7.5)
        self.assertEqual(row["write_ms"], 15)

    def test_reset_idle_and_replacement(self):
        sequence = _samples(
            [_disk(_SECOND)],
            [_disk(_FIRST)],
            [_disk(_FIRST)],
            [_disk(_SECOND, "2")],
            [],
            [_disk(_SECOND, "2")],
        )
        for index in (0, 1, 3, 5):
            self.assertIsNone(sequence[index][0]["iops"])
            self.assertIsNone(sequence[index][0]["busy"])
        self.assertEqual(sequence[2][0]["iops"], 0)
        self.assertIsNone(sequence[2][0]["latency"])
        self.assertFalse(sequence[4])

    def test_pressure_is_some_avg10(self):
        payload = "full avg10=2.13 avg60=0.06 total=2000\nsome avg10=3.56 avg60=1.03 total=8800"
        with patch.object(drives, "_read", return_value=payload):
            self.assertEqual(drives._pressure(), 3.56)
        for payload in ("", "some avg10=bad", "some avg10=101", "full avg10=1.2"):
            with patch.object(drives, "_read", return_value=payload):
                self.assertIsNone(drives._pressure())

    def test_metadata_sources(self):
        # Whitelist sysfs file names, skip virtual disks and empty media.
        names = ["loop0", "md1", "dm-0", "sda", "nvme0n1", "sdb", "sdc"]
        root = Path("/sys/block")

        def metadata(path):
            name = path.relative_to(root).parts[0]
            data = {
                "size": "0" if name == "sdc" else "10000",
                "stat": " ".join(map(str, _FIRST)),
                "queue/rotational": "1" if name == "sda" else "0",
                "device/model": "Product Name   ",
                "dev": "",
                "diskseq": "55",
            }
            return data[str(path.relative_to(root / name))]

        with patch.object(Path, "iterdir", return_value=[root / n for n in names]), patch.object(
            Path, "is_dir", return_value=True
        ), patch.object(drives, "_read", side_effect=metadata), patch.object(drives, "_pressure"):
            rows = drives.DriveMonitor().sample()
        self.assertEqual(
            {r["name"]: r["type"] for r in rows}, {"sda": "HDD", "sdb": "SSD", "nvme0n1": "NVMe"}
        )
        for row in rows:
            self.assertEqual(row["model"], "Product Name")
            self.assertEqual(row["capacity"], 5120000)
            self.assertFalse(set(row) & {"serial", "uuid", "diskseq", "path"})

    def test_full_model_only_from_cache(self):
        disk = Path("/sys/block/sdb")
        payload = (
            b"E:ID_SERIAL=PRIVATE\nE:ID_MODEL_ENC=PRIVATE\nE:ID_FS_UUID=PRIVATE\n"
            b"E:ID_MODEL=Samsung_SSD_870_QVO_8TB\nE:ID_PATH=PRIVATE\n"
        )
        with patch.object(drives, "_read", side_effect=["Samsung SSD 870", "8:16"]), patch.object(
            Path, "open", autospec=True, return_value=io.BytesIO(payload)
        ) as opened:
            self.assertEqual(drives._model(disk), "Samsung SSD 870 QVO 8TB")
            opened.assert_called_once_with(Path("/run/udev/data/b8:16"), "rb")

    def test_kernel_model_fallback(self):
        disk = Path("/sys/block/sda")
        for contents in (
            b"E:ID_SERIAL=PRIVATE",
            b"E:ID_MODEL=Old_Disk",
            b"E:ID_MODEL=/mnt/private",
        ):
            with patch.object(drives, "_read", side_effect=["WD_BLACK", "8:0"]), patch.object(
                Path, "open", return_value=io.BytesIO(contents)
            ):
                self.assertEqual(drives._model(disk), "WD_BLACK")
        with patch.object(drives, "_read", side_effect=["Test", "8:0"]), patch.object(
            Path, "open", side_effect=PermissionError
        ):
            self.assertEqual(drives._model(disk), "Test")
        with patch.object(drives, "_read", side_effect=["Test", "../other"]), patch.object(
            Path, "open"
        ) as opened:
            self.assertEqual(drives._model(disk), "Test")
            opened.assert_not_called()


@unittest.skipUnless(os.environ.get("CTM_TEST_UI") == "1", "Run on a private display")
class DriveInterfaceTests(unittest.TestCase):
    def test_selection_rates_sort_and_hotplug(self):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QApplication

        import classic

        app = QApplication.instance() or QApplication([])
        classic.init_fonts()
        classic.apply_style()
        from drives import Drives

        monitor = Drives()
        monitor.resize(780, 475)
        monitor.show()
        sample = _samples([_disk(_FIRST)], [_disk(_SECOND)])[1][0]
        rows = [
            dict(sample, name=name, busy=10.0 * i, read_rate=i * 1000)
            for i, name in enumerate(("nvme0n1", "sda", "sdb", "sdc"))
        ]
        try:
            for _ in range(4):
                monitor.sample({"disks": rows, "io_pressure": 3.56})
            QTest.qWait(30)
            self.assertEqual(monitor.table.horizontalScrollBar().maximum(), 0)
            self.assertEqual(monitor.table.verticalScrollBar().maximum(), 0)
            self.assertTrue(monitor.table.pick(lambda r: r["name"] == "sdb"))
            self.assertEqual(monitor.current, "sdb")
            self.assertEqual(monitor.throughput.values[-1][0], 2000)
            self.assertIn("3.56%", monitor.pressure.text())
            monitor.table.horizontalHeader().setSortIndicator(4, Qt.DescendingOrder)
            self.assertEqual(monitor.table.data_model.rows[0]["name"], "sdc")
            self.assertEqual(monitor.current, "sdb")
            QTest.mouseClick(monitor.activity["sda"].plot, Qt.LeftButton)
            self.assertEqual(monitor.current, "sda")
            monitor.sample({"disks": rows[2:]})
            self.assertNotIn("sda", monitor.activity)
            self.assertEqual(monitor.current, "sdc")
            monitor.sample({"disks": []})
            self.assertIsNone(monitor.current)
            self.assertFalse(monitor.histories)
        finally:
            monitor.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
