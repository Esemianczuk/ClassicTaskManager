"""Exercise process controls against disposable child processes only."""

import ctypes
import os
import signal
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import processes as proc  # noqa: E402


def identity(pid):
    _, fields = proc._stat(f"/proc/{pid}")
    return pid, int(fields[19])


def wait_for_state(pid, state):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if proc._stat(f"/proc/{pid}")[1][0].decode() == state:
            return
        time.sleep(0.01)
    raise AssertionError(f"PID {pid} failed to enter state {state}")


@contextmanager
def child(script):
    with subprocess.Popen(
        [sys.executable, "-B", "-u", "-c", script],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as leader:
        try:
            yield leader
        finally:
            if leader.poll() is None:
                leader.kill()
            leader.wait(timeout=3)


@contextmanager
def family(threaded=False):
    # Reap the orphaned grandchild locally once the tree is killed.
    libc = ctypes.CDLL(None, use_errno=True)
    prior = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(prior), 0, 0, 0) or libc.prctl(36, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "Cannot set up child subreaper for test")
    descendant = None
    try:
        workers = (
            """import threading
for _ in range(3):
    threading.Thread(target=time.sleep, args=(30,), daemon=True).start()
"""
            if threaded
            else ""
        )
        leaf = "import time\n" + workers + "print('ready')\ntime.sleep(30)"
        with child(
            f"""
import subprocess, sys, time
p = subprocess.Popen([sys.executable, '-B', '-u', '-c', {leaf!r}], stdout=subprocess.PIPE)
assert p.stdout.readline().strip() == b'ready'
{workers}
print(p.pid)
time.sleep(30)
"""
        ) as leader:
            descendant = int(leader.stdout.readline())
            yield leader, descendant
    finally:
        try:
            if descendant:
                waited, _ = os.waitpid(descendant, os.WNOHANG)
                if not waited:
                    os.kill(descendant, signal.SIGKILL)
                    os.waitpid(descendant, 0)
        finally:
            libc.prctl(36, prior.value, 0, 0, 0)


class ProcessTests(unittest.TestCase):
    def test_sampler(self):
        monitor = proc.ProcessMonitor()
        first = next(row for row in monitor.sample() if row["pid"] == os.getpid())
        self.assertIsNone(first["cpu"])
        self.assertIsNone(first["read_rate"])
        second = next(row for row in monitor.sample() if row["pid"] == os.getpid())
        self.assertEqual(second["start"], identity(os.getpid())[1])
        self.assertEqual(second["ppid"], os.getppid())
        self.assertEqual(second["uid"], os.geteuid())
        self.assertEqual(second["session"], os.getsid(0))
        self.assertEqual(second["nice"], os.getpriority(os.PRIO_PROCESS, 0))
        self.assertEqual(second["exe"], os.readlink("/proc/self/exe"))
        self.assertGreater(second["rss"], 0)
        self.assertGreaterEqual(second["peak"], second["rss"])
        self.assertGreaterEqual(second["time"], first["time"])
        self.assertGreaterEqual(second["write_rate"], 0)
        self.assertTrue(0 <= second["cpu"] <= 100)
        self.assertFalse(second["kernel"])
        self.assertGreaterEqual(second["fds"], 1)
        self.assertLessEqual(second["started"], time.time() + 1)

    def test_protected_targets(self):
        # No real signal is sent, including on regression.
        with mock.patch.object(signal, "pidfd_send_signal") as send:
            for pid in (1, os.getpid(), os.getppid()):
                self.assertTrue(proc.control(*identity(pid), "kill"))
            send.assert_not_called()

    def test_stale_selection_and_exit(self):
        with child("import time;time.sleep(30)") as leader:
            pid, start = identity(leader.pid)
            self.assertTrue(proc.control(pid, start + 1, "kill_tree"))
            with self.assertRaises(OSError):
                proc.get_affinity(pid, start + 1)
            with self.assertRaises(OSError):
                proc.tree(pid, start + 1)
            self.assertIsNone(leader.poll())
            self.assertEqual(proc.control(pid, start, "kill"), [])
            self.assertEqual(leader.wait(timeout=2), -signal.SIGKILL)
            self.assertTrue(proc.control(pid, start, "kill"))

    def test_suspend_resume_and_terminate(self):
        with child("import time;time.sleep(30)") as leader:
            key = identity(leader.pid)
            wait_for_state(leader.pid, "S")
            self.assertEqual(proc.control(*key, "suspend"), [])
            wait_for_state(leader.pid, "T")
            self.assertEqual(proc.control(*key, "resume"), [])
            wait_for_state(leader.pid, "S")
            self.assertEqual(proc.control(*key, "terminate"), [])
            self.assertEqual(leader.wait(timeout=2), -signal.SIGTERM)

    def test_all_threads(self):
        with child(
            """
import threading, time
threading.Thread(target=time.sleep, args=(30,)).start()
print("ready")
time.sleep(30)
"""
        ) as leader:
            self.assertEqual(leader.stdout.readline().strip(), "ready")
            key = identity(leader.pid)
            cpus = proc.get_affinity(*key)
            nice = min(os.getpriority(os.PRIO_PROCESS, leader.pid) + 1, 19)
            self.assertTrue(proc.control(*key, "affinity", []))
            self.assertTrue(proc.control(*key, "nice", 34))
            self.assertEqual(proc.control(*key, "nice", nice), [])
            self.assertEqual(proc.control(*key, "affinity", cpus[:1]), [])
            tids = os.listdir(f"/proc/{leader.pid}/task")
            self.assertEqual(len(tids), 2)
            for tid in tids:
                self.assertEqual(os.getpriority(os.PRIO_PROCESS, int(tid)), nice)
                self.assertEqual(os.sched_getaffinity(int(tid)), {cpus[0]})

    def test_tree_kill(self):
        with family() as (leader, descendant):
            key = identity(leader.pid)
            self.assertEqual([p for p, _, _ in proc.tree(*key)], [leader.pid, descendant])
            self.assertEqual(proc.control(*key, "kill_tree"), [])
            self.assertEqual(leader.wait(timeout=2), -signal.SIGKILL)
            wait_for_state(descendant, "Z")

    def test_thread_barrier_precedes_final_scan(self):
        with family(threaded=True) as (leader, descendant):
            key = identity(leader.pid)
            workers = {
                f"/proc/{pid}/task/{tid}"
                for pid in (leader.pid, descendant)
                for tid in os.listdir(f"/proc/{pid}/task")
                if int(tid) != pid
            }
            self.assertEqual(len(workers), 6)
            observed, scans = set(), []
            read_stat, scan = proc._stat, proc.tree

            def observe(path):
                name, fields = read_stat(path)
                if path in workers and fields[0] == b"T":
                    observed.add(path)
                return name, fields

            def rescan(*args):
                scans.append(observed.copy())
                return scan(*args)

            with mock.patch.object(proc, "_stat", observe), mock.patch.object(proc, "tree", rescan):
                self.assertEqual(proc.control(*key, "kill_tree"), [])
            self.assertEqual(scans[-1], workers)
            self.assertEqual(leader.wait(timeout=2), -signal.SIGKILL)
            wait_for_state(descendant, "Z")

    def test_blocked_worker_aborts_tree_and_restores_groups(self):
        with family(threaded=True) as (leader, descendant):
            key = identity(leader.pid)
            tid = next(t for t in os.listdir(f"/proc/{descendant}/task") if int(t) != descendant)
            blocked = f"/proc/{descendant}/task/{tid}"
            read_stat = proc._stat
            observed = []

            def simulate_wait(path):
                name, fields = read_stat(path)
                if path == blocked:
                    observed.append(fields[0])
                    fields[0] = b"D"
                return name, fields

            with mock.patch.object(proc, "_stat", simulate_wait), mock.patch.object(
                proc, "_STOP_TIMEOUT", 0.3
            ):
                errors = proc.control(*key, "kill_tree")
            self.assertIn("No kill signals sent", str(errors))
            self.assertTrue(observed)
            wait_for_state(leader.pid, "S")
            wait_for_state(descendant, "S")
            self.assertIsNone(leader.poll())

    def test_permission_failure_restores_only_our_stops(self):
        for stopped in (False, True):
            with self.subTest(stopped=stopped), family() as (leader, descendant):
                key = identity(leader.pid)
                if stopped:
                    self.assertEqual(proc.control(*key, "suspend"), [])
                    wait_for_state(leader.pid, "T")
                original = os.pidfd_open

                def mock_open(pid):
                    if pid == descendant:
                        raise PermissionError("Denied during test")
                    return original(pid)

                with mock.patch.object(os, "pidfd_open", side_effect=mock_open):
                    errors = proc.control(*key, "kill_tree")
                self.assertIn("Denied during test", str(errors))
                wait_for_state(leader.pid, "T" if stopped else "S")
                self.assertIsNone(leader.poll())


if __name__ == "__main__":
    unittest.main()
