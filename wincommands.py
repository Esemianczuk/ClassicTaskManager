"""Actions for wintop. Destructive commands always capture and revalidate their target."""

import json
import os
import shlex
import shutil
import subprocess
from collections import defaultdict
from functools import partial
from pathlib import Path

import processes
from columns import fmt
from elevation import PINNED_LAUNCHER
from system_info import services, sessions
from winlist import APPS, GPU, NET, PERF, PROC, SVC, USERS, identity, value
from winmon import process_info, resource_info, safe_command

SECTIONS = ("General", "Memory", "Threads", "Open Files")


def checked(args, timeout=20):
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(
            result.stdout.strip()[:1500] or f"{args[0]} exited with code {result.returncode}"
        )
    return result.stdout.strip()


def detached(command):
    command = command.strip()
    if not command:
        return
    path = os.path.expanduser(command)
    args = [path] if os.path.exists(path) else shlex.split(command)
    if not args:
        return
    args[0] = os.path.expanduser(args[0])
    if len(args) == 1 and (
        args[0].startswith(("https://", "http://", "file://", "mailto:"))
        or os.path.isdir(args[0])
        or (os.path.isfile(args[0]) and not os.access(args[0], os.X_OK))
    ):
        args.insert(0, "xdg-open")
    return subprocess.Popen(
        args,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def family_rows(root, snapshot, ascii=False):
    """Ancestors and the original process subtree. Never follow a reused root PID."""
    idx = snapshot["index"]
    target = idx.get(root["pid"])
    if not target or target["start"] != root["start"]:
        return []
    parents = []
    seen = {root["pid"]}
    child = target
    while (p := idx.get(child.get("ppid"))) and p["pid"] not in seen and p["start"] <= child["start"]:
        parents.append(p)
        seen.add(p["pid"])
        child = p
    children = defaultdict(list)
    for p in idx.values():
        children[p["ppid"]].append(p)
    pairs = [((False,) * min(i, 16), p) for i, p in enumerate(reversed(parents))]
    stack = [((False,) * min(len(parents), 16), target)]
    while stack:
        branches, p = stack.pop()
        pairs.append((branches, p))
        kids = [
            ch for ch in children[p["pid"]] if ch["start"] >= p["start"] and ch["pid"] not in seen
        ]
        for i, ch in enumerate(reversed(kids)):
            seen.add(ch["pid"])
            stack.append((branches[-15:] + (i > 0,), ch))

    def describe(branches, p):
        vertical = "| " if ascii else "│ "
        prefix = "".join(vertical if more else "  " for more in branches[:-1])
        if branches:
            prefix += "+-" if ascii else "├─" if branches[-1] else "└─"
        selected = ">" if p["pid"] == root["pid"] else " "
        label = prefix + p["name"]
        return f"{selected}{p['pid']:>8} {fmt(p.get('cpu'),'pct'):>7} {fmt(p.get('rss'),'size'):>10} {fmt(p.get('vram'),'size'):>10}  {label}"

    return [(describe(branches, p), p) for branches, p in pairs]


def service_control(row, action):
    now = next(
        (s for s in services()[0] if (s["scope"], s["unit"]) == (row["scope"], row["unit"])), None
    )
    if not now or (now["pid"], now["active"]) != (row["pid"], row["active"]):
        raise RuntimeError("Service state changed. Refresh and select the unit again.")
    args = ["/usr/bin/systemctl", "--no-pager", "--no-ask-password", "--no-block"]
    if row["scope"] == "User":
        args.append("--user")
    checked(args + [action, "--", row["unit"]])


def session_control(row, action):
    if not any(identity(USERS, s) == identity(USERS, row) for s in sessions()):
        raise RuntimeError("The selected login session changed.")
    checked(["/usr/bin/loginctl", "--no-ask-password", action, "--", row["sid"]])


class Commands:
    def copy_row(self):
        v = self.view
        row = v.item()
        if not row:
            return self.message("Select a row first.")
        if not (os.environ.get("DISPLAY") and shutil.which("xclip")):
            return self.error(
                "Clipboard copy requires X11 and xclip. Use Shift + mouse for terminal selection."
            )
        rows = (
            [r for r in v.rows if identity(APPS, r) in v.marked]
            if self.page == APPS and v.marked
            else [row]
        )
        text = "\n".join("\t".join(value(r, k, v.available[k][3]) for k in v.columns) for r in rows)
        subprocess.run(
            ["xclip", "-selection", "clipboard", "-in"],
            input=text,
            text=True,
            timeout=4,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        self.message(f"Copied {len(rows)} row(s) to the clipboard.")

    def new_task(self):
        def run(command):
            p = detached(command)
            if p:
                self.message(f"Started PID {p.pid}")
                self.request(True)

        self.prompt(
            "Create New Task",
            "Open a program, folder, file or URL. Quote arguments with spaces.",
            "",
            run,
        )

    def resources(self):
        pages = ("Disk I/O", "Volumes", "Connections")
        if self.page == NET:
            pages = ("Connections", "Disk I/O", "Volumes")

        def load(section):
            if section != "Disk I/O":
                return resource_info(self.snapshot, section)

            def activity(p):
                return (p.get("read_rate") or 0) + (p.get("write_rate") or 0)

            rows = sorted(
                (p for p in self.snapshot["processes"] if activity(p)), key=activity, reverse=True
            )
            if not rows:
                return ["No disk activity reported for individual processes."]
            return ["     PID       Read/s      Write/s        Total/s   Image Name"] + [
                f"{p['pid']:>8} {fmt(p['read_rate'],'rate'):>12} {fmt(p['write_rate'],'rate'):>12} {fmt(activity(p),'rate'):>14}   {p['name']}"
                for p in rows
            ]

        self.inspect("Resource Monitor", pages, load)

    def network_process(self, row, properties=False):
        if not row:
            return self.message("Select an application with the arrow keys.")
        if not row.get("pid") or row.get("start") is None:
            return self.message("No verified owner for these sockets.")
        try:
            process = self.process_row(row)
        except (ValueError, ProcessLookupError) as exc:
            return self.message(exc)
        if properties:
            return self.properties(process)
        self.go_pid(process["pid"], process["start"])

    def process_row(self, row):
        if not row or row.get("start") is None:
            raise ValueError("Select a verified process first.")
        p = self.snapshot["index"].get(row["pid"])
        if not p or p.get("start") != row["start"]:
            raise ProcessLookupError("The selected process has exited or its PID was reused.")
        return p

    def properties(self, row):
        p = self.process_row(row)

        def load(section):
            current = self.snapshot["index"].get(p["pid"])
            if not current or current["start"] != p["start"]:
                return ["The original process has exited."]
            return process_info(current, section)

        self.inspect(f"{p['name']} Properties  (PID {p['pid']})", SECTIONS, load)

    def tree(self, row=None):
        root = self.process_row(row or self.view.item())

        def build():
            return family_rows(root, self.snapshot, self.ascii)

        rows = build()
        selected = next((i for i, (_, p) in enumerate(rows) if p["pid"] == root["pid"]), 0)
        self.show_tree(root, rows, selected, build)

    def process_menu(self, row, point=None):
        p = self.process_row(row)

        def ctrl(op):
            return partial(self.control, p, op)

        targets = [
            ("End Process                         Del", ctrl("kill")),
            ("End Process Tree                    K", ctrl("kill_tree")),
            ("Request Termination (SIGTERM)", ctrl("terminate")),
            (
                "Resume" if p.get("state") in ("T", "t") else "Suspend",
                ctrl("resume" if p.get("state") in ("T", "t") else "suspend"),
            ),
            ("Set Priority...", lambda: self.priority(p)),
            ("Set Affinity...", lambda: self.affinity(p)),
            ("Show Process Tree                  F4", lambda: self.tree(p)),
        ]
        if self.page != PROC:
            targets.append(("Go To Process", lambda: self.go_pid(p["pid"], p["start"])))
        if p["ppid"] in self.snapshot["index"]:
            parent = self.snapshot["index"][p["ppid"]]
            targets.append(("Go To Parent", lambda: self.go_pid(parent["pid"], parent["start"])))
        if p.get("engine") and self.page != GPU:
            targets.append(("Go To GPU", lambda: self.go_gpu(p)))
        if any(s.get("pid") == p["pid"] for s in self.snapshot["services"]):
            targets.append(("Go To Service", lambda: self.goto(SVC, lambda s: s["pid"] == p["pid"])))
        if p.get("exe") and os.environ.get("DISPLAY"):
            targets.append(("Open File Location", lambda: detached(os.path.dirname(p["exe"]))))
        targets.append(("Properties                      Enter", lambda: self.properties(p)))
        self.menu(f"{p['name']}   PID {p['pid']}", targets, point, selected=len(targets) - 1)

    def priority(self, p):
        values = [
            ("High", -10),
            ("Above Normal", -5),
            ("Normal", 0),
            ("Below Normal", 5),
            ("Low", 10),
            ("Idle", 19),
        ]
        items = [
            (
                f"{'*' if level==p['nice'] else ' '} {name:<18} {level:>3}",
                partial(self.control, p, "nice", level),
            )
            for name, level in values
        ]
        self.menu(
            "Set Priority",
            items,
            selected=next((i for i, (_, v) in enumerate(values) if v == p["nice"]), 2),
        )

    def affinity(self, p):
        current = processes.get_affinity(p["pid"], p["start"])
        online = sorted(processes._online_cpus())
        self.checklist(
            "Processor Affinity",
            [(f"CPU {n}", n) for n in online],
            current,
            lambda ids: self.control(p, "affinity", ids),
            grid=True,
        )

    def control(self, row, op, value=None):
        p = self.process_row(row)
        pid, tick = p["pid"], p["start"]
        if p.get("kernel") or pid in processes._protected():
            raise PermissionError("This process is protected.")
        label = {
            "kill": "End Process",
            "kill_tree": "End Process Tree",
            "terminate": "Request Termination",
            "suspend": "Suspend",
            "resume": "Resume",
            "nice": "Change Priority",
            "affinity": "Set Affinity",
        }[op]
        detail = [f"{p['name']}   PID {pid}   {p['user'] or ''}"]
        if p.get("command"):
            detail.append(safe_command(p["command"])[:200])
        if op == "kill_tree":
            members = processes.tree(pid, tick)
            detail += [
                f"End all {len(members)} processes and any new descendants? Unsaved work will be lost.",
                "",
            ]
            detail.extend(f"{child:>8}  {name}" for child, born, name in members)
        elif op == "kill":
            detail.append("Force this process to close? Unsaved work will be lost.")
        elif op == "terminate":
            detail.append("Send SIGTERM? A program can handle or ignore the request.")
        elif op == "suspend":
            detail.append("Stop execution until resumed? Allocations stay in memory.")
        elif op == "affinity":
            if not value:
                raise ValueError("Select at least one processor.")
            detail.append("Apply to all threads on CPUs " + ", ".join(str(i) for i in value) + "?")
        elif op == "nice":
            detail.append(f"Set nice level to {value} for all threads?")
        if op in ("terminate", "kill", "kill_tree") and p.get("engine"):
            detail.insert(1, "This affects the entire process, including its GPU work.")

        def dispatch():
            args = (pid, tick, op, value)

            def done(errors):
                if not errors:
                    self.message(f"{label} requested for PID {pid}")
                else:
                    text = "\n".join(errors[:8])
                    if ("[Errno 1]" in text or "[Errno 13]" in text) and shutil.which("pkexec"):
                        cmd = [
                            "/usr/bin/pkexec",
                            "--disable-internal-agent",
                            "/usr/bin/python3",
                            "-I",
                            "-S",
                            "-B",
                            "-c",
                            PINNED_LAUNCHER,
                            str(Path(processes.__file__).resolve()),
                            "--control",
                            str(pid),
                            str(tick),
                            op,
                            json.dumps(value),
                        ]
                        self.ask(
                            "Access Denied",
                            [text, f"Retry {label} on PID {pid} with desktop authentication?"],
                            lambda: self.job(lambda: checked(cmd, 90)),
                            "Authenticate",
                        )
                    else:
                        self.error(text)
                self.request(True)

            self.job(lambda: processes.control(*args), done)

        if op == "resume":
            dispatch()
        else:
            self.ask(label, detail, dispatch, label)

    def service(self, r, action):
        self.ask(
            "Services",
            [
                f"{action.capitalize()} {r['scope'].lower()} service {r['unit']}?",
                "This may interrupt running programs.",
            ],
            lambda: self.job(lambda: service_control(r, action)),
            action.capitalize(),
        )

    def session(self, r, act):
        name = {"activate": "Switch To", "lock-session": "Lock", "terminate-session": "Log Off"}[act]
        text = [f"{name} {r['name']} (session {r['sid']})?"]
        if act == "terminate-session":
            text.append("All programs in that session will close. Unsaved work will be lost.")
        self.ask("Users", text, lambda: self.job(lambda: session_control(r, act)), name)

    def windows(self, row, act):
        from windows import arrange, validate_window, window_action

        if not row:
            return
        rows = [p for p in self.view.rows if identity(APPS, p) in self.view.marked]
        if act in ("cascade", "horizontal", "vertical"):
            if len(rows) < 2:
                raise ValueError("Mark at least two windows with Space.")
            arrange([p["xid"] for p in rows], act, expected=rows)
        elif act in ("goto", "tree", "kill", "kill_tree"):
            validate_window(row["xid"], row)
            p = self.process_row(row)
            if act == "goto":
                self.go_pid(p["pid"], p["start"])
            elif act == "tree":
                self.tree(p)
            else:
                self.control(p, act)
        else:
            for win in (
                rows
                if len(rows) > 1 and act in ("close", "minimize", "restore", "maximize")
                else [row]
            ):
                window_action(win["xid"], act, expected=win)
        self.request(True)

    def actions(self, point=None):
        r = self.view.item()
        if self.page == PERF:
            return self.cpu_menu(point)
        if self.page == GPU and not r:
            return self.gpu_menu(point)
        if self.page == NET:
            items = []
            if not self.adapters and r and r.get("pid") and r.get("start") is not None:
                items.extend(
                    [
                        ("Go To Process                J", partial(self.network_process, r)),
                        ("Properties               Enter", partial(self.network_process, r, True)),
                    ]
                )
            if r:
                items.append(("Row Details                  I", self.details))
            items.extend(
                [
                    ("Connections...               R", self.resources),
                    ("Select Columns...           F8", self.columns),
                    ("Applications / Adapters      N", partial(self.network_page, not self.adapters)),
                    (
                        self.checkitem("virtual", "Show Virtual Adapters")
                        if self.adapters
                        else self.checkitem("local", "Include Local / Loopback Traffic")
                    ),
                ]
            )
            return self.menu(self.title, items, point)
        if not r:
            return self.message("Select a row with the arrow keys.")
        if self.page in (PROC, GPU):
            return self.process_menu(r, point)
        if self.page == APPS:
            entries = [
                ("Switch To", "switch"),
                ("Bring To Front", "front"),
                ("Minimize", "minimize"),
                ("Maximize", "maximize"),
                ("Restore", "restore"),
                ("Go To Process", "goto"),
                ("Show Process Tree", "tree"),
                ("End Task", "close"),
                ("Force End Process...", "kill"),
                ("End Process Tree...", "kill_tree"),
            ]
            if len(self.view.marked) > 1:
                entries.extend(
                    [
                        ("Cascade", "cascade"),
                        ("Tile Horizontally", "horizontal"),
                        ("Tile Vertically", "vertical"),
                    ]
                )
            items = [(title, partial(self.windows, r, act)) for title, act in entries]
            items.insert(1, ("Application Totals", self.details))
        elif self.page == SVC:
            items = [
                (a.capitalize() + " Service...", partial(self.service, r, a))
                for a in (("stop", "restart") if r["active"] == "active" else ("start", "restart"))
            ]
            if r.get("pid"):
                items.insert(0, ("Go To Process", lambda: self.go_pid(r["pid"])))
        elif self.page == USERS:

            def show_user():
                self.options["all"] = True
                self.views[PROC].query = "uid:" + str(r["uid"])
                self.tab(PROC)
                self.view.choose(0)

            items = [
                ("Show Processes", show_user),
                ("Switch To...", partial(self.session, r, "activate")),
                ("Lock...", partial(self.session, r, "lock-session")),
                ("Log Off...", partial(self.session, r, "terminate-session")),
            ]
        else:
            items = [("Resource Monitor", self.resources), ("Select Columns", self.columns)]
        self.menu(self.title, items, point)
