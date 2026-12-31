"""Regression coverage for the shared GUI and terminal monitoring backend."""

import io
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import winmon


class MonitorTests(unittest.TestCase):
    def test_no_qt_dbus_nvidia_or_x11(self):
        # Run a fresh interpreter so Qt loaded by other tests cannot hide a dependency.
        code = """
import os, sys
from unittest.mock import patch
sys.modules["dbus"] = None
sys.modules["PyQt5"] = None
os.environ.pop("DISPLAY", None)
import winmon
with patch.object(winmon, 'GpuMonitor', side_effect=OSError('No driver')):
    monitor = winmon.Monitor()
try:
    sample = monitor.sample()
    assert sample['cpu'] and sample['mem']
    assert sample['index'][os.getpid()]['pid'] == os.getpid()
    assert not sample['windows'] and sample['window_error']
    assert not sample['gpus'] and sample['gpu_error']
    assert not sample['services'] and not sample['users'] and sample['warnings']
    assert not any(module.startswith('PyQt5.') for module in sys.modules)
finally:
    monitor.close()
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=Path(winmon.__file__).parent,
            capture_output=True,
            text=True,
            timeout=8,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_merge_cached_and_forced_samples(self):
        windows = Mock(error="")
        windows.sample.return_value = [
            dict(pid=3, start=7, verified=True, app="Viewer", title="Window")
        ]
        gpu = Mock(error="")
        gpu.sample.return_value = [dict(index=0, processes={4: dict(gpu=20, used=128, type="C")})]
        process_monitor = Mock()
        process_monitor.sample.side_effect = lambda: [
            dict(pid=3, start=7, ppid=1, cpu=2, rss=8192),
            dict(pid=4, start=8, ppid=3, cpu=1, rss=4096),
        ]
        with (
            patch.object(winmon, "SystemMonitor") as system,
            patch.object(winmon.processes, "ProcessMonitor", return_value=process_monitor),
            patch.object(winmon, "_window_source", return_value=windows),
            patch.object(winmon, "GpuMonitor", return_value=gpu),
            patch.object(
                winmon, "services", return_value=([{"unit": "demo.service"}], [])
            ) as units,
            patch.object(winmon, "sessions", return_value=[{"sid": "1"}]) as sessions,
        ):
            system.return_value.sample.side_effect = dict
            m = winmon.Monitor()
            try:
                first = m.sample()
                self.assertEqual(first["index"][4]["engine"], "C")
                self.assertEqual(first["windows"][0]["vram"], 128)
                self.assertEqual(first["windows"][0]["rss"], 12288)
                self.assertEqual(first["windows"][0]["cpu"], 3)
                self.assertEqual(first["windows"][0]["members"], 2)
                self.assertEqual(first["services"][0]["unit"], "demo.service")
                self.assertEqual(m.sample()["users"], [{"sid": "1"}])
                self.assertEqual(units.call_count, 1)
                self.assertEqual(sessions.call_count, 1)
                units.side_effect = RuntimeError("offline")
                sessions.side_effect = RuntimeError("offline")
                gpu.sample.side_effect = RuntimeError("driver error")
                windows.sample.side_effect = RuntimeError("X11 error")
                forced = m.sample(True)
                self.assertEqual(len(forced["warnings"]), 2)
                self.assertTrue(forced["gpu_error"])
                self.assertTrue(forced["window_error"])
                for name in ("services", "users", "gpus", "windows"):
                    self.assertFalse(forced[name])
                self.assertEqual(len(forced["processes"]), 2)
                self.assertFalse(first["warnings"])
            finally:
                m.close()
                m.close()
            windows.close.assert_called_once()
            gpu.close.assert_called_once()

    def test_process_properties_and_masking(self):
        row = next(r for r in winmon.processes.ProcessMonitor().sample() if r["pid"] == os.getpid())
        row.update(command="example --token DO_NOT_SHOW --size 12", name="name\x1b[2J")
        for section, expected in (
            ("General", "--size 12"),
            ("Threads", "TID"),
            ("Open Files", "File or object name"),
            ("Memory", "Working set"),
        ):
            text = "\n".join(winmon.process_info(row, section))
            self.assertIn(expected, text)
            self.assertNotIn("DO_NOT_SHOW", text)
            self.assertNotIn("\x1b", text)
        self.assertNotIn("private", winmon.safe_command("sh -lc 'echo private'"))
        self.assertNotIn("private", winmon.safe_command("fetch https://user:private@example.org"))
        self.assertIn(
            "exited", winmon.process_info(dict(row, start=row["start"] + 1), "General")[0]
        )

    def test_discard_stale_details_and_permissions(self):
        row = {"pid": 41, "start": 7}
        with (
            patch.object(winmon.processes, "_check", side_effect=[None, ProcessLookupError()]),
            patch.object(winmon, "_details", return_value=[(3, "Path", "stale.txt")]),
        ):
            result = winmon.process_info(row, "Open Files")
            self.assertIn("exited", result[0])
            self.assertNotIn("stale.txt", str(result))
        with (
            patch.object(winmon.processes, "_check"),
            patch.object(winmon, "_details", side_effect=PermissionError),
        ):
            self.assertIn("denied", winmon.process_info(row, "Memory")[0])

    def test_query_only_active_local_whole_disks(self):
        mounts = (
            "1 0 8:1 / /live rw - ext4 /dev/sda1 rw\n"
            "2 0 8:2 / /cold rw - xfs /dev/sdb rw\n"
            "3 0 8:3 / /remote rw - nfs /dev/sda1 rw\n"
            "4 0 8:4 /subdir /bind rw - ext4 /dev/sda1 rw\n"
            "5 0 8:5 / /fast rw - xfs /dev/nvme0n1p2 rw\n"
            "6 0 8:6 / /other rw - xfs /dev/nvme0n10 rw\n"
            "7 0 8:7 / /lazy rw - autofs /dev/sda1 rw\n"
        )
        snapshot = {
            "sampled_at": time.monotonic(),
            "disks": [
                dict(name="sda", reads=1),
                dict(name="sdb", reads=0, writes=0),
                dict(name="nvme0n1", writes=1),
            ],
        }
        with (
            patch("builtins.open", side_effect=lambda *args, **kwargs: io.StringIO(mounts)),
            patch.object(
                winmon.psutil, "disk_usage", return_value=(8192, 2048, 6144, 25.0)
            ) as usage,
        ):
            lines = "\n".join(winmon.resource_info(snapshot, "Volumes"))
            self.assertEqual([call.args[0] for call in usage.call_args_list], ["/live", "/fast"])
            self.assertIn("/cold", lines)
            self.assertNotIn("/remote", lines)
            usage.reset_mock()
            snapshot["sampled_at"] -= 30
            winmon.resource_info(snapshot, "Volumes")
            usage.assert_not_called()

    def test_numeric_connections(self):
        connection = SimpleNamespace(
            laddr=SimpleNamespace(ip="::1", port=9000),
            raddr=None,
            family=socket.AF_INET6,
            type=socket.SOCK_STREAM,
            pid=6,
            fd=3,
            status="LISTEN",
        )
        with (
            patch.object(winmon.psutil, "net_connections", return_value=[connection]),
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")),
        ):
            lines = "\n".join(
                winmon.resource_info({"index": {6: {"name": "app", "start": 12}}}, "Connections")
            )
            self.assertIn("[::1]:9000", lines)
            self.assertIn("TCPv6", lines)
            self.assertIn("app", lines)


class AdapterTests(unittest.TestCase):
    def test_gui_reuses_queries_and_preserves_signals(self):
        try:
            import PyQt5  # noqa: F401
        except ImportError:
            self.skipTest("Qt is optional on terminal-only installations")
        import properties
        import resources
        import sampling

        self.assertIs(properties._safe_command, winmon.safe_command)
        self.assertIs(properties._details, winmon._details)
        self.assertIs(resources._connections, winmon._connections)
        self.assertIs(resources._mounts, winmon._mounts)
        self.assertIs(sampling.associate, winmon.associate)
        with patch.object(sampling, "Monitor") as ctor:
            ctor.return_value.sample.side_effect = [{"ok": True}, RuntimeError("test failure")]
            worker = sampling.Sampler()
            samples, failures = [], []
            worker.ready.connect(samples.append)
            worker.failed.connect(failures.append)
            worker.poll(False)
            worker.poll(True)
            worker.shutdown()
            ctor.assert_called_once_with(icons=True)
            ctor.return_value.close.assert_called_once()
            self.assertEqual(samples, [{"ok": True}])
            self.assertIn("test failure", failures[0])


if __name__ == "__main__":
    unittest.main()
