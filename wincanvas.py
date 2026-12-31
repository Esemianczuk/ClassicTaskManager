"""Cell-accurate drawing for wintop. Keep terminal escape sequences out of live data."""

import curses
import os
import unicodedata
from functools import lru_cache

_ASCII = str.maketrans(
    "─│┌┐└┘├┤┬┴┼━┃═║╔╗╚╝▲▼◀▶↑↓←→░▒▓█▌▄▀•·×…–—°", "-|+++++++++-|=|++++^v<>^v<>.:####*o.x.---"
)


@lru_cache(maxsize=8192)
def _char(c):
    # Do not emit control sequences, line separators, bidi controls, or
    # standalone combining marks originating in an X11 title or command.
    if not c.isprintable() or unicodedata.category(c)[0] == "M":
        return (" " if c.isspace() else "?", 1)
    return c, 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def clean(value, ascii=False):
    s = str(value)
    if s.isascii() and s.isprintable():
        return s
    s = unicodedata.normalize("NFC", s)
    if ascii:
        s = s.translate(_ASCII).encode("ascii", "replace").decode()
    return "".join(c if 32 <= ord(c) < 127 else _char(c)[0] for c in s)


def length(s):
    return len(s) if s.isascii() else sum(_char(c)[1] for c in s)


def truncate(s, n):
    if n <= 0:
        return ""
    if s.isascii():
        return s[:n]
    for i, c in enumerate(s):
        n -= _char(c)[1]
        if n < 0:
            return s[:i]
    return s


def fit(value, n, ascii=False, right=False):
    if n <= 0:
        return ""
    s = clean(str(value)[: max(0, n + 1)], ascii)
    if length(s) > n:
        s = truncate(s, n - 1) + ("." if ascii else "…")
    pad = " " * max(0, n - length(s))
    return pad + s if right else s + pad


class Canvas:
    def __init__(self, width, height, ascii=False):
        self.w, self.h, self.ascii = width, height, ascii
        self.chars = [[" "] * width for _ in range(height)]
        self.attrs = [["face"] * width for _ in range(height)]
        self.hits = []

    def glyph(self, u, a):
        return a if self.ascii else u

    @staticmethod
    def _edges(chars, start, stop):
        # A popup can overwrite just one of the two cells of a wide glyph.
        # Remove its other half even when both writes used the same style.
        if start > 0 and not chars[start]:
            chars[start - 1] = " "
        if stop < len(chars) and not chars[stop]:
            chars[stop] = " "

    def text(self, x, y, s, style="face"):
        if y < 0 or y >= self.h or x >= self.w:
            return
        chars, attrs = self.chars[y], self.attrs[y]
        s = clean(s, self.ascii)
        if s.isascii():
            start = max(x, 0)
            data = s[start - x : start - x + max(0, self.w - start)]
            if not data:
                return
            self._edges(chars, start, start + len(data))
            chars[start : start + len(data)] = data
            attrs[start : start + len(data)] = [style] * len(data)
            return
        for ch in s:
            n = _char(ch)[1]
            if x + n > self.w:
                break
            if x >= 0:
                self._edges(chars, x, x + n)
                chars[x] = ch
                attrs[x] = style
                if n == 2:
                    chars[x + 1] = ""
                    attrs[x + 1] = style
            x += n

    def fill(self, x, y, w, h, char=" ", style="face"):
        x1, x2 = max(x, 0), min(self.w, x + w)
        if x1 >= x2:
            return
        ch = clean(char, self.ascii) or " "
        if length(ch) != 1:
            ch = " "
        chars, attrs = [ch] * (x2 - x1), [style] * (x2 - x1)
        for j in range(max(0, y), min(self.h, y + h)):
            self._edges(self.chars[j], x1, x2)
            self.chars[j][x1:x2] = chars
            self.attrs[j][x1:x2] = attrs

    def box(self, x, y, w, h, title=""):
        if w < 2 or h < 2:
            return
        self.text(x, y, "┌" + "─" * (w - 2) + "┐", "shade")
        self.fill(x, y + 1, 1, h - 2, "│", "shade")
        self.fill(x + w - 1, y + 1, 1, h - 2, "│", "light")
        self.text(x, y + h - 1, "└" + "─" * (w - 2) + "┘", "light")
        if title and w > 5:
            self.text(x + 2, y, " " + truncate(clean(title, self.ascii), w - 5) + " ", "face")

    def hit(self, x, y, w, h, action):
        self.hits.append((x, y, w, h, action))

    def at(self, x, y):
        if x < 0 or y < 0 or x >= self.w or y >= self.h:
            return None
        return next(
            (t for a, b, w, h, t in reversed(self.hits) if a <= x < a + w and b <= y < b + h), None
        )

    def lines(self):
        return ["".join(row).rstrip() for row in self.chars]

    def paint(self, screen, colors):
        for y, (chars, styles) in enumerate(zip(self.chars, self.attrs)):
            x = 0
            while x < self.w:
                style = styles[x]
                j = x + 1
                while j < self.w and styles[j] == style:
                    j += 1
                # Repair a wide glyph if an overlapping popup clipped one of its cells.
                segment = chars[x:j]
                if segment and not segment[0]:
                    segment[0] = " "
                if segment[-1] and _char(segment[-1])[1] == 2:
                    segment[-1] = " "
                try:
                    screen.addstr(y, x, "".join(segment), colors.get(style, 0))
                except curses.error:
                    # ncurses reports ERR when writing the lower-right cell and on SIGWINCH.
                    pass
                x = j
        screen.noutrefresh()
        curses.doupdate()


# The 256-color palette uses the fixed color cube. Small terminals use ANSI colors.
_PALETTE = {
    "face": (16, 252, 0, 7),
    "bold": (16, 252, 0, 7),
    "shade": (242, 252, 0, 7),
    "light": (231, 252, 7, 7),
    "blue": (18, 252, 4, 7),
    "title": (231, 18, 7, 4),
    "title_dim": (153, 18, 7, 4),
    "selected": (231, 18, 7, 4),
    "selectnum": (159, 18, 7, 4),
    "paper": (16, 231, 0, 7),
    "numeric": (17, 231, 4, 7),
    "danger": (124, 231, 1, 7),
    "dim": (244, 231, 0, 7),
    "sort": (17, 250, 0, 7),
    "tab": (18, 231, 4, 7),
    "graph": (46, 16, 2, 0),
    "grid": (22, 16, 2, 0),
    "red": (196, 16, 1, 0),
    "yellow": (226, 16, 3, 0),
    "white": (231, 16, 7, 0),
    "cyan": (51, 16, 6, 0),
    "shadow": (240, 240, 0, 0),
    "warning": (124, 252, 1, 7),
    "cool": (22, 252, 2, 7),
    "warm": (130, 252, 3, 7),
    "hot": (124, 252, 1, 7),
    "cool_paper": (22, 231, 2, 7),
    "warm_paper": (130, 231, 3, 7),
    "hot_paper": (124, 231, 1, 7),
    "cool_selected": (120, 18, 2, 4),
    "warm_selected": (221, 18, 3, 4),
    "hot_selected": (210, 18, 1, 4),
    "key": (231, 18, 7, 4),
    "title_icon": (46, 18, 2, 4),
    "button": (16, 252, 0, 7),
    "active": (231, 18, 7, 4),
}


def palette(no_color):
    bold = ("title", "bold", "tab", "key", "warning", "active", "title_icon") + tuple(
        s for s in _PALETTE if s.startswith(("cool", "warm", "hot"))
    )
    if no_color or not curses.has_colors() or "NO_COLOR" in os.environ:
        return {
            s: (
                curses.A_REVERSE
                if s in ("title", "selected", "selectnum", "tab", "sort", "key", "active")
                or s.endswith("_selected")
                else (
                    curses.A_BOLD
                    if s in bold + ("graph", "red", "yellow")
                    else curses.A_DIM if s in ("shade", "grid") else 0
                )
            )
            for s in _PALETTE
        }
    curses.start_color()
    result = {}
    pairs = {}
    for s, (fg, bg, smallfg, smallbg) in _PALETTE.items():
        style = curses.A_BOLD if s in bold else 0
        if curses.COLORS < 256:
            fg, bg = smallfg, smallbg
            if s in ("graph", "light", "white", "cyan", "red", "yellow"):
                style |= curses.A_BOLD
            if s == "grid":
                style |= curses.A_DIM
            if fg == bg and s == "light":
                fg = 0
        if (fg, bg) not in pairs:
            index = len(pairs) + 1
            try:
                curses.init_pair(index, fg, bg)
                pairs[fg, bg] = curses.color_pair(index)
            except curses.error:
                return palette(True)
        result[s] = style | pairs[fg, bg]
    return result
