"""Run the original ASCII and UTF-8 PTY interactions against the native executable.

Device data never leaves the private PTY. This harness uses the Python test
runner only. The installed wintop binary needs no interpreter or Qt.
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(root / "tests"))
import test_wintop_pty as reference

native = Path(sys.argv.pop(1)).resolve(strict=True)
original = subprocess.Popen


def launch(args, *other, **kwargs):
    if args[:3] == ["/usr/bin/python3", "-B", "wintop.py"]:
        args = [str(native), *args[3:]]
    return original(args, *other, **kwargs)


class WintopPTY(reference.WintopPTY):
    def _launch(self, *args):
        with patch.object(reference.subprocess, "Popen", side_effect=launch):
            super()._launch(*args)


if __name__ == "__main__":
    unittest.main()
