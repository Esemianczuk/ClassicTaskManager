"""Exercise the user installer with an isolated source copy and disposable home."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
import install_wintop


@unittest.skipIf(os.geteuid() == 0, "The installer does not run as root")
class WintopInstaller(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="wintop-install-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.home = self.base / "Test user's home"
        self.source = self.base / "source"
        self.home.mkdir()
        self.source.mkdir()
        self.target = self.home / "Applications" / "wintop"
        self.launcher = self.home / ".local" / "bin" / "wintop"
        self.env = {
            "HOME": str(self.home),
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "TMPDIR": str(self.base),
        }
        for name in (*install_wintop.FILES, "install_wintop.py"):
            shutil.copyfile(_ROOT / name, self.source / name)

    def install(self, success=True):
        result = subprocess.run(
            ["/usr/bin/python3", "-s", "-B", str(self.source / "install_wintop.py")],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_install_launch_and_update(self):
        self.install()
        expected = {self.target / name for name in install_wintop.FILES} | {self.launcher}
        self.assertEqual({p for p in self.home.rglob("*") if p.is_file()}, expected)
        for name in install_wintop.FILES:
            self.assertEqual((self.target / name).read_bytes(), (_ROOT / name).read_bytes())
        self.assertEqual(stat.S_IMODE(self.launcher.stat().st_mode), 0o755)
        self.assertIn(install_wintop.MARKER, self.launcher.read_text().splitlines())
        # The source checkout and temporary home can be on noexec filesystems.
        result = subprocess.run(
            ["/bin/sh", str(self.launcher), "--help"],
            env=self.env,
            cwd=self.home,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("wintop", result.stdout.lower())
        subprocess.run(
            [
                "/usr/bin/python3",
                "-s",
                "-B",
                "-c",
                (
                    "import sys, wintop, wincommands, winlist, winplots, winpopup, winmon; "
                    "assert not any(m.startswith('PyQt') for m in sys.modules)"
                ),
            ],
            env=self.env,
            cwd=self.target,
            check=True,
            timeout=10,
        )

        (self.source / "README.md").write_text("Updated documentation")
        self.install()
        self.install()
        self.assertEqual((self.target / "README.md").read_text(), "Updated documentation")

    def test_helper_mismatch_aborts_before_writing(self):
        with (self.source / "processes.py").open("a") as stream:
            stream.write("\n# Changed after release\n")
        self.assertIn("helper", self.install(False))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_preexisting_unrelated_files_are_preserved(self):
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("unrelated")
        self.install(False)
        self.assertEqual(self.launcher.read_text(), "unrelated")
        self.assertFalse(self.target.exists())
        self.launcher.unlink()
        self.target.mkdir(parents=True)
        unrelated = self.target / "notes.txt"
        unrelated.write_text("keep")
        self.install(False)
        self.assertEqual(unrelated.read_text(), "keep")
        self.assertFalse(self.launcher.exists())

    def test_modified_runtime_and_links_are_preserved(self):
        self.install()
        original = self.launcher.read_bytes()
        old_license = (self.target / "LICENSE").read_bytes()
        (self.source / "LICENSE").write_text("Changed upstream")
        altered = self.target / "winplots.py"
        altered.write_text("local change")
        self.install(False)
        self.assertEqual(altered.read_text(), "local change")
        self.assertEqual((self.target / "LICENSE").read_bytes(), old_license)
        altered.unlink()
        altered.symlink_to(self.source / "winplots.py")
        self.install(False)
        self.assertTrue(altered.is_symlink())
        self.assertEqual(self.launcher.read_bytes(), original)

    def test_atomic_write_failure_preserves_original(self):
        path = self.home / "existing"
        path.write_text("original")
        with (
            patch.object(Path, "replace", side_effect=OSError("simulated rename error")),
            self.assertRaises(OSError),
        ):
            install_wintop._put(path, b"update")
        self.assertEqual(path.read_text(), "original")
        self.assertEqual(list(self.home.iterdir()), [path])
