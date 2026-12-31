"""Temperature sources are synthetic sysfs and D-Bus fixtures only."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import temperatures as temp


class SensorTests(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value))
        return path

    def link(self, name, target):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        (self.root / target).mkdir(parents=True, exist_ok=True)
        path.symlink_to(self.root / target)
        return path

    def chip(self, number, driver, *channels, device=None):
        path = Path(f"class/hwmon/hwmon{number}")
        self.write(path / "name", driver)
        if device:
            self.link(path / "device", device)
        for i, (label, value) in enumerate(channels, 1):
            self.write(path / f"temp{i}_input", value)
            if label:
                self.write(path / f"temp{i}_label", label)
        return path

    def block(self, name, device, dev="8:0"):
        path = Path("block") / name
        self.link(path / "device", device)
        self.write(path / "dev", dev)
        self.write(path / "diskseq", "4")
        return path

    def test_real_labels_and_primary_readings(self):
        self.chip(0, "k10temp", ("Tctl", 47375), ("Tccd1", 56000), ("Tccd2", 42900))
        self.chip(1, "eno1", ("PHY Temperature", 44000), ("MAC Temperature", 46000))
        self.chip(2, "nct6775", ("Northbridge", 42000), ("DIMM A1", 37250))
        self.chip(3, "spd5118", (None, 39250), device="devices/2-0050")
        monitor = temp.Temperatures(self.root)
        gpus = [{"name": "Test GPU", "index": 0, "temp": 32}]
        rows = monitor.sample(gpus)
        self.assertEqual(len(rows), 9)
        by_name = {row["name"]: row for row in rows}
        self.assertEqual(by_name["CPU Tctl"]["celsius"], 47.375)
        self.assertEqual(by_name["CPU Tccd1"]["kind"], "cpu")
        self.assertEqual(by_name["eno1 PHY"]["kind"], "network")
        self.assertEqual(by_name["eno1 MAC"]["celsius"], 46)
        self.assertEqual(by_name["Northbridge"]["kind"], "board")
        self.assertEqual(by_name["DIMM A1"]["kind"], "memory")
        self.assertEqual(by_name["spd5118 2-0050"]["kind"], "memory")
        self.assertEqual(temp.highlights(rows), [by_name["CPU Tctl"], by_name["GPU 0"]])
        self.assertIs(temp.highlights(rows)[0], by_name["CPU Tctl"])
        self.assertEqual(temp.summary(rows), "CPU 47°C   GPU 32°C")
        self.assertEqual(temp.summary(rows, ascii=True), "CPU 47C   GPU 32C")
        self.assertEqual([r["id"] for r in rows], [r["id"] for r in monitor.sample(gpus)])
        self.assertEqual(len({r["id"] for r in rows}), len(rows))

    def test_display_bands(self):
        values = (42, 59.99, 60, 79.9, 80, 100)
        self.assertEqual(list(map(temp.band, values)), ["cool", "cool", "warm", "warm", "hot", "hot"])

    def test_missing_faulty_and_disabled_channels(self):
        chip = self.chip(
            1,
            "k10temp",
            ("Tctl", ""),
            ("Tccd1", 1270000),
            ("Tccd2", "oops"),
            ("Tccd3", -128000),
            ("Tccd4", 40000),
            ("Tccd5", 50000),
            ("disabled", 30000),
            ("Tccd7", 0),
        )
        self.write(chip / "temp5_fault", 1)
        self.write(chip / "temp6_enable", 0)
        self.write("class/thermal/thermal_zone0/type", "acpitz")
        self.write("class/thermal/thermal_zone0/mode", "disabled")
        self.write("class/thermal/thermal_zone0/temp", 34000)
        gpus = [{"temp": n} for n in (None, 0, 999, float("nan"), float("inf"), "30")]
        rows = temp.Temperatures(self.root).sample(gpus)
        self.assertEqual(rows, [])
        self.assertEqual(temp.summary(rows), "")
        self.assertEqual(temp.highlights(rows), [])

    def test_no_guessed_board_or_memory_sensor(self):
        self.chip(3, "unknown", ("Aux1", 37000))
        self.chip(4, "coretemp", ("Package id 0", 49000), ("Core 0", 62000))
        for number, name in enumerate(("unknown", "x86_pkg_temp", "ambient")):
            self.write(f"class/thermal/thermal_zone{number}/type", name)
            self.write(f"class/thermal/thermal_zone{number}/temp", 24500)
        rows = temp.Temperatures(self.root).sample()
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["kind"] for r in rows}, {"cpu", "other"})
        self.assertEqual(temp.highlights(rows)[0]["name"], "CPU Package id 0")

    def test_nvme_ancestry_and_composite_preference(self):
        self.block("nvme0n1", "devices/nvme/nvme0", "259:1")
        self.block("nvme1n1", "devices/nvme/nvme1", "259:2")
        self.chip(1, "nvme", ("Composite", 34850), ("Sensor 1", 41000), device="devices/nvme/nvme0")
        monitor = temp.Temperatures(self.root)
        disks = [{"name": "nvme0n1", "model": "same"}, {"name": "nvme1n1", "model": "same"}]
        rows = monitor.sample()
        self.assertEqual(len(rows), 2)
        temp.attach_drives(disks, rows)
        self.assertEqual(disks[0]["temp"], 34.85)
        self.assertNotIn("temp", disks[1])
        self.block("nvme0n2", "devices/nvme/nvme0", "259:3")
        temp.attach_drives(disks, monitor.sample())
        self.assertNotIn("temp", disks[0], "Namespaced drive ownership is ambiguous")
        self.write("devices/nvme/nvme0/device/power/runtime_status", "suspended")
        self.assertEqual(monitor.sample(), [])

    def test_drivetemp_only_during_active_requests(self):
        block = self.block("sda", "devices/scsi/2:0:0:0")
        self.chip(5, "drivetemp", (None, 38000), device="devices/scsi/2:0:0:0")
        monitor = temp.Temperatures(self.root)
        disks = [{"name": "sda"}, {"name": "sdb"}]
        self.write(block / "stat", "100 0 300 0 0 0 0 0 0 20 50")
        self.assertEqual(monitor.sample(), [])
        self.write(block / "stat", "100 0 300 0 0 0 0 0 1 20 50")
        rows = monitor.sample()
        temp.attach_drives(disks, rows)
        self.assertEqual(disks, [{"name": "sda", "temp": 38}, {"name": "sdb"}])
        temp.attach_drives(disks, rows + rows)
        self.assertNotIn("temp", disks[0])
        self.write("devices/scsi/2:0:0:0/power/runtime_status", "suspended")
        self.assertEqual(monitor.sample(), [])

    def smart(self, name="sda", **changes):
        service = temp._SERVICE
        drive = "/private-drive-id"
        return {
            "/block_devices/" + name: {
                service + ".Block": {
                    "Drive": drive,
                    "Device": f"/dev/{name}\0".encode(),
                    "DeviceNumber": os.makedev(8, 0),
                }
            },
            drive: {
                service + ".Drive.Ata": {
                    "SmartEnabled": True,
                    "SmartTemperature": 293.15,
                    "SmartUpdated": 1000,
                    **changes,
                }
            },
        }

    def test_cached_smart_freshness_rechecked_without_refreshing(self):
        self.block("sda", "devices/scsi/1:2:0:0")
        read = Mock(return_value=self.smart())
        monitor = temp.Temperatures(self.root, udisks=read)
        with patch.object(temp.time, "monotonic", return_value=50):
            with patch.object(temp.time, "time", return_value=1899):
                rows = monitor.sample()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["age"], 899)
                self.assertEqual(rows[0]["disk"], "sda")
                self.assertEqual(rows[0]["celsius"], 20)
                self.assertNotIn("private-drive-id", str(rows))
                self.assertNotIn("private-drive-id", str(monitor._cache))
            with patch.object(temp.time, "time", return_value=1901):
                self.assertEqual(monitor.sample(), [])
            read.assert_called_once()
        with patch.object(temp.time, "monotonic", return_value=81):
            monitor.sample()
        self.assertEqual(read.call_count, 2)

    def test_smart_unavailable_ambiguous_or_reused(self):
        disk = self.block("sda", "devices/scsi/2:0:0:0")
        self.block("sdb", "devices/scsi/3:0:0:0")
        with patch.object(temp.time, "time", return_value=1050):
            for changes in (
                {"SmartEnabled": False},
                {"SmartUpdated": 0},
                {"SmartUpdated": 1200},
                {"SmartTemperature": 0},
                {"SmartTemperature": 273.15},
            ):
                objects = self.smart(**changes)
                self.assertEqual(
                    temp.Temperatures(self.root, udisks=Mock(return_value=objects)).sample(), []
                )
            ambiguous = {**self.smart(), **self.smart("sdb")}
            self.assertEqual(temp.Temperatures(self.root, udisks=lambda: ambiguous).sample(), [])
            monitor = temp.Temperatures(self.root, udisks=self.smart)
            self.assertEqual(len(monitor.sample()), 1)
            self.write(disk / "diskseq", 5)
            self.assertEqual(monitor.sample(), [])

    def test_no_service_activation_or_refresh(self):
        dbus = Mock()
        dbus.DBusException = RuntimeError
        bus = dbus.SystemBus.return_value
        bus.name_has_owner.return_value = False
        with patch.dict(sys.modules, {"dbus": dbus}):
            self.assertEqual(temp._managed_objects(), {})
            bus.get_object.assert_not_called()
            bus.name_has_owner.return_value = True
            bus.get_name_owner.return_value = ":1.7"
            dbus.Interface.return_value.GetManagedObjects.return_value = {}
            self.assertEqual(temp._managed_objects(), {})
            bus.get_object.assert_called_once_with(":1.7", "/org/freedesktop/UDisks2", introspect=False)
            self.assertEqual(
                [c[0] for c in dbus.Interface.return_value.mock_calls], ["GetManagedObjects"]
            )
