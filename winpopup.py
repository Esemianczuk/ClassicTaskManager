"""Keyboard and mouse dialogs. Callbacks capture the original target identity."""

from functools import partial
from textwrap import wrap
from typing import NamedTuple

from wincanvas import clean, fit, length


class HighlightedValue(NamedTuple):
    """Color just the leading number of an inspectable information row."""

    number: str
    style: str
    label: str


class Dialogs:
    popup = None

    def dismiss(self):
        self.popup = None

    def open_dialog(self, kind, title, **values):
        self.popup = dict(kind=kind, title=title, i=0, top=0, rows=1, left=0, **values)
        return self.popup

    def menu(self, title, items, point=None, selected=0):
        if items:
            d = self.open_dialog("menu", title, items=items, point=point)
            d["i"] = selected

    def prompt(self, title, hint, initial, submit):
        self.open_dialog("edit", title, hint=hint, text=initial, caret=len(initial), submit=submit)

    def ask(self, title, lines, dispatch, label):
        self.open_dialog("confirm", title, lines=lines, submit=dispatch, label=label)

    def error(self, text):
        self.open_dialog("notice", "wintop", lines=str(text).splitlines() or ["Unknown error"])

    def checklist(self, title, items, current, callback, grid=False):
        self.open_dialog("check", title, items=items, chosen=set(current), submit=callback, grid=grid)

    def inspect(self, title, pages, loader, *, immediate=False):
        self.open_dialog(
            "info",
            title,
            pages=pages,
            loader=loader,
            lines=["Reading..."],
            busy=False,
            immediate=immediate,
        )
        self.load_page()

    def load_page(self):
        d = self.popup
        page = d["pages"][d["i"]]
        if d["busy"]:
            return
        d["busy"] = True

        def done(result):
            if self.popup is d:
                d["busy"] = False
                if page == d["pages"][d["i"]]:
                    d["lines"] = result or ["No entries"]
                else:
                    self.load_page()

        def read():
            try:
                return d["loader"](page)
            except Exception as e:
                return [str(e)]

        if d.get("immediate"):
            # The sensor list formats an already captured snapshot. No I/O.
            done(read())
        else:
            self.job(read, done, silent=True)

    def show_tree(self, root, rows, selected, build):
        d = self.open_dialog(
            "tree", f"Process Tree  -  {root['name']}   PID {root['pid']}", items=rows, build=build
        )
        d["i"] = selected

    def refresh_dialog(self):
        d = self.popup
        if not d:
            return
        if d["kind"] == "info":
            self.load_page()
        if d["kind"] == "tree":
            i = d["i"]
            prev = d["items"][i][1] if i >= 0 and d["items"] else {}
            d["items"] = d["build"]()
            d["i"] = next(
                (
                    j
                    for j, (_, p) in enumerate(d["items"])
                    if (p["pid"], p["start"]) == (prev.get("pid"), prev.get("start"))
                ),
                -1,
            )

    def accept(self):
        d = self.popup
        kind = d["kind"]
        i = d["i"]
        if kind == "tree" and i < 0:
            return
        self.dismiss()
        if kind == "menu":
            d["items"][i][1]()
        elif kind == "edit":
            d["submit"](d["text"])
        elif kind == "check":
            d["submit"]([v for _, v in d["items"] if v in d["chosen"]])
        elif kind == "confirm" and i:
            d["submit"]()
        elif kind == "tree":
            self.process_menu(d["items"][i][1])

    def dialog_key(self, key):
        d = self.popup
        k = d["kind"]
        if key == "esc":
            self.dismiss()
        elif key == "enter":
            self.accept()
        elif k == "edit":
            s, i = d["text"], d["caret"]
            if key == "left":
                i = max(0, i - 1)
            elif key == "right":
                i = min(len(s), i + 1)
            elif key in ("home", "\x01"):
                i = 0
            elif key in ("end", "\x05"):
                i = len(s)
            elif key == "backspace" and i:
                s, i = s[: i - 1] + s[i:], i - 1
            elif key == "delete":
                s = s[:i] + s[i + 1 :]
            elif key == "\x15":
                s, i = s[i:], 0
            elif len(key) == 1 and key.isprintable() and len(s) < 4096:
                s, i = s[:i] + key + s[i:], i + 1
            d["text"], d["caret"] = s, i
        elif key == "q":
            self.dismiss()
        elif k == "confirm" and key in ("n", "y", "tab", "left", "right", "backtab"):
            if key in ("n", "y"):
                d["i"] = int(key == "y")
                self.accept()
            else:
                d["i"] = 1 - d["i"]
        elif k == "info" and key in ("left", "right", "tab", "backtab"):
            self.change_section((d["i"] + (1 if key in ("right", "tab") else -1)) % len(d["pages"]))
        elif k in ("tree", "info") and key == "f5":
            self.request(True)
        elif k == "tree" and key in ("f9", "a"):
            self.accept()
        elif k == "tree" and key in ("left", "right"):
            d["left"] = max(0, d["left"] + (10 if key == "right" else -10))
        elif k == "check" and key == " ":
            d["chosen"] ^= {d["items"][d["i"]][1]}
        elif k == "check" and key == "a":
            d["chosen"] = {v for _, v in d["items"]} if len(d["chosen"]) != len(d["items"]) else set()
        else:
            items = "items" in d
            field = "i" if items else "top"
            count = len(d["items"]) if items else d.get("count", 0)
            last = max(0, count - (1 if items else d["rows"]))
            step = d.get("cols", 1)
            delta = {
                "up": -step,
                "down": step,
                "pgup": -d["rows"] * step,
                "pgdn": d["rows"] * step,
                "home": -count,
                "end": count + 1,
            }
            if k == "check":
                delta.update(left=-1, right=1)
            if key in delta and count:
                d[field] = max(0, min(last, d[field] + delta[key]))
            elif k == "menu" and len(key) == 1 and key.isalpha():
                for offset in range(1, count + 1):
                    i = (d["i"] + offset) % count
                    if d["items"][i][0].strip().casefold().startswith(key.casefold()):
                        d["i"] = i
                        break

    def change_section(self, i):
        self.popup.update(i=i, top=0, lines=["Reading..."])
        self.load_page()

    def point_dialog(self, i):
        self.popup["i"] = i
        if self.popup["kind"] == "check":
            self.dialog_key(" ")
        else:
            self.accept()

    def draw_dialog(self, c):
        d = self.popup
        k = d["kind"]
        c.hits.clear()
        w = min(c.w - 4, 104)
        h = c.h - 4
        lines = []
        prefixes = {}
        cols = 1
        if k in ("menu", "check"):
            w = min(
                w, max(32, length(d["title"]) + 8, max(length(label) for label, _ in d["items"]) + 9)
            )
            if k == "check":
                w = min(c.w - 4, max(w, 68 if d["grid"] else 46))
                cols = max(1, (w - 4) // 12) if d["grid"] else 1
            h = min(h, (len(d["items"]) + cols - 1) // cols + 4)
        elif k == "edit":
            w = min(w, 76)
            lines = wrap(d["hint"], w - 6)
            h = min(h, len(lines) + 6)
        elif k in ("notice", "confirm"):
            w = min(w, 74)
            lines = [s for v in d["lines"] for s in (wrap(clean(v, c.ascii), w - 6) or [""])]
            h = min(h, max(6, len(lines) + 4))
        elif k == "info":
            for line in d["lines"]:
                if isinstance(line, HighlightedValue):
                    prefixes[len(lines)] = line
                    line = line.number + line.label
                lines.extend(
                    wrap(clean(line, c.ascii), w - 5, replace_whitespace=False, drop_whitespace=False)
                    or [""]
                )
        x, y = d.get("point") or ((c.w - w) // 2, (c.h - h) // 2)
        x, y = max(0, min(x, c.w - w - 1)), max(0, min(y, c.h - h - 1))
        c.fill(x + 1, y + 1, w, h, " ", "shadow")
        c.fill(x, y, w, h)
        c.box(x, y, w, h)
        c.text(x + 1, y, " " + fit(d["title"], w - 6, c.ascii) + "[x]", "title")
        c.hit(x + w - 4, y, 3, 1, ("call", self.dismiss))
        x += 2
        w -= 4
        footer = y + h - 2
        y += 1
        if k == "info":
            left = x
            for j, page in enumerate(d["pages"]):
                n = min(w // len(d["pages"]), len(page) + 3)
                c.text(
                    left, y, " " + fit(page, n - 1, c.ascii), "selected" if j == d["i"] else "bold"
                )
                c.hit(left, y, n, 1, ("call", partial(self.change_section, j)))
                left += n
            y += 1
        if k == "tree":
            c.text(x, y, fit("      PID     CPU     Memory    GPU Mem  Image Name", w), "bold")
            y += 1
        rows = footer - y - 1 if k not in ("tree", "info") else footer - y
        d.update(rows=rows, cols=cols)
        if k == "edit":
            for j, line in enumerate(lines[: rows - 1]):
                c.text(x, y + j, line)
            s, i = d["text"], d["caret"]
            prefix = s[:i]
            while length(prefix) > w - 2:
                prefix = prefix[max(1, (length(prefix) - w) // 2) :]
            line = prefix + s[i:]
            c.text(x, footer - 2, fit(line, w, c.ascii), "paper")
            c.text(x + length(prefix), footer - 2, s[i : i + 1] or " ", "selected")
        elif "items" in d:
            count = (len(d["items"]) + cols - 1) // cols
            sel = d["i"] // cols
            d["top"] = (
                max(0, min(max(0, count - rows), max(sel - rows + 1, min(d["top"], sel))))
                if sel >= 0
                else 0
            )
            c.fill(x, y, w, rows, " ", "paper" if k != "menu" else "face")
            n = w // cols
            if not count:
                c.text(x, y, "This process has exited.", "dim")
            for j, (label, value) in enumerate(
                d["items"][d["top"] * cols : (d["top"] + rows) * cols]
            ):
                i = j + d["top"] * cols
                if k == "check":
                    label = ("[x] " if value in d["chosen"] else "[ ] ") + label
                elif k == "tree":
                    label = label[d["left"] :]
                col, dy = x + j % cols * n, y + j // cols
                style = "selected" if i == d["i"] else "face" if k == "menu" else "paper"
                c.text(col, dy, " " + fit(label, n - 1, c.ascii), style)
                c.hit(col, dy, n, 1, ("call", partial(self.point_dialog, i)))
        else:
            count = len(lines)
            d.update(count=count, top=min(d["top"], max(0, count - rows)))
            c.fill(x, y, w, rows, " ", "paper")
            for j, line in enumerate(lines[d["top"] : d["top"] + rows]):
                c.text(x + 1, y + j, fit(line, w - 1, c.ascii), "paper")
                item = prefixes.get(d["top"] + j)
                if item:
                    c.text(x + 1, y + j, item.number, item.style)
        if k != "edit" and count > rows:
            if d["top"]:
                c.text(x + w, y, "▲", "blue")
            if d["top"] + rows < count:
                c.text(x + w, y + rows - 1, "▼", "blue")
        if k == "confirm":
            col = x + w
            for i, label in enumerate(("Cancel", d["label"])):
                text = "[ " + label + " ]"
                col -= len(text)
                c.text(col, footer, text, "active" if d["i"] == i else "button")
                c.hit(col, footer, len(text), 1, ("call", partial(self.point_dialog, i)))
                col -= 2
            c.text(x, footer, "Y / N", "warning")
        else:
            hint = {
                "tree": "Enter Actions   ↑↓ Select   ←→ Pan",
                "info": "←→ Pages   ↑↓ Scroll   F5 Refresh",
                "menu": "Enter Select",
                "check": "Space Toggle   A All",
                "edit": "Enter OK   Ctrl+U Clear",
                "notice": "Enter OK",
            }[k]
            if k == "check":
                c.text(x + w - 9, footer, "[ Apply ]", "button")
                c.hit(x + w - 9, footer, 9, 1, ("call", self.accept))
                w -= 10
            c.text(x, footer, fit(hint + "   Esc Back", w, c.ascii), "blue")
