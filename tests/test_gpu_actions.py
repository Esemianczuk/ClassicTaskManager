"""Opt-in live CUDA and Qt test, automatically isolated under Xvfb.

  CTM_GPU_ACTION_TEST=1 /usr/bin/python3 -B tests/test_gpu_actions.py -v

No kernels run. Only this test's own direct child can receive control signals.
"""

import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest


_CHILD = """
import ctypes as c
import os, signal, sys, time

# Also discard a suspended context if the test harness crashes.
if c.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != int(sys.argv[1]):
    sys.exit('Unable to set parent death signal')
cuda = c.CDLL('libcuda.so.1')
def check(code):
    if code:
        sys.exit(f'CUDA driver error {code}')
check(cuda.cuInit(0))
device = c.c_int()
check(cuda.cuDeviceGet(c.byref(device), 0))
context = c.c_void_p()
check(cuda.cuCtxCreate_v2(c.byref(context), 0, device))
print('ready', flush=True)
time.sleep(45)
"""


@unittest.skipUnless(os.getenv("CTM_GPU_ACTION_TEST") == "1", "Opt-in live GPU test")
class LiveGpuActions(unittest.TestCase):
    def test_disposable_cuda_process(self):
        with tempfile.TemporaryDirectory(prefix="ctm-gpu-") as tmp:
            env = dict(
                os.environ,
                HOME=tmp,
                XDG_CONFIG_HOME=tmp,
                XDG_RUNTIME_DIR=tmp,
                XDG_CACHE_HOME=tmp,
                TMPDIR=tmp,
                QT_QPA_PLATFORM="xcb",
                LIBGL_ALWAYS_SOFTWARE="1",
                GSETTINGS_BACKEND="memory",
                DBUS_SESSION_BUS_ADDRESS="unix:path=" + tmp + "/no-session-bus",
                GIO_USE_VFS="local",
                NO_AT_BRIDGE="1",
                QT_QPA_PLATFORMTHEME="none",
                CTM_ORIGINAL_DISPLAY=os.getenv("DISPLAY", ""),
            )
            env.pop("SESSION_MANAGER", None)
            subprocess.run(
                ["xvfb-run", "-a", sys.executable, "-B", str(Path(__file__).resolve()), "--private-xvfb"],
                check=True,
                env=env,
                timeout=75,
            )


def _exercise():
    """Run the real manager, including its sampling and control threads."""
    if (
        os.getenv("CTM_GPU_ACTION_TEST") != "1"
        or not os.getenv("DISPLAY")
        or os.getenv("DISPLAY") == os.getenv("CTM_ORIGINAL_DISPLAY")
        or not os.getenv("XAUTHORITY", "").startswith(os.environ["TMPDIR"] + "/")
    ):
        raise RuntimeError("Run the test through its private Xvfb launcher")
    signal.alarm(60)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PyQt5.QtCore import QSettings, Qt, QTimer
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QLabel, QMenu, QPushButton
    import processes
    import taskmgr

    test = unittest.TestCase()
    app = taskmgr.start_app()
    prefs = QSettings(os.path.join(os.environ["TMPDIR"], "test.ini"), QSettings.IniFormat)
    prefs.setValue("update", 500)
    child = subprocess.Popen(
        [sys.executable, "-B", "-c", _CHILD, str(os.getpid())],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    manager = None
    real_control = processes.control
    try:
        test.assertTrue(select.select([child.stdout], [], [], 12)[0], "CUDA startup timed out")
        test.assertEqual(child.stdout.readline().strip(), "ready")
        pid = child.pid
        stat = processes._stat(f"/proc/{pid}")[1]
        tick = int(stat[19])
        test.assertEqual(int(stat[1]), os.getpid())
        dispatched = []

        def only_child(target, start, operation, value=None):
            # Fail closed even if the UI accidentally targeted a different row.
            test.assertEqual((target, start), (pid, tick))
            test.assertIn(operation, ("suspend", "resume", "kill"))
            test.assertEqual(int(processes._check(pid, tick)[1]), os.getpid())
            dispatched.append(operation)
            return real_control(target, start, operation, value)

        processes.control = only_child
        manager = taskmgr.TaskManager(prefs)
        manager.show()
        gpu = manager.gpu
        manager.tabs.setCurrentWidget(gpu)
        table = gpu.table
        errors = []

        def until(predicate, message):
            end = time.monotonic() + 10
            while not predicate():
                if errors:
                    raise errors[0]
                if time.monotonic() >= end:
                    test.fail(message + " " + gpu.error.text())
                QTest.qWait(30)

        def matches(row):
            return row and (row["pid"], row.get("start")) == (pid, tick)

        def check_selection():
            test.assertIs(manager.tabs.currentWidget(), gpu)
            test.assertTrue(matches(table.item()))
            test.assertIsNone(child.poll())
            processes._check(pid, tick)

        def presented():
            for index, board in enumerate(manager.snapshot.get("gpus", [])):
                if pid in board["processes"]:
                    gpu.combo.setCurrentIndex(index)
                    return table.pick(matches) and (table.item()["vram"] or 0) > 0
            return False

        until(presented, "No matching GPU process with memory")
        check_selection()
        row = table.item()
        test.assertIn("C", row["engine"])
        print(f"CUDA child {pid}, start {tick}, {row['vram']:,} bytes in GPU table", flush=True)
        QTest.mouseClick(gpu.go, Qt.LeftButton)
        test.assertIs(manager.tabs.currentWidget(), manager.process_page)
        test.assertTrue(matches(manager.proc.item()))
        manager.go_gpu(pid)
        check_selection()

        dialogs = []

        def confirm(label, cancel=False):
            dialog = app.activeModalWidget()
            try:
                test.assertIsNotNone(dialog)
                check_selection()
                body = " ".join(w.text() for w in dialog.findChildren(QLabel))
                test.assertIn(f"(PID {pid})", body)
                if label == "End Process":
                    test.assertIn("GPU", body)
                buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
                test.assertIn(label, buttons)
                test.assertTrue(
                    buttons["Cancel"].isDefault(),
                    {k: (b.isDefault(), b.hasFocus()) for k, b in buttons.items()},
                )
                choice = "Cancel" if cancel else label
                dialogs.append(choice)
                if cancel:
                    QTest.keyClick(dialog.focusWidget() or dialog, Qt.Key_Return)
                else:
                    QTest.mouseClick(buttons[choice], Qt.LeftButton)
            except Exception as exc:
                errors.append(exc)
                if dialog:
                    dialog.reject()

        def menu_command(label):
            popup = app.activePopupWidget()
            try:
                check_selection()
                test.assertIsInstance(popup, QMenu)
                action = next(a for a in popup.actions() if a.text().replace("&", "") == label)
                test.assertTrue(action.isEnabled())
                if label == "Suspend Process":
                    QTimer.singleShot(40, lambda: confirm("Suspend"))
                pos = popup.actionGeometry(action).center()
                test.assertIs(popup.actionAt(pos), action)
                QTest.mouseClick(popup, Qt.LeftButton, pos=pos)
            except Exception as exc:
                errors.append(exc)
                if popup:
                    popup.close()

        def stopped():
            return processes._check(pid, tick)[0] in (b"T", b"t")

        for label, expected in (("Suspend Process", True), ("Resume Process", False)):
            check_selection()
            table.setFocus()
            QTimer.singleShot(40, lambda: menu_command(label))
            QTest.keyClick(table, Qt.Key_Menu)
            until(
                lambda: not manager.active_jobs
                and stopped() == expected
                and matches(table.item())
                and (table.item()["state"] in ("T", "t")) == expected,
                label + " failed in /proc or UI",
            )
            test.assertGreater(table.item()["vram"], 0)
            print(label, "verified against /proc and GPU row", flush=True)

        for cancel in (True, False):
            check_selection()
            QTimer.singleShot(40, lambda: confirm("End Process", cancel))
            QTest.mouseClick(gpu.kill, Qt.LeftButton)
            if errors:
                raise errors[0]
            if cancel:
                test.assertEqual(dispatched, ["suspend", "resume"])
                check_selection()
        until(lambda: child.poll() is not None, "End Process did not exit")
        test.assertEqual(child.returncode, -signal.SIGKILL)
        until(
            lambda: (
                pid not in manager.snapshot["index"]
                and manager.snapshot["gpus"]
                and all(pid not in g["processes"] for g in manager.snapshot["gpus"])
                and not any(r["pid"] == pid for r in table.data_model.rows)
            ),
            "Exited child remained in the process list or GPU list",
        )
        test.assertEqual(dispatched, ["suspend", "resume", "kill"])
        test.assertEqual(dialogs, ["Suspend", "Cancel", "End Process"])
        print("Cancellation and confirmed end verified. Child gone from /proc and GPU.", flush=True)
    finally:
        if child.poll() is None:
            child.kill()  # Unreaped direct child only, even if still suspended.
        child.wait(timeout=5)
        child.stdout.close()
        if manager is not None:
            manager.close()
        processes.control = real_control


if __name__ == "__main__":
    if sys.argv[1:] == ["--private-xvfb"]:
        _exercise()
    else:
        unittest.main()
