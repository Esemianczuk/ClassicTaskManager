"""Group network ownership by verified identities, never by process title."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app_usage import summarize_with_groups
from netapps import aggregate


def process(pid, ppid=1, **fields):
    return dict(pid=pid, ppid=ppid, start=pid * 10, name="client", uid=1000, exe="/opt/client", **fields)


def client(number, *pids, rx=4, tx=7, local=False, protocol="TCP", listener=False):
    return dict(
        key=(number,),
        owners=tuple((pid, pid * 10) for pid in pids),
        local=local,
        protocol=protocol,
        listening=listener,
        rx=rx,
        tx=tx,
        received=500,
        sent=100,
    )


class NetworkGrouping(unittest.TestCase):
    def setUp(self):
        self.index = {
            p["pid"]: p
            for p in (process(10), process(11, 10), process(12, 11), process(13, 11), process(14))
        }
        windows = [
            dict(xid=key, pid=pid, start=10 * pid, verified=True, app=app)
            for key, pid, app in [(1, 10, "Viewer"), (2, 10, "Viewer"), (3, 12, "Other")]
        ]
        self.w, self.groups = summarize_with_groups(windows, list(self.index.values()))

    def rows(self, *observations):
        return aggregate(observations, self.index, self.w, self.groups)

    def test_window_workers_grouped_once_and_distinct_heads(self):
        common = client(1, 10, 11)
        all_rows, external = self.rows(
            common, common, client(2, 13, local=True), client(3, 12), client(4, 14)
        )
        rows = {r["pid"]: r for r in all_rows}
        self.assertEqual(set(rows), {10, 12, 14})
        self.assertEqual(rows[10]["name"], "Viewer")
        self.assertEqual(rows[10]["tcp"], 2)
        self.assertEqual(rows[10]["total"], 22)
        self.assertEqual(rows[10]["members"], 3)
        self.assertEqual(rows[10]["received"], 1000)
        self.assertEqual(rows[12]["name"], "Other")
        self.assertEqual(rows[14]["name"], "client")
        self.assertEqual(sum(r["total"] for r in external), 33)

    def test_stale_unknown_and_shared_socket_has_no_action_target(self):
        self.index[14]["start"] = 123456
        rows, _ = self.rows(client(1, 10, 12), client(2), client(3, 14), client(4, 99), client(5, 10, 14))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total"], 55)
        self.assertIsNone(rows[0]["pid"])
        self.assertIsNone(rows[0]["start"])
        self.assertEqual(rows[0]["name"], "Unattributed")

    def test_udp_and_listener_counts_do_not_create_rates(self):
        rows, _ = self.rows(client(1, 11, protocol="UDP"), client(2, 10, listener=True))
        r = rows[0]
        self.assertEqual((r["tcp"], r["udp"], r["listeners"]), (0, 1, 1))
        for k in ("rx", "tx", "total", "received", "sent"):
            self.assertIsNone(r[k])
        rows, _ = self.rows(client(1, 11, rx=None, tx=None))
        self.assertIsNone(rows[0]["total"])
        rows, _ = self.rows(client(1, 11, rx=0, tx=0))
        self.assertEqual(rows[0]["total"], 0)

    def test_no_display_no_conflation_by_name(self):
        apps, groups = summarize_with_groups([], list(self.index.values()))
        rows, remote = aggregate([client(1, 11), client(2, 13, local=True)], self.index, apps, groups)
        self.assertEqual([r["id"] for r in rows], [(11, 110), (13, 130)])
        self.assertEqual([r["id"] for r in remote], [(11, 110)])
