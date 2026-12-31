#!/usr/bin/python3
"""wintop — Classic Task Manager in a terminal."""
import argparse
import curses
import locale
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial

from columns import size
from temperatures import band
from wincanvas import Canvas, fit, palette
from wincommands import Commands
from winlist import (
    ADAPTERS,
    APPS,
    DISKS,
    GPU,
    NET,
    PERF,
    PROC,
    SVC,
    TABS,
    USERS,
    View,
    records,
    value,
)
from winmon import Monitor
from winplots import Plots
from winpopup import Dialogs, HighlightedValue

SHORT = ("Apps", "Processes", "Services", "Perf", "Network", "Users", "GPU", "Drives")
SPEEDS = {0.5: "High", 1: "Normal", 4: "Low"}
KEYS = {
    curses.KEY_UP: "up",
    curses.KEY_DOWN: "down",
    curses.KEY_LEFT: "left",
    curses.KEY_RIGHT: "right",
    curses.KEY_NPAGE: "pgdn",
    curses.KEY_PPAGE: "pgup",
    curses.KEY_HOME: "home",
    curses.KEY_END: "end",
    curses.KEY_BACKSPACE: "backspace",
    curses.KEY_DC: "delete",
    curses.KEY_ENTER: "enter",
    curses.KEY_BTAB: "backtab",
    curses.KEY_SDC: "K",
    "\t": "tab",
    "\n": "enter",
    "\r": "enter",
    "\x1b": "esc",
    "\b": "backspace",
    "\x7f": "backspace",
    **{curses.KEY_F0 + i: f"f{i}" for i in range(1, 13)},
}
HELP = [
    "1–8 or Tab / Shift+Tab   Switch views",
    "Arrows, PgUp/Dn, Home/End   Select a row or scroll the columns",
    "Enter   Open properties, switch to a window or show view actions",
    "Right-click / F9 / a   Actions for the selected row or graph",
    "F2 / Ctrl+N   Create New Task     F4 / t   Process Tree",
    "F3 / /   Filter by text, pid:123, ppid:123 or uid:1000",
    "F5   Refresh now     F7 / p   Pause or resume sampling",
    "F6 / s   Sort by column. Choose it again to reverse the order.",
    "F8   Select columns     r   Open Resource Monitor",
    "Del   End task or process     K   End process tree",
    "Space   Mark windows on Applications or pause on other tabs",
    "c   Toggle all logical CPUs     k   Overlay kernel time",
    "h   Show available hardware temperatures",
    "5 Networking   n Applications / Adapters   l Include local traffic",
    "Network applications   j Go to process   Enter Properties   r Connections",
    "i   Inspect row details and application totals     y   Copy row",
    "z or double-click a graph   Expand graphs. Esc restores the table.",
    "g   Select GPU     f / o / v   File, Options, View menus",
    "Esc   Cancel or clear a filter     q / F10   Quit",
    "Use Shift with the mouse for terminal text selection.",
]
NOTES = [
    "CPU percentages use the whole machine. GHz is sampled per logical CPU.",
    "GPU usage, memory controller, encoder and decoder come from NVML.",
    "Unavailable counters are shown as dashes. GPU actions affect the whole process.",
    "Applications group related processes. Shared memory can appear in multiple RSS totals.",
    "Drive active time and queue depth use kernel disk statistics. I/O pressure is system-wide.",
    "Application rates measure TCP only. UDP shows socket counts, not bandwidth.",
    "Received and sent bytes are totals for current TCP sockets. Closed sockets drop out.",
    "Temperature colors are visual guides, not hardware alarms.",
    "On SSH and text consoles, window management requires access to your X11 desktop.",
    "Services and sessions depend on D-Bus. Authorization follows the current user.",
    "Some command arguments, paths and window titles may contain private information.",
]


def percent(x):
    return "—" if x is None else f"{x:.0f}%"


class Wintop(Commands, Dialogs):
    def __init__(self, page=PROC, ascii=False, interval=1, logical=False):
        self.adapters = page == ADAPTERS
        if self.adapters:
            page = NET
        self.page, self.ascii, self.interval = page, ascii, interval
        self.views = [View(i) for i in range(len(TABS))]
        self.adapter_view = View(ADAPTERS)
        self.plots = Plots(ascii)
        self.options = dict(
            all=True,
            kernel_threads=False,
            virtual=False,
            local=True,
            device=0,
            per_core=logical,
            kernel=False,
        )
        self.snapshot = {}
        self.paused = self.finished = self.compact = False
        self.dirty = True
        self.notice = ""
        self.expires = 0
        self.next_refresh = 0
        self.pending = None
        self.force = False
        self.source = None
        self.jobs = []
        self.last_click = None
        self.sample_error = ""

    @property
    def view(self):
        if self.page == NET and self.adapters:
            return self.adapter_view
        return self.views[self.page]

    @property
    def title(self):
        if self.page == NET:
            return "Networking - " + ("Adapters" if self.adapters else "Applications")
        return TABS[self.page]

    @property
    def speed(self):
        return "Paused" if self.paused else SPEEDS.get(self.interval, f"{self.interval:g}s")

    def message(self, s):
        self.notice = str(s)
        self.expires = time.monotonic() + 4
        self.dirty = True

    def repopulate(self, first=False):
        if self.snapshot and self.page != PERF:
            self.view.update(records(self.view.page, self.snapshot, self.options), first)

    def apply(self, s):
        initial = not self.snapshot
        self.snapshot = s
        self.options["device"] %= max(1, len(s["gpus"]))
        self.plots.sample(s)
        for v in (*self.views, self.adapter_view):
            if v.page != PERF:
                # Keep CPU and application TCP lists at the top until selected.
                first = initial and v.page not in (PROC, NET)
                v.update(records(v.page, s, self.options), first)
        self.refresh_dialog()
        self.dirty = True

    def read(self, force=False):
        # All calls to XCB, D-Bus and NVML for sampling stay on one worker.
        if self.source is None:
            self.source = Monitor()
        return self.source.sample(force)

    def request(self, force=False):
        self.force |= force
        self.next_refresh = 0

    def job(self, fn, done=None, silent=False):
        self.jobs.append((self.actions_pool.submit(fn), done, silent))
        if not silent:
            self.message("Working...")

    def tick(self):
        now = time.monotonic()
        if self.notice and now >= self.expires:
            self.notice = ""
            self.dirty = True
        if self.pending and self.pending.done():
            f, self.pending = self.pending, None
            try:
                data = f.result()
            except Exception as exc:
                self.sample_error = f"Sampling failed: {exc}"
                self.dirty = True
            else:
                self.sample_error = ""
                self.apply(data)
        if not self.pending and (self.force or (not self.paused and now >= self.next_refresh)):
            self.pending = self.reader.submit(self.read, self.force)
            self.next_refresh = now + self.interval
            self.force = False
        for entry in self.jobs[:]:
            f, done, silent = entry
            if not f.done():
                continue
            self.jobs.remove(entry)
            self.dirty = True
            try:
                value = f.result()
                if done:
                    done(value)
                elif not silent:
                    self.message(value or "Request completed")
                    self.request(True)
            except Exception as e:
                self.error(e)

    def tab(self, page):
        if self.page != page % len(TABS):
            self.compact = False
        self.page = page % len(TABS)
        if self.page == NET:
            self.adapters = False
        self.repopulate()
        self.notice = ""
        self.dirty = True

    def network_page(self, adapters):
        self.adapters = adapters
        self.last_click = None
        self.notice = ""
        self.repopulate()
        self.dirty = True

    def goto(self, page, predicate):
        self.tab(page)
        self.view.query = ""
        self.repopulate()
        idx = next((i for i, row in enumerate(self.view.rows) if predicate(row)), -1)
        self.view.choose(idx)
        if idx < 0:
            self.message("That entry is no longer available.")

    def go_pid(self, pid, start=None):
        p = self.snapshot["index"].get(pid)
        if p and start is not None and p["start"] != start:
            raise ProcessLookupError("Process identity has changed.")
        self.options["all"] = True
        if p and p.get("kernel"):
            self.options["kernel_threads"] = True
        self.goto(PROC, lambda r: r["pid"] == pid)

    def go_gpu(self, p):
        self.options["device"] = next(
            (i for i, g in enumerate(self.snapshot["gpus"]) if p["pid"] in g["processes"]), 0
        )
        self.goto(GPU, lambda r: (r["pid"], r.get("start")) == (p["pid"], p["start"]))

    def toggle(self, key):
        self.options[key] = not self.options[key]
        if key in ("local", "virtual") and self.snapshot:
            v = self.views[NET] if key == "local" else self.adapter_view
            v.update(records(v.page, self.snapshot, self.options))
            if v.page == ADAPTERS and v.rows and not v.item():
                v.choose(0)
            return
        self.repopulate()

    def pause(self):
        self.paused = not self.paused
        if not self.paused:
            self.request()

    def set_speed(self, value):
        self.paused = value is None
        if not self.paused:
            self.interval = value
            self.request()

    def speeds(self):
        self.menu(
            "Update Speed",
            [(f"{s}   ({n:g} s)", partial(self.set_speed, n)) for n, s in SPEEDS.items()]
            + [("Paused", partial(self.set_speed, None))],
            selected=(
                3 if self.paused else next((i for i, n in enumerate(SPEEDS) if n == self.interval), 1)
            ),
        )

    def refresh_now(self):
        self.request(True)
        self.message("Refreshing...")

    def cpu_menu(self, point=None):
        def change(value):
            self.options["per_core"] = value

        self.menu(
            "CPU History",
            [
                (("[x] " if self.options["per_core"] == val else "[ ] ") + name, partial(change, val))
                for val, name in [(False, "One Graph, All CPUs"), (True, "One Graph Per Logical CPU")]
            ]
            + [self.checkitem("kernel", "Show Kernel Times")],
            point,
            int(self.options["per_core"]),
        )

    def device(self, i):
        self.options["device"] = i
        self.tab(GPU)
        self.repopulate(True)

    def gpu_menu(self, point=None):
        devices = self.snapshot.get("gpus", [])
        if not devices:
            return self.error(self.snapshot.get("gpu_error") or "No NVIDIA device detected.")
        self.menu(
            "Select GPU",
            [
                (f"GPU {d['index']}   {d['name']}", partial(self.device, i))
                for i, d in enumerate(devices)
            ],
            point,
            self.options["device"],
        )

    def checkitem(self, key, name):
        return (("[x] " if self.options[key] else "[ ] ") + name, partial(self.toggle, key))

    def options_menu(self):
        self.menu(
            "Options",
            [
                self.checkitem("all", "Show Processes From All Users"),
                self.checkitem("kernel_threads", "Show Kernel Threads"),
                self.checkitem("virtual", "Show Virtual Adapters"),
                self.checkitem("local", "Include Local / Loopback Traffic"),
                self.checkitem("kernel", "Show Kernel Times"),
                ("Update Speed...", self.speeds),
            ],
            (7, 2),
        )

    def view_menu(self):
        items = [
            ("Refresh Now                 F5", self.refresh_now),
            ("Update Speed...", self.speeds),
            ("Resume" if self.paused else "Pause", self.pause),
        ]
        if self.page != PERF:
            items.extend(
                [
                    ("Filter...                   F3", self.search),
                    ("Sort By...                  F6", self.sort_menu),
                    ("Select Columns...           F8", self.columns),
                ]
            )
        if self.page != PERF:
            items.extend(
                [
                    ("Row Details                  I", self.details),
                    ("Copy Row                     Y", self.copy_row),
                ]
            )
        if self.page in (PERF, GPU, NET, DISKS):
            items.append(("Expand Graphs                Z", self.zoom))
        if self.page == PERF:
            items.append(("CPU History...", self.cpu_menu))
        if self.page == GPU:
            items.append(("Select GPU...", self.gpu_menu))
        if self.page == NET:
            items.append(
                ("Applications / Adapters      N", partial(self.network_page, not self.adapters))
            )
        if self.page == PERF and self.snapshot.get("temperatures"):
            items.append(("Temperatures                 H", self.temperatures))
        self.menu("View", items + [("Resource Monitor             R", self.resources)], (17, 2))

    def file_menu(self):
        self.menu(
            "File",
            [
                ("New Task (Run...)        F2", self.new_task),
                ("Exit                    F10", self.quit),
            ],
            (1, 2),
        )

    def sort_menu(self):
        if self.page == PERF:
            return self.cpu_menu()
        v = self.view
        items = [
            (
                v.available[k][1] + (("  ▼" if v.desc else "  ▲") if v.key == k else ""),
                partial(v.sort, k),
            )
            for k in v.columns
        ]
        self.menu("Sort By", items, selected=v.columns.index(v.key) if v.key in v.columns else 0)

    def columns(self):
        if self.page == PERF:
            return self.cpu_menu()
        v = self.view

        def apply(keys):
            keys = [key for key in keys if key in v.available]
            if not keys:
                raise ValueError("Choose at least one column.")
            v.columns = keys
            v.left = 0
            if v.key not in keys:
                v.sort(keys[0])

        self.checklist(
            "Select Columns", [(col[1], k) for k, col in v.available.items()], v.columns, apply
        )

    def search(self):
        if self.page == PERF:
            self.tab(PROC)
        v = self.view

        def update(text):
            v.query = text.strip()
            self.repopulate(True)

        self.prompt(
            "Filter " + self.title,
            "Find text or use pid:123, ppid:123 or uid:1000. Esc clears an active filter.",
            v.query,
            update,
        )

    def show_help(self):
        def content(section):
            if section == "Keyboard":
                return HELP
            if section == "Counters":
                return NOTES
            s = self.snapshot
            return [
                "wintop   /   Classic Task Manager for Linux",
                "GNU General Public License v3",
                "",
                self.sample_error,
                s.get("window_error"),
                s.get("gpu_error"),
                *s.get("warnings", []),
            ]

        self.inspect(
            "wintop Help",
            ("Keyboard", "Counters", "About"),
            lambda page: [s for s in content(page) if s],
        )

    def quit(self):
        self.finished = True

    def details(self):
        v = self.view
        row = v.item()
        if not row:
            return self.message("Select a row first.")
        target = v.cursor

        def show(page):
            idx = v.positions.get(target)
            if idx is None:
                return ["The selected entry has gone away."]
            r = v.rows[idx]
            lines = r.get("usage_tip", "").splitlines()
            if lines:
                lines.append("")
            return lines + [
                f"{label:<20}  {value(r,k,kind)}"
                for k, label, _, kind in v.available.values()
                if kind != "temperature" or r.get(k) is not None
            ]

        self.inspect(self.title + "  -  Details", ("Details",), show)

    def zoom(self):
        if self.page in (PERF, GPU, NET, DISKS):
            self.compact = not self.compact

    def temperatures(self):
        if not self.snapshot.get("temperatures"):
            return self.message("No temperature readings available.")

        def sensors(_):
            rows = []
            for sensor in self.snapshot.get("temperatures", ()):
                temp = sensor["celsius"]
                number = f"{temp:.1f}"
                unit = "C" if self.ascii else "°C"
                label = unit.ljust(max(2, 10 - len(number))) + sensor["name"]
                if sensor.get("source"):
                    label += "   " + sensor["source"]
                if sensor.get("age") is not None:
                    label += f"   cached {sensor['age']} s ago"
                rows.append(HighlightedValue(number, band(temp) + "_paper", label))
            return rows or ["No temperature readings available."]

        self.inspect("Temperatures", ("All Sensors",), sensors, immediate=True)

    def open_row(self):
        row = self.view.item()
        if self.page == APPS and row:
            self.windows(row, "switch")
        elif self.page in (PROC, GPU) and row:
            self.properties(row)
        elif self.page == NET and not self.adapters:
            self.network_process(row, properties=True)
        elif self.page in (DISKS, NET):
            self.resources()
        else:
            self.actions()

    def end(self, tree=False):
        row = self.view.item()
        if not row:
            return self.message("Select a row first.")
        if self.page == APPS:
            self.windows(row, "kill_tree" if tree else "close")
        elif self.page in (PROC, GPU):
            self.control(row, "kill_tree" if tree else "kill")

    def keys(self, key):
        if self.popup:
            return self.dialog_key(key)
        if key == "h":
            return self.temperatures()
        if self.page == NET:
            if key == "n":
                return self.network_page(not self.adapters)
            if key == "l" and not self.adapters:
                return self.toggle("local")
            if key == "j" and not self.adapters:
                return self.network_process(self.view.item())
        if self.compact:
            if key in ("z", "esc"):
                self.compact = False
                return
            if key in ("a", "f9", "enter"):
                return (
                    self.cpu_menu()
                    if self.page == PERF
                    else self.gpu_menu() if self.page == GPU else self.view_menu()
                )
            if key not in (
                "q",
                "f10",
                "f5",
                "p",
                "f7",
                " ",
                "?",
                "f1",
                "k",
                "c",
                "g",
                "tab",
                "backtab",
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "7",
                "8",
                "up",
                "down",
            ):
                return
            if key in ("up", "down") and self.page not in (NET, DISKS):
                return
        v = self.view
        move = {
            "up": -1,
            "down": 1,
            "pgup": -v.height,
            "pgdn": v.height,
            "home": -len(v.rows),
            "end": len(v.rows) + 1,
        }
        if key in ("q", "f10"):
            self.quit()
        elif key == "tab" or key == "backtab":
            self.tab(self.page + (1 if key == "tab" else -1))
        elif len(key) == 1 and key in "12345678":
            self.tab(int(key) - 1)
        elif key in move and self.page != PERF:
            v.move(move[key])
        elif key in ("left", "right") and self.page != PERF:
            v.left += 1 if key == "right" else -1
        elif key == "esc":
            if not v.query and v.page in (PROC, NET):
                v.choose(-1)
                v.top = 0
            if v.query:
                v.query = ""
                self.repopulate()
            v.marked.clear()
        elif key == " " and self.page == APPS:
            if v.cursor:
                v.marked ^= {v.cursor}
        elif key == "c":
            self.tab(PERF)
            self.toggle("per_core")
        elif key == "k":
            self.tab(PERF)
            self.toggle("kernel")
        elif key in ("delete", "K"):
            self.end(key == "K")
        elif key in ("f4", "t") and self.page in (APPS, PROC, GPU):
            self.tree()
        else:
            fn = {
                "f1": self.show_help,
                "?": self.show_help,
                "f2": self.new_task,
                "\x0e": self.new_task,
                "f3": self.search,
                "/": self.search,
                "\x06": self.search,
                "f5": self.refresh_now,
                "f6": self.sort_menu,
                "s": self.sort_menu,
                "f7": self.pause,
                "p": self.pause,
                " ": self.pause,
                "f8": self.columns,
                "f9": self.actions,
                "a": self.actions,
                "enter": self.open_row,
                "f": self.file_menu,
                "o": self.options_menu,
                "v": self.view_menu,
                "i": self.details,
                "y": self.copy_row,
                "z": self.zoom,
                "g": self.gpu_menu,
                "r": self.resources,
            }.get(key)
            if fn:
                fn()

    def mouse(self, c):
        _, x, y, _, buttons = curses.getmouse()
        if buttons & (curses.BUTTON4_PRESSED | curses.BUTTON5_PRESSED):
            for _ in range(3):
                self.keys("up" if buttons & curses.BUTTON4_PRESSED else "down")
            return
        right = bool(buttons & curses.BUTTON3_PRESSED)
        if not (right or buttons & curses.BUTTON1_PRESSED):
            return
        hit = c.at(x, y)
        if self.popup:
            if hit and not right:
                hit[1]()
            elif not hit and self.popup["kind"] == "menu":
                self.dismiss()
            return
        if not hit:
            return
        kind, arg = hit
        if kind == "call" and not right:
            arg()
        if kind == "sort":
            self.columns() if right else self.view.sort(arg)
        if kind == "row":
            self.view.choose(arg)
            now = time.monotonic()
            here = (self.page, self.view.cursor)
            if right:
                self.actions((x, y))
            elif self.last_click and self.last_click[0] == here and now - self.last_click[1] < 0.4:
                self.open_row()
            self.last_click = (here, now) if not right else None
        if kind == "plot":
            now = time.monotonic()
            target = ("plot", self.page)
            if right:
                arg((x, y))
            elif self.last_click and self.last_click[0] == target and now - self.last_click[1] < 0.4:
                self.zoom()
            self.last_click = (target, now) if not right else None

    def header(self, c):
        c.fill(0, 0, c.w, 1, " ", "title")
        c.text(1, 0, c.glyph("▂▆▃", "|^|"), "title_icon")
        c.text(5, 0, "wintop", "title")
        c.text(13, 0, "Task Manager", "title_dim")
        c.text(c.w - 15, 0, time.strftime("%H:%M:%S"), "title_dim")
        c.text(c.w - 4, 0, "[x]", "button")
        c.hit(c.w - 4, 0, 3, 1, ("call", self.quit))
        left = 1
        for name, fn in [
            ("File", self.file_menu),
            ("Options", self.options_menu),
            ("View", self.view_menu),
            ("Windows" if self.page == APPS else "Actions", self.actions),
            ("Help", self.show_help),
        ]:
            c.text(left, 1, " " + name + " ", "face")
            c.hit(left, 1, len(name) + 2, 1, ("call", fn))
            left += len(name) + 3
        label = ("Update Speed  " if c.w >= 72 else "") + self.speed + " ▼"
        c.text(c.w - len(label) - 2, 1, label, "warning" if self.paused else "blue")
        c.hit(c.w - len(label) - 2, 1, len(label) + 1, 1, ("call", self.speeds))
        names = (
            TABS
            if c.w >= 97
            else SHORT if c.w >= 77 else ("Apps", "Proc", "Svc", "CPU", "Net", "User", "GPU", "Disk")
        )
        labels = [str(i + 1) + " " + s for i, s in enumerate(names)]
        extra = c.w - 2 - sum(len(s) + 1 for s in labels)
        left = 1
        for i, s in enumerate(labels):
            n = len(s) + max(0, min(4, extra // 8 + int(i < extra % 8)))
            c.text(left, 2, s.center(n), "tab" if self.page == i else "face")
            c.hit(left, 2, n, 1, ("call", partial(self.tab, i)))
            c.text(left + n, 2, "│", "shade")
            left += n + 1

    def network_tabs(self, c, x, y, w):
        left = x
        for adapters, name in ((False, "Applications"), (True, "Adapters")):
            active = self.adapters == adapters
            text = f"[ {name} ]" if active else f"  {name}  "
            c.text(left, y, text, "tab" if active else "face")
            c.hit(left, y, len(text), 1, ("call", partial(self.network_page, adapters)))
            left += len(text) + 1
        if self.adapters:
            option = "virtual"
            text = "Virtual adapters" if w < 70 else "Show virtual adapters"
        else:
            option = "local"
            text = "Local (L)" if w < 70 else "Include local / loopback (L)"
        toggle = ("[x] " if self.options[option] else "[ ] ") + text
        right = x + w - len(toggle) - 1
        if left + 9 <= right:
            c.text(left, y, "N Switch", "blue")
        c.text(right, y, toggle, "button")
        c.hit(right, y, len(toggle), 1, ("call", partial(self.toggle, option)))

    def body(self, c):
        x, y, w, h = 1, 3, c.w - 2, c.h - 6
        if self.compact:
            x, y, w, h = 0, 0, c.w, c.h - 1
        s = self.snapshot
        v = self.view
        if not s:
            c.box(x, y, w, h, " Task Manager ")
            c.text(
                x + 3,
                y + 2,
                fit(self.sample_error or "Collecting system data...", w - 6, c.ascii),
                "blue",
            )
            return
        if self.page == PERF:
            self.plots.performance(c, x, y, w, h, self.options["per_core"], self.options["kernel"])
            c.hit(x, y, w, h, ("plot", self.cpu_menu))
            return
        if self.page == NET:
            self.network_tabs(c, x, y, w)
            y, h = y + 1, h - 1
            if not self.adapters and s.get("net_warning"):
                c.text(x + 1, y, fit(s["net_warning"], w - 2, c.ascii), "warning")
                y, h = y + 1, h - 1
        if self.page in (NET, GPU, DISKS):
            top = h if self.compact else max(5, min(h - 4, round(h * 0.56)))
            name = (v.item() or {}).get("name")
            if self.page == GPU:
                self.plots.graphics(c, x, y, w, top, self.options["device"])
                c.hit(x, y, w, top, ("plot", self.gpu_menu))
            elif self.page == DISKS:
                self.plots.drives(c, x, y, w, top, name)
            elif not self.adapters:
                self.plots.network_app(c, x, y, w, top, v.item(), self.options["local"], not v.query)
            else:
                self.plots.network(c, x, y, w, top, name)
            if self.page != GPU:
                c.hit(x, y, w, top, ("plot", lambda point: self.view_menu()))
            if self.compact:
                return
            y += top
            h -= top
        msg = {
            APPS: s["window_error"] or "No visible windows",
            GPU: "No GPU clients reported",
            DISKS: "No physical drives reported",
            NET: "No network adapters" if self.adapters else "No application socket data available.",
            SVC: "No services reported",
            USERS: "No sessions reported",
        }.get(self.page, "No entries")
        if self.page in (USERS, SVC) and s.get("warnings"):
            msg = " ".join(s["warnings"])
        v.draw(c, x, y, w, h, "No matches. Press Esc to clear the filter." if v.query else msg)

    def footer(self, c):
        y = c.h - 3
        v = self.view
        entries = {
            APPS: [("End Task", "delete"), ("Switch To", "enter"), ("New Task...", "f2")],
            PROC: [("Properties", "enter"), ("Tree", "t"), ("End Process", "delete")],
            SVC: [("Actions", "a"), ("Refresh", "f5")],
            PERF: [
                ("All CPUs" if self.options["per_core"] else "Logical CPUs", "c"),
                ("Kernel Times", "k"),
                ("Resource Monitor...", "r"),
            ],
            NET: [("Options", "o"), ("Resource Monitor...", "r")],
            USERS: [("Actions", "a")],
            GPU: [("GPU", "g"), ("Properties", "enter"), ("End Process", "delete")],
            DISKS: [("Columns", "f8"), ("Resource Monitor...", "r")],
        }
        if self.page == NET and not self.adapters:
            entries[NET] = [
                ("Go To Process", "j"),
                ("Properties", "enter"),
                ("Resource Monitor...", "r"),
            ]
            if c.w < 72:
                entries[NET] = [("Process", "j"), ("Properties", "enter"), ("Resources", "r")]
        if self.page == PERF and self.snapshot.get("temperatures"):
            if c.w >= 76:
                entries[PERF].insert(2, ("Temperatures", "h"))
            else:
                entries[PERF] = [("CPU", "c"), ("Kernel", "k"), ("Temps", "h"), ("Resources", "r")]
        col = c.w - 1
        for name, key in reversed(entries[self.page]):
            col -= len(name) + 4
            c.text(col, y, "[ " + name + " ]", "button")
            c.hit(col, y, len(name) + 4, 1, ("call", partial(self.keys, key)))
            col -= 1
        if self.notice or self.sample_error:
            c.text(
                1,
                y,
                fit(self.notice or self.sample_error, c.w - 2, c.ascii),
                "warning" if self.sample_error else "blue",
            )
            c.hit(0, y, c.w, 1, ("call", lambda: None))
        else:
            if self.page == PERF:
                desc = "Right-click CPU graph" if col >= 23 else "CPU History" if col >= 12 else ""
            else:
                desc = f'{v.pos+1 if v.pos>=0 else "–"}/{len(v.rows)}'
                if v.query:
                    desc += "  Filter  " + v.query
                elif v.marked:
                    desc += f"  {len(v.marked)} marked"
                elif self.page == PROC and col >= 29:
                    desc += "  " + ("All users" if self.options["all"] else "Current user")
                elif self.page == APPS:
                    desc += "  Space marks tasks"
            c.text(1, y, fit(desc, max(0, col - 1), c.ascii), "blue")
        s = self.snapshot
        if s:
            mem = s["mem"]
            dev = s["gpus"][self.options["device"]] if s["gpus"] else {}
            stats = [
                f"Processes  {len(s['processes'])}",
                "CPU  " + percent(s["cpu"][0][0]),
                "GPU  " + percent(dev.get("gpu")),
                "RAM  " + size(mem["InUse"]) + " / " + size(mem["MemTotal"]),
            ]
            if c.w >= 97:
                stats.insert(2, f"Threads  {sum(p.get('threads') or 0 for p in s['processes']):,}")
            if c.w < 74:
                stats[-1] = "RAM  " + percent(100 * mem["InUse"] / mem["MemTotal"])
            c.text(1, y + 1, fit("  │  ".join(stats), c.w - 2, c.ascii), "bold")
        names = [
            "Help",
            "New",
            "Find",
            "Tree",
            "Refresh",
            "Sort",
            "Resume" if self.paused else "Pause",
            "Columns",
            "Actions",
            "Quit",
        ]
        if c.w < 92:
            names[4], names[7], names[8] = "Ref", "Cols", "Menu"
        if c.w < 78:
            names[0], names[2], names[6], names[7], names[8] = (
                "?",
                "/",
                "Run" if self.paused else "Hold",
                "Col",
                "Act",
            )
        extra = c.w - sum(len(s) + len(str(i)) + 2 for i, s in enumerate(names, 1))
        left = 0
        for i, name in enumerate(names, 1):
            key = f"F{i}"
            n = max(0, len(name) + 1 + extra // 10 + int(i <= extra % 10))
            c.text(left, y + 2, key, "key")
            c.text(left + len(key), y + 2, fit(name, n, c.ascii), "button")
            c.hit(left, y + 2, n + len(key), 1, ("call", partial(self.keys, key.lower())))
            left += n + len(key)

    def draw(self, width, height):
        c = Canvas(width, height, self.ascii)
        if width < 58 or height < 16:
            c.text(0, 0, "wintop   Resize to 58 x 16 or larger   q Quit", "title")
            return c
        if not self.compact:
            self.header(c)
        self.body(c)
        if self.compact:
            label = f" wintop   {self.title}   {self.speed}     Esc Restore   F5 Refresh   q Quit"
            c.text(0, height - 1, fit(self.sample_error or label, width, c.ascii), "title")
        else:
            self.footer(c)
        if self.popup:
            self.draw_dialog(c)
        return c

    def run(self, screen, no_color=False):
        with suppress(curses.error):
            curses.curs_set(0)
        curses.set_escdelay(35)
        curses.mouseinterval(0)
        curses.mousemask(
            curses.BUTTON1_PRESSED
            | curses.BUTTON3_PRESSED
            | curses.BUTTON4_PRESSED
            | curses.BUTTON5_PRESSED
        )
        colors = palette(no_color)
        screen.keypad(True)
        screen.timeout(75)
        with ThreadPoolExecutor(max_workers=1) as self.reader, ThreadPoolExecutor(
            max_workers=2
        ) as self.actions_pool:
            try:
                while not self.finished:
                    self.tick()
                    if self.dirty:
                        height, width = screen.getmaxyx()
                        c = self.draw(width, height)
                        c.paint(screen, colors)
                        self.dirty = False
                    try:
                        k = screen.get_wch()
                    except curses.error:
                        continue
                    self.dirty = True
                    try:
                        if k == curses.KEY_RESIZE:
                            screen.clear()
                        elif k == curses.KEY_MOUSE:
                            with suppress(curses.error):
                                self.mouse(c)
                        elif width < 58 or height < 16:
                            if k == "q" or k == curses.KEY_F10:
                                self.quit()
                        else:
                            self.keys(KEYS.get(k, k if isinstance(k, str) else ""))
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        self.error(exc)
            finally:

                def cleanup():
                    if self.source:
                        self.source.close()

                self.reader.submit(cleanup)


def tab_index(name):
    if name.lower() in ("adapters", "adapter"):
        return ADAPTERS
    for i, label in enumerate(TABS):
        if name.lower() in (label.lower(), SHORT[i].lower(), str(i + 1)) or (
            name.lower() == "cpu" and i == PERF
        ):
            return i
    raise argparse.ArgumentTypeError("Use a tab name or a number from 1 to 8.")


def main(argv=None):
    locale.setlocale(locale.LC_ALL, "")
    parser = argparse.ArgumentParser(
        prog="wintop",
        description="wintop — Classic Task Manager for Linux terminals",
        epilog="1–8 switch tabs. F9 opens actions. ? shows help. q quits.",
    )
    parser.add_argument("--tab", type=tab_index, metavar="NAME", help=", ".join(TABS) + ", Adapters")
    parser.add_argument("--logical", action="store_true", help="open one graph per logical CPU")
    parser.add_argument(
        "--interval",
        type=float,
        default=1,
        metavar="SECONDS",
        help="seconds between samples, 0.25–60",
    )
    parser.add_argument("--ascii", action="store_true", help="use only printable ASCII cells")
    parser.add_argument("--no-color", action="store_true", help="use monochrome highlighting")
    parser.add_argument(
        "--once", action="store_true", help="print a plain snapshot and exit (automatic for pipes)"
    )
    parser.add_argument("--width", type=int, help="snapshot columns")
    parser.add_argument("--height", type=int, help="snapshot rows")
    args = parser.parse_args(argv)
    if not 0.25 <= args.interval <= 60:
        parser.error("Choose an interval from 0.25 to 60 seconds.")
    if args.tab is None:
        args.tab = PERF if args.logical else APPS if os.environ.get("DISPLAY") else PROC
    interactive = (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM", "dumb") not in ("dumb", "")
    )
    ascii_only = (
        args.ascii
        or os.environ.get("TERM") == "linux"
        or "utf" not in (sys.stdout.encoding or "").lower()
        or "utf" not in locale.getpreferredencoding(False).lower()
    )
    app = Wintop(args.tab, ascii_only, args.interval, args.logical)
    if args.once or not interactive:
        width, height = shutil.get_terminal_size((120, 36))
        width = args.width if args.width is not None else max(58, min(width, 600))
        height = args.height if args.height is not None else max(16, min(height, 250))
        if not (58 <= width <= 600 and 16 <= height <= 250):
            parser.error("Snapshot width must be 58–600 and height 16–250.")
        try:
            app.apply(app.read())
            time.sleep(0.35)
            app.apply(app.read())
            print("\n".join(app.draw(width, height).lines()), flush=True)
        finally:
            if app.source:
                app.source.close()
    else:
        try:
            curses.wrapper(app.run, args.no_color)
        except curses.error as err:
            parser.exit(1, f"wintop: {err}. Check TERM or use --once.\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        # A downstream pager may close early. Suppress the final buffered flush.
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
