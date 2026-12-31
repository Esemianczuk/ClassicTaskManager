"""Exercise terminal commands without a real TTY, desktop or authentication."""

import os
import signal
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from test_processes import family, identity, wait_for_state

import wincommands as commands


def row(pid=9000001, start=100, ppid=1, **extra):
    return {
        "pid": pid,
        "ppid": ppid,
        "start": start,
        "name": f"test-{pid}",
        "user": "test",
        "nice": 0,
        "cpu": 2.5,
        "rss": 1024,
        "vram": 2048,
        **extra,
    }


class Terminal(commands.Commands):
    """Store callbacks until the test explicitly chooses a button."""

    def __init__(self, *rows):
        self.snapshot = {"index": {r["pid"]: r for r in rows}, "processes": rows, "services": []}
        self.page, self.ascii = commands.PROC, False
        self.view = SimpleNamespace(item=lambda: rows[0], rows=rows, marked=set())
        self.pending = None
        self.messages, self.errors, self.refreshes = [], [], []
        self.message = self.messages.append
        self.error = self.errors.append
        self.request = self.refreshes.append
        self.menu, self.inspect, self.show_tree = Mock(), Mock(), Mock()

    def ask(self, title, lines, callback, button):
        self.pending = title, lines, callback, button

    def confirm(self):
        _, _, callback, _ = self.pending
        self.pending = None
        callback()

    def job(self, work, done=None):
        result = work()
        if done:
            done(result)


class CommandTests(unittest.TestCase):
    def setUp(self):
        # All synthetic cases fail closed, even if the implementation changes.
        self.command = self.enter_patch(patch.object(commands, "checked", return_value=""))
        self.control = self.enter_patch(
            patch.object(commands.processes, "control", return_value=[])
        )

    def enter_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def test_tree_ancestry_reparenting_and_reuse(self):
        grandparent = row(10, 1, 0)
        parent = row(11, 2, 10)
        root = row(12, 3, 11)
        child = row(13, 4, 12)
        leaf = row(14, 5, 13)
        sibling = row(15, 4, 11)
        older = row(16, 2, 12)
        ui = Terminal(root, leaf, parent, grandparent, child, sibling, older)
        ui.tree()
        _, pairs, selected, reload_rows = ui.show_tree.call_args.args
        self.assertEqual([r["pid"] for _, r in pairs], [10, 11, 12, 13, 14])
        self.assertEqual(selected, 2)
        self.assertTrue(pairs[selected][0].startswith(">"))
        self.assertIn("└─", pairs[-1][0])
        basic = commands.family_rows(root, ui.snapshot, ascii=True)
        self.assertIn("+-", basic[-1][0])
        ui.snapshot["index"][13] = dict(child, ppid=11)
        self.assertEqual(len(reload_rows()), 3)
        ui.snapshot["index"][12] = dict(root, start=9)
        self.assertEqual(reload_rows(), [])
        cycle = Terminal(row(10, 1, 11), row(11, 1, 10))
        self.assertEqual(len(commands.family_rows(cycle.view.item(), cycle.snapshot)), 2)

    def test_menu_and_properties_do_not_follow_a_reused_pid(self):
        p = row()
        ui = Terminal(p)
        ui.process_menu(p)
        items = ui.menu.call_args.args[1]
        selected = ui.menu.call_args.kwargs["selected"]
        self.assertIn("Properties", items[selected][0])
        items[selected][1]()
        load = ui.inspect.call_args.args[2]
        ui.snapshot["index"][p["pid"]] = dict(p, start=101)
        self.assertIn("exited", load("General")[0])
        with self.assertRaises(ProcessLookupError):
            items[0][1]()
        with self.assertRaises(ValueError):
            ui.control(dict(p, start=None), "kill")
        self.assertIsNone(ui.pending)
        self.control.assert_not_called()

    def test_gpu_prompt_keeps_original_target_and_masks_recognized_secrets(self):
        p = row(engine="C+G", command="example --token DO_NOT_SHOW --size 30")
        other = row(9000002)
        ui = Terminal(p, other)
        ui.page = commands.GPU
        ui.control(p, "kill")
        self.control.assert_not_called()
        details = "\n".join(ui.pending[1])
        self.assertIn("GPU", details)
        self.assertNotIn("DO_NOT_SHOW", details)
        self.assertIn("--size 30", details)
        ui.view.item = lambda: other
        ui.confirm()
        self.control.assert_called_once_with(p["pid"], p["start"], "kill", None)
        self.assertEqual(ui.refreshes, [True])

    def test_protected_process_and_affinity(self):
        p = row(kernel=True)
        ui = Terminal(p)
        with self.assertRaises(PermissionError):
            ui.control(p, "kill")
        p["kernel"] = False
        with self.assertRaises(ValueError):
            ui.control(p, "affinity", [])
        self.control.assert_not_called()
        ui.control(p, "affinity", [0, 3])
        self.control.assert_not_called()
        ui.confirm()
        self.control.assert_called_once_with(p["pid"], p["start"], "affinity", [0, 3])

    def test_authentication_retry_is_a_second_explicit_choice(self):
        p = row()
        ui = Terminal(p)
        self.control.return_value = ["[Errno 13] Permission denied"]
        with patch.object(commands.shutil, "which", return_value="/usr/bin/pkexec"):
            ui.control(p, "nice", -5)
            ui.confirm()
            self.command.assert_not_called()
            self.assertIn("Authenticate", ui.pending[3])
            ui.confirm()
        args = self.command.call_args.args[0]
        self.assertEqual(args[0], "/usr/bin/pkexec")
        self.assertIn("--disable-internal-agent", args)
        self.assertIn(commands.PINNED_LAUNCHER, args)
        self.assertEqual(args[-5:], ["--control", str(p["pid"]), str(p["start"]), "nice", "-5"])

    def test_service_and_session_recheck_at_confirmation(self):
        ui = Terminal(row())
        service = {"unit": "example.service", "scope": "User", "active": "active", "pid": 2}
        ui.service(service, "stop")
        self.command.assert_not_called()
        with patch.object(commands, "services", return_value=([dict(service, pid=3)], [])):
            with self.assertRaises(RuntimeError):
                ui.confirm()
        session = {"sid": "3", "leader": 420, "started": 12, "name": "Test user"}
        ui.session(session, "terminate-session")
        with patch.object(commands, "sessions", return_value=[dict(session, started=18)]):
            with self.assertRaises(RuntimeError):
                ui.confirm()
        self.command.assert_not_called()
        with patch.object(commands, "services", return_value=([service], [])):
            ui.service(service, "restart")
            ui.confirm()
        args = self.command.call_args.args[0]
        self.assertIn("--user", args)
        self.assertEqual(args[-3:], ["restart", "--", "example.service"])

    def test_window_actions_revalidate_identity(self):
        p = row()
        ui = Terminal(p)
        window = dict(p, xid=45, verified=True)
        backend = Mock()
        with patch.dict(sys.modules, {"windows": backend}):
            ui.windows(window, "close")
            backend.window_action.assert_called_once_with(45, "close", expected=window)
            backend.validate_window.side_effect = RuntimeError("XID reused")
            with self.assertRaises(RuntimeError):
                ui.windows(window, "kill_tree")
            backend.validate_window.assert_called_once_with(45, window)
        self.assertIsNone(ui.pending)
        self.control.assert_not_called()


class LiveConfirmationTest(unittest.TestCase):
    def test_only_a_confirmed_disposable_tree_is_terminated(self):
        # family() creates a dedicated session and subreaps both processes,
        # including on failure. No signals are issued to the process group.
        with family(threaded=True) as (leader, child), patch.object(
            commands, "checked", side_effect=AssertionError("No authentication expected")
        ):
            target = identity(leader.pid)
            child_key = identity(child)
            self.assertEqual(os.getsid(leader.pid), leader.pid)
            self.assertEqual(os.getsid(child), leader.pid)
            self.assertNotEqual(os.getsid(0), leader.pid)
            self.assertEqual(
                {(p, tick) for p, tick, _ in commands.processes.tree(*target)}, {target, child_key}
            )

            # Even if a stale snapshot passes the UI guard, the backend must
            # reject the invalid tick before sending any real signal.
            stale = row(leader.pid, target[1] + 1)
            old = Terminal(stale)
            old.control(stale, "kill")
            old.confirm()
            self.assertTrue(old.errors)
            self.assertIsNone(leader.poll())

            p = row(*target)
            ui = Terminal(p, row(*child_key, ppid=leader.pid))
            ui.control(p, "kill_tree")
            prompt = "\n".join(ui.pending[1])
            self.assertIn(str(leader.pid), prompt)
            self.assertIn(str(child), prompt)
            self.assertIn("Unsaved", prompt)
            ui.pending = None  # Cancel
            self.assertIsNone(leader.poll())
            wait_for_state(leader.pid, "S")
            wait_for_state(child, "S")

            ui.control(p, "kill_tree")
            self.assertIsNone(leader.poll())
            ui.confirm()
            self.assertEqual(ui.errors, [])
            self.assertEqual(ui.refreshes, [True])
            self.assertEqual(leader.wait(timeout=2), -signal.SIGKILL)
            wait_for_state(child, "Z")
            status = os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT)
            self.assertEqual(status.si_code, os.CLD_KILLED)
            self.assertEqual(status.si_status, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
