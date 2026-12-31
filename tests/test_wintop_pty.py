"""Exercise the real curses application on private pseudo-terminals."""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_ESCAPE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|[()][A-Za-z0-9])")


def _resize(fd, columns, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))


def _stop(child):
    # Only our own test child is eligible for cleanup if an assertion fails.
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)


class WintopPTY(unittest.TestCase):
    def _launch(self, *args):
        temp = tempfile.TemporaryDirectory(prefix="wintop-pty-")
        self.addCleanup(temp.cleanup)
        # No DISPLAY, session bus, settings or terminal preferences inherited.
        env = {
            "HOME": temp.name,
            "XDG_CONFIG_HOME": os.path.join(temp.name, "config"),
            "XDG_CACHE_HOME": os.path.join(temp.name, "cache"),
            "XDG_DATA_HOME": os.path.join(temp.name, "data"),
            "XDG_STATE_HOME": os.path.join(temp.name, "state"),
            "XDG_RUNTIME_DIR": temp.name,
            "PATH": os.defpath,
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "ESCDELAY": "30",
        }
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        _resize(self.slave, 80, 24)
        self.before = termios.tcgetattr(self.slave)
        self.output = bytearray()
        self.child = subprocess.Popen(
            ["/usr/bin/python3", "-B", "wintop.py", *args],
            cwd=_ROOT,
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            env=env,
            start_new_session=True,
        )
        self.addCleanup(_stop, self.child)
        self._expect(0, rb"wintop", "application title", timeout=10)
        self.assertTrue(b"\x1b[?1049h" in self.output, "No alternate screen entry")
        flags = termios.tcgetattr(self.slave)[3]
        self.assertFalse(flags & (termios.ICANON | termios.ECHO))

    def _read(self, timeout):
        ready, _, _ = select.select([self.master], [], [], timeout)
        if ready:
            self.output.extend(os.read(self.master, 65536))
        return bool(ready)

    def _expect(self, mark, pattern, label, timeout=3):
        # Never include a captured process list or other live data in a failure.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if re.search(pattern, _ESCAPE.sub(b"", self.output[mark:]), re.IGNORECASE):
                return
            if not self._read(0.05) and self.child.poll() is not None:
                break
        self.fail(f"Missing {label}. Child status {self.child.poll()}.")

    def _key(self, key):
        mark = len(self.output)
        os.write(self.master, key)
        # Allow curses to flush a frame, including recognition of a lone Escape.
        deadline = time.monotonic() + 0.14
        while time.monotonic() < deadline:
            self._read(0.02)
        self.assertIsNone(self.child.poll(), f"Unexpected exit after {key!r}")
        return mark

    def _exercise(self, ascii_only):
        self._launch(*(["--ascii"] if ascii_only else []))
        mark = self._key(b"5")
        self._expect(mark, rb"Adapters", "network subtab control")
        mark = self._key(b"n")
        self._expect(mark, rb"virtual", "adapter options")
        mark = self._key(b"n")
        self._expect(mark, rb"loopback", "application networking options")
        self._key(b"l")
        self._key(b"l")
        self._key(b"2")
        self._key(b"1")
        mark = len(self.output)
        _resize(self.slave, 128, 40)
        # The test uses a separate session without borrowing a controlling tty.
        self.child.send_signal(signal.SIGWINCH)
        self._expect(mark, rb"wintop", "title redraw after resize")
        for tab in b"2345678":
            mark = self._key(bytes([tab]))
            self._expect(mark, rb"[a-zA-Z]{2}", f"tab {chr(tab)} redraw")
            if tab == ord("4"):
                mark = self._key(b"c")
                self._expect(mark, rb"cpu|core|processor|[0-9]+%", "per-CPU graph redraw")

        self._key(b"2")
        mark = self._key(b"?")
        self._expect(mark, rb"help|shortcuts|keyboard", "Help")
        self._key(b"\x1b")
        mark = self._key(b"/")
        self._expect(mark, rb"search|find|filter|/", "search prompt")
        self._key(b"\x1b")
        os.write(self.master, b"q")
        deadline = time.monotonic() + 7
        while self.child.poll() is None and time.monotonic() < deadline:
            self._read(0.05)
        self.assertEqual(self.child.poll(), 0, "wintop did not exit normally on q")
        while self._read(0):
            pass
        self.assertEqual(termios.tcgetattr(self.slave), self.before)
        self.assertTrue(b"\x1b[?1049l" in self.output, "Alternate screen was not restored")
        self.assertFalse(b"Traceback (most recent call last)" in self.output)
        if b"\x1b[?25l" in self.output:
            self.assertGreater(self.output.rfind(b"\x1b[?25h"), self.output.rfind(b"\x1b[?25l"))
        if ascii_only:
            self.assertTrue(self.output.isascii(), "Non-ASCII output in --ascii mode")
        else:
            self.assertTrue(any(c.encode() in self.output for c in "┌─│█"), "No Unicode drawing")

    def test_unicode_terminal(self):
        self._exercise(False)

    def test_ascii_terminal(self):
        self._exercise(True)
