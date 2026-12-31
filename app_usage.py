"""Associate verified X11 windows with process-tree resource totals.

The same totals can appear on several windows of one application. A terminal
includes jobs below its shells, but a separately windowed application launched
from a shell gets its own group. No lookup by process name is performed.
"""

from collections import Counter, defaultdict

_EMPTY = {
    "cpu": None,
    "rss": None,
    "gpu": None,
    "vram": None,
    "members": 0,
    "root_pid": None,
    "root_start": None,
}


def _index(processes):
    """Only use live, unambiguous process identities from this sample."""
    index = {}
    ambiguous = set()
    for row in processes:
        pid, start = row.get("pid"), row.get("start")
        if type(pid) is not int or pid <= 0 or type(start) is not int or start < 0:
            continue
        if pid in index and start != index[pid]["start"]:
            ambiguous.add(pid)
        index[pid] = row
    return {
        pid: row
        for pid, row in index.items()
        if pid not in ambiguous
        and not row.get("kernel")
        and row.get("state") not in ("Z", "X", "x")
    }


def _same_app(root, child, classes):
    # A common executable alone would also match unrelated scripts and
    # desktop apps hosted by the same runtime. Only join descendant owners.
    if not root.get("exe") or root["exe"] != child.get("exe"):
        return False
    for key in ("uid", "session"):
        if (
            root.get(key) is not None
            and child.get(key) is not None
            and root[key] != child[key]
        ):
            return False
    left, right = classes[root["pid"]], classes[child["pid"]]
    return not left or not right or not left.isdisjoint(right)


def _groups(index, classes):
    """Walk each process once, switching groups at distinct window owners."""
    children = defaultdict(list)
    queue = []
    for pid, row in index.items():
        parent = index.get(row.get("ppid"))
        if parent is None or parent["start"] > row["start"] or parent["pid"] == pid:
            queue.append((pid, None))
        else:
            children[parent["pid"]].append(pid)

    groups = defaultdict(list)
    owners = {}
    for pid, group in queue:
        if pid in classes:
            if group is None or not _same_app(index[group], index[pid], classes):
                group = pid
            owners[pid] = group
        if group is not None:
            groups[group].append(index[pid])
        queue.extend((child, group) for child in children.get(pid, ()))

    # A malformed same-tick parent cycle has no root. Do not infer ownership
    # through it, but keep direct readings for any verified window owners.
    for pid in classes.keys() - owners.keys():
        groups[pid] = [index[pid]]
        owners[pid] = pid
    return groups, owners


def _totals(root, rows, window_count):
    count = len(rows)
    result = {"members": count, "root_pid": root["pid"], "root_start": root["start"]}
    label = "descendant" if count == 2 else "descendants"
    notes = [
        f"Process {root['pid']} and {count - 1} {label}."
        if count != 1
        else f"Process {root['pid']} only."
    ]
    if window_count > 1:
        notes.append(
            f"These totals are repeated on all {window_count} windows in this group."
        )
    if count > 1:
        notes.append(
            "Other windowed applications are separate. Shared memory can count more than once."
        )

    # A process without a known GPU context is not a missing GPU sample.
    clients = [
        r
        for r in rows
        if r.get("engine") or r.get("gpu") is not None or r.get("vram") is not None
    ]
    partial = []
    for key, label in (
        ("cpu", "CPU"),
        ("rss", "RAM"),
        ("gpu", "GPU"),
        ("vram", "GPU memory"),
    ):
        source = clients if key in ("gpu", "vram") else rows
        values = [r[key] for r in source if r.get(key) is not None]
        value = sum(values) if values else None
        if value is not None and key in ("cpu", "gpu"):
            value = min(100.0, value)
        result[key] = value
        if 0 < len(values) < len(source):
            partial.append(f"{label} ({len(values)} of {len(source)})")
    if result["gpu"] is not None:
        notes.append("GPU estimates summed process SM activity, capped at 100%.")
    if partial:
        notes.append("Partial readings for " + ", ".join(partial) + ".")
    result["usage_tip"] = "\n".join(notes)
    return result


def summarize(windows, processes):
    """Return new window rows in input order, preserving each action target.

    Each verified owner includes its live descendants until another verified
    owner starts a different application. Related owners can share totals when
    executable paths match and known window classes, user and session agree.
    Independent process trees remain separate. Byte counts sum reported RSS
    and merged GPU allocations. Percentages sum available per-process samples
    up to 100%. An absent metric stays None, including on the first CPU poll.
    """
    return summarize_with_groups(windows, processes)[0]


def summarize_with_groups(windows, processes):
    """Return the window rows and a PID-to-application map from one process sample."""
    result = [dict(window) for window in windows]
    if not result:
        return result, {}
    index = _index(processes)
    classes = defaultdict(set)
    valid = []
    for window in result:
        pid = window.get("pid")
        proc = index.get(pid)
        if window.get("verified") is not True or type(pid) is not int:
            reason = "X11 could not verify a local process for this window."
        elif (
            proc is None
            or type(window.get("start")) is not int
            or proc["start"] != window["start"]
        ):
            reason = "The window owner did not match a live process in this sample."
        else:
            labels = classes[pid]
            if window.get("app"):
                labels.add(window["app"].casefold())
            valid.append(window)
            continue
        window.update(_EMPTY, usage_tip=reason)

    membership = {}
    if valid:
        groups, owners = _groups(index, classes)
        membership = {row["pid"]: root for root, members in groups.items() for row in members}
        counts = Counter(owners[w["pid"]] for w in valid)
        totals = {
            pid: _totals(index[pid], members, counts[pid])
            for pid, members in groups.items()
        }
        for window in valid:
            window.update(totals[owners[window["pid"]]])
    return result, membership
