"""Attribute each observed socket once, using the same roots as Applications."""

from collections import defaultdict


def _sum(sockets, field):
    values = [s[field] for s in sockets if s.get(field) is not None]
    return sum(values) if values else None


def aggregate(sockets, index, windows, membership):
    """Return all and non-local socket accounting. Never apportion interface totals.

    Groups cross process boundaries only via a verified desktop application.
    Outside those groups, keep servers and headless clients by PID/start time.
    A socket held by two distinct groups cannot be attributed to either.
    """
    labels = {}
    for w in windows:
        if w.get("root_pid") == w.get("pid") and w.get("verified") and w.get("app"):
            labels.setdefault(w["pid"], w["app"])
    buckets = defaultdict(list)
    seen = set()
    for s in sockets:
        if s["key"] in seen:
            continue
        seen.add(s["key"])
        roots = set()
        for pid, start in s["owners"]:
            p = index.get(pid)
            if (
                p is None
                or p.get("start") != start
                or p.get("kernel")
                or p.get("state") in ("X", "Z", "x")
            ):
                roots.add(None)
                continue
            owner = index.get(membership.get(pid, pid))
            roots.add((owner["pid"], owner["start"]) if owner is not None else None)
        key = next(iter(roots)) if len(roots) == 1 else None
        buckets[key].append(s)

    def collect(external):
        rows = []
        for key, observations in buckets.items():
            group = [s for s in observations if not (external and s["local"])]
            if not group:
                continue
            pid, start = key or (None, None)
            proc = index.get(pid, {})
            name = labels.get(pid) or proc.get("name") or "Unattributed"
            stream = [s for s in group if s["protocol"] == "TCP" and not s["listening"]]
            members = {p for s in group for p in s["owners"]}
            rx, tx = _sum(stream, "rx"), _sum(stream, "tx")
            total = rx + tx if rx is not None and tx is not None else None
            rows.append(
                dict(
                    id=key or ("unattributed",),
                    name=name,
                    pid=pid,
                    start=start,
                    user=proc.get("user"),
                    rx=rx,
                    tx=tx,
                    total=total,
                    tcp=len(stream),
                    listeners=sum(s["protocol"] == "TCP" and s["listening"] for s in group),
                    udp=sum(s["protocol"] == "UDP" for s in group),
                    members=len(members) if key else None,
                    received=_sum(stream, "received"),
                    sent=_sum(stream, "sent"),
                )
            )
        return rows

    return collect(False), collect(True)
