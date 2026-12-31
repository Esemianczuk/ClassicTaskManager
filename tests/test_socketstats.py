"""Linux socket diagnostics tests. Live traffic stays on our own loopback sockets."""

import os
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import processes
import socketstats as stats


def _row(pid):
    start = int(processes._stat(f"/proc/{pid}")[1][19])
    return {"pid": pid, "start": start, "uid": os.getuid(), "kernel": False}


def _packet(received=4096, sent=1024, cookie=17, length=208, state=1, remote="127.0.0.1"):
    family = socket.AF_INET6 if ":" in remote else socket.AF_INET
    dst = socket.inet_pton(family, remote)
    data = bytearray(72)
    data[0], data[1] = family, state
    data[24 : 24 + len(dst)] = dst
    struct.pack_into("=II", data, 44, cookie & 0xFFFFFFFF, cookie >> 32)
    struct.pack_into("=I", data, 68, 123)
    info = bytearray(208)
    struct.pack_into("=Q", info, 128, received)
    struct.pack_into("=Q", info, 200, sent)
    # An unrelated attribute with padding precedes INET_DIAG_INFO.
    data += struct.pack("=HHB3x", 5, 8, 0)
    data += struct.pack("=HH", length + 4, 2) + info[:length]
    return data


class DecoderTests(unittest.TestCase):
    def test_native_counters_and_short_info(self):
        packet = _packet(received=2**40, sent=2**42, cookie=2**41 + 7)
        row = stats._decode(packet, "TCP", set())
        self.assertEqual((row["received"], row["sent"]), (2**40, 2**42))
        self.assertEqual(row["key"][2:], (123, 2**41 + 7))
        self.assertTrue(row["local"])
        self.assertEqual(row["owners"], ())
        short = stats._decode(_packet(length=136), "TCP", set())
        self.assertEqual(short["received"], 4096)
        self.assertIsNone(short["sent"])
        self.assertIsNone(stats._decode(packet[:12], "TCP", set()))
        self.assertIsNone(stats._decode(_packet(state=6), "TCP", set()))
        for protocol, state in (("TCP", 10), ("UDP", 7)):
            empty = stats._decode(_packet(state=state), protocol, set())
            self.assertEqual(empty["listening"], protocol == "TCP")
            for key in ("rx", "tx", "received", "sent"):
                self.assertIsNone(empty[key])

    def test_local_detection_and_no_endpoint_retention(self):
        for remote in ("127.0.0.2", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(stats._decode(_packet(remote=remote), "TCP", set())["local"])
        # Documentation-only address in a synthetic message. No network calls.
        packet = _packet(remote="192.0.2.1")
        self.assertFalse(stats._decode(packet, "TCP", set())["local"])
        row = stats._decode(packet, "TCP", {bytes((192, 0, 2, 1))})
        self.assertTrue(row["local"])
        self.assertEqual(
            set(row),
            {"key", "protocol", "local", "listening", "received", "sent", "owners", "rx", "tx"},
        )

    def test_rates_require_two_samples_of_same_identity(self):
        monitor = stats.SocketStats()

        def sample(at, packet):
            def query(family, protocol, addresses):
                if family == socket.AF_INET and protocol == "TCP" and packet:
                    yield stats._decode(packet, protocol, addresses)

            with (
                patch.object(stats, "_local_addresses", return_value=set()),
                patch.object(stats, "_sockets", query),
                patch.object(stats.time, "monotonic", return_value=at),
            ):
                rows, warnings = monitor.sample([])
                self.assertFalse(warnings)
                return (rows[0]["rx"], rows[0]["tx"]) if rows else None

        self.assertEqual(sample(1, _packet(20, 30)), (None, None))
        self.assertEqual(sample(3, _packet(100, 60)), (40.0, 15.0))
        self.assertEqual(sample(4, _packet(100, 60)), (0.0, 0.0))
        self.assertEqual(sample(5, _packet(80, 55)), (None, None))
        self.assertEqual(sample(6, _packet(150, 90, cookie=35)), (None, None))
        self.assertIsNone(sample(7, None))
        self.assertEqual(sample(8, _packet(250, 120, cookie=35)), (None, None))
        self.assertEqual(sample(9, _packet(cookie=stats._NO_COOKIE)), (None, None))
        self.assertEqual(sample(10, _packet(cookie=stats._NO_COOKIE)), (None, None))

    def test_diagnostics_unavailable(self):
        with patch.object(stats, "_dump", side_effect=PermissionError("PRIVATE 927120")):
            rows, warnings = stats.SocketStats().sample([_row(os.getpid())])
        self.assertFalse(rows)
        self.assertTrue(warnings)
        self.assertNotIn("PRIVATE", str(warnings))
        self.assertNotIn("927120", str(warnings))

    def test_stale_identity_and_descriptor_limit(self):
        own = _row(os.getpid())
        with socket.socket() as sock:
            inode = os.fstat(sock.fileno()).st_ino
            self.assertFalse(stats._owners([dict(own, start=own["start"] + 1)], {inode}, []))
            with patch.object(stats.proc, "_check", side_effect=[None, ProcessLookupError()]):
                self.assertFalse(stats._owners([own], {inode}, []))
            warnings = []
            with patch.object(stats, "_MAX_FDS", 0):
                self.assertFalse(stats._owners([own], {inode}, warnings))
            self.assertTrue(warnings)


@unittest.skipUnless(sys.platform == "linux", "Linux socket diagnostics required")
class LiveSocketTests(unittest.TestCase):
    @staticmethod
    def selected(rows, sock):
        inode = os.fstat(sock.fileno()).st_ino
        return next((row for row in rows if row["key"][2] == inode), None)

    def transfer(self, family, address):
        own = _row(os.getpid())
        owner = ((own["pid"], own["start"]),)
        monitor = stats.SocketStats()
        with (
            socket.socket(family, socket.SOCK_STREAM) as listener,
            socket.socket(family, socket.SOCK_STREAM) as sender,
            socket.socket(family, socket.SOCK_DGRAM) as datagram,
        ):
            sender.settimeout(2)
            listener.settimeout(2)
            try:
                listener.bind((address, 0))
                datagram.bind((address, 0))
            except OSError as exc:
                self.skipTest(f"Loopback unavailable: {exc.strerror}")
            listener.listen(1)
            sender.connect(listener.getsockname())
            with listener.accept()[0] as receiver:
                receiver.settimeout(2)
                before, warnings = monitor.sample([own])
                if not before and warnings:
                    self.skipTest("Socket diagnostics unavailable")
                for endpoint in (listener, sender, receiver, datagram):
                    row = self.selected(before, endpoint)
                    self.assertIsNotNone(row)
                    self.assertTrue(row["local"])
                    self.assertEqual(row["owners"], owner)
                    self.assertIsNone(row["rx"])
                    self.assertIsNone(row["tx"])
                self.assertTrue(self.selected(before, listener)["listening"])
                self.assertEqual(self.selected(before, datagram)["protocol"], "UDP")
                payload = b"a" * 32768
                sender.sendall(payload)
                self.assertEqual(receiver.recv(len(payload), socket.MSG_WAITALL), payload)
                after, _ = monitor.sample([own])
                for endpoint, counter, rate in (
                    (sender, "sent", "tx"),
                    (receiver, "received", "rx"),
                ):
                    first, last = self.selected(before, endpoint), self.selected(after, endpoint)
                    self.assertEqual(first["key"], last["key"])
                    if first[counter] is None:
                        self.skipTest("Kernel TCP counters unavailable")
                    self.assertEqual(last[counter] - first[counter], len(payload))
                    self.assertGreater(last[rate], 0)
                for endpoint in (listener, datagram):
                    row = self.selected(after, endpoint)
                    self.assertIsNone(row["rx"])
                    self.assertIsNone(row["tx"])

    def test_ipv4_transfer(self):
        self.transfer(socket.AF_INET, "127.0.0.1")

    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_transfer(self):
        self.transfer(socket.AF_INET6, "::1")

    def test_shared_inherited_socket_with_duplicate_descriptors(self):
        own = _row(os.getpid())
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            with (
                listener.dup(),
                subprocess.Popen(
                    [sys.executable, "-B", "-c", "import sys; sys.stdin.buffer.read(1)"],
                    start_new_session=True,
                    pass_fds=(listener.fileno(),),
                    stdin=subprocess.PIPE,
                ) as child,
            ):
                try:
                    second = _row(child.pid)
                    rows, warnings = stats.SocketStats().sample([own, second])
                    if not rows and warnings:
                        self.skipTest("Socket diagnostics unavailable")
                    selected = self.selected(rows, listener)
                    self.assertEqual(
                        selected["owners"],
                        tuple(sorted((r["pid"], r["start"]) for r in (own, second))),
                    )
                    # Linux SO_COOKIE must agree with the inet_diag identity.
                    cookie = listener.getsockopt(
                        socket.SOL_SOCKET, getattr(socket, "SO_COOKIE", 57), 8
                    )
                    self.assertEqual(selected["key"][3], struct.unpack("=Q", cookie)[0])
                finally:
                    child.communicate(b".", timeout=3)


if __name__ == "__main__":
    unittest.main()
