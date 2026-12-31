"""Applications and window commands for an EWMH desktop.

Use a private XCB connection, independent of Qt's own GUI connection. A window
can vanish at any point during a sample. A BadWindow reply costs one row, not
the entire application. No window command signals or kills a process.
"""

import ctypes as C
import socket
import struct
import time
from contextlib import closing
from pathlib import Path


class _Iterator(C.Structure):
    _fields_ = [("data", C.c_void_p), ("rem", C.c_int), ("index", C.c_int)]


def _bind(library, name, result, *args):
    fn = getattr(library, name)
    fn.restype = result
    fn.argtypes = args
    return fn


_X = C.CDLL("libxcb.so.1")
_P, _S, _U, _H, _B = C.c_void_p, C.c_char_p, C.c_uint32, C.c_uint16, C.c_uint8
_free = _bind(C.CDLL(None), "free", None, _P)
_connect = _bind(_X, "xcb_connect", _P, _S, _P)
_disconnect = _bind(_X, "xcb_disconnect", None, _P)
_failed = _bind(_X, "xcb_connection_has_error", C.c_int, _P)
_setup = _bind(_X, "xcb_get_setup", _P, _P)
_screens = _bind(_X, "xcb_setup_roots_iterator", _Iterator, _P)
_next_screen = _bind(_X, "xcb_screen_next", None, _P)
_intern = _bind(_X, "xcb_intern_atom", _U, _P, _B, _H, _S)
_atom_reply = _bind(_X, "xcb_intern_atom_reply", _P, _P, _U, _P)
_get = _bind(_X, "xcb_get_property", _U, _P, _B, _U, _U, _U, _U, _U)
_reply = _bind(_X, "xcb_get_property_reply", _P, _P, _U, _P)
_select = _bind(_X, "xcb_change_window_attributes", _U, _P, _U, _U, _P)
_event = _bind(_X, "xcb_poll_for_event", _P, _P)
_send = _bind(_X, "xcb_send_event", _U, _P, _B, _U, _U, _S)
_flush = _bind(_X, "xcb_flush", C.c_int, _P)
_extension = _bind(_X, "xcb_get_extension_data", _P, _P, _P)
try:
    _res = C.CDLL("libxcb-res.so.0")
    _res_id = C.c_char.in_dll(_res, "xcb_res_id")
    _request_pid = _bind(_res, "xcb_res_query_client_ids", _U, _P, _U, _P)
    _pid_reply = _bind(_res, "xcb_res_query_client_ids_reply", _P, _P, _U, _P)
except (OSError, AttributeError, ValueError):
    _res = None


_LOCAL_HOSTS = {"localhost", socket.gethostname().lower(), socket.gethostname().split(".")[0].lower()}
_PROPERTIES = (
    "_NET_WM_NAME",
    "WM_NAME",
    "WM_CLASS",
    "WM_CLIENT_MACHINE",
    "_NET_WM_PID",
    "_NET_WM_DESKTOP",
    "_NET_WM_WINDOW_TYPE",
    "_NET_WM_STATE",
    "WM_PROTOCOLS",
)
_DISPLAY_TYPES = ("_NET_WM_WINDOW_TYPE_NORMAL", "_NET_WM_WINDOW_TYPE_DIALOG")
_ATOMS = (
    _PROPERTIES
    + _DISPLAY_TYPES
    + (
        "_NET_WM_STATE_SKIP_TASKBAR",
        "_NET_WM_STATE_HIDDEN",
        "_NET_WM_PING",
        "_NET_CLIENT_LIST",
        "_NET_SUPPORTED",
        "_NET_WM_ICON",
        "_NET_WORKAREA",
        "_NET_CURRENT_DESKTOP",
        "_NET_WM_STATE_MAXIMIZED_HORZ",
        "_NET_WM_STATE_MAXIMIZED_VERT",
        "_NET_WM_STATE_FULLSCREEN",
        "_NET_WM_STATE_SHADED",
        "_NET_ACTIVE_WINDOW",
        "_NET_RESTACK_WINDOW",
        "_NET_MOVERESIZE_WINDOW",
        "_NET_FRAME_EXTENTS",
        "_GTK_FRAME_EXTENTS",
        "WM_DELETE_WINDOW",
        "WM_CHANGE_STATE",
    )
)
# SubstructureNotifyMask | SubstructureRedirectMask (EWMH section 3).
_TO_WM = (1 << 19) | (1 << 20)


def _words(buf):
    return memoryview(buf).cast("I") if buf and len(buf) % 4 == 0 else ()


def _number(buf, fallback=0):
    return _words(buf)[0] if len(buf) >= 4 and len(buf) % 4 == 0 else fallback


def _text(buf):
    return buf.rstrip(b"\0").decode("utf-8", "replace").strip()


def _labels(props):
    app = _text(props["WM_CLASS"]).split("\0")[-1]
    title = _text(props["_NET_WM_NAME"]) or _text(props["WM_NAME"]) or app
    return title, app


def _proc(pid):
    if pid:
        try:
            # The comm field may itself contain parentheses and spaces.
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
            return fields[0], int(fields[19])
        except (OSError, IndexError, ValueError):
            pass
    return None, None


def _icon(buf, target=32):
    """Read bounded ARGB blocks, tolerating truncated or corrupt icon sets."""
    words = _words(buf)
    pos, best, score = 0, None, None
    for _ in range(128):  # A broken icon list must not monopolize the worker.
        if pos + 2 > len(words):
            break
        w, h = words[pos : pos + 2]
        pos += 2
        end = pos + w * h
        if not w or not h or end > len(words):
            break
        distance = (min(w, h) < target, abs(w - target) + abs(h - target))
        if max(w, h) <= 1024 and (score is None or distance < score):
            best = (w, h, pos, end)
            score = distance
            if w == h == target:
                break
        pos = end
    if best:
        # Only the desktop view needs Qt. Keep X11 enumeration and control
        # usable on hosts with no PyQt installation.
        try:
            from PyQt5.QtCore import Qt
            from PyQt5.QtGui import QImage
        except ImportError:
            return None

        w, h, pos, end = best
        argb = buf[pos * 4 : end * 4]
        image = QImage(argb, w, h, w * 4, QImage.Format_ARGB32).copy()
        if w > target or h > target:
            image = image.scaled(target, target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return image


class _Display:
    def __init__(self):
        index = C.c_int()
        self.c = _connect(None, C.byref(index))
        try:
            self.check()
            it = _screens(_setup(self.c))
            for _ in range(index.value):
                _next_screen(C.byref(it))
            if it.rem < 1:
                raise RuntimeError("The X11 display has no screens.")
            self.root = _U.from_address(it.data).value
            self.size = struct.unpack("=HH", C.string_at(it.data + 20, 4))
            self.atoms = {}
            cookies = [_intern(self.c, 0, len(a), a.encode()) for a in _ATOMS]
            for name, cookie in zip(_ATOMS, cookies):
                ptr = _atom_reply(self.c, cookie, None)
                if not ptr:
                    raise RuntimeError("Could not initialize X11 window properties.")
                self.atoms[name] = _U.from_address(ptr + 8).value
                _free(ptr)
            ext = _extension(self.c, C.byref(_res_id)) if _res else None
            self.xres = bool(ext and _B.from_address(ext + 8).value)
        except Exception:
            self.close()
            raise

    def check(self):
        if not self.c or _failed(self.c):
            raise RuntimeError("Cannot connect to the X11 desktop.")

    def close(self):
        if self.c:
            _disconnect(self.c)
            self.c = None

    def request(self, xid, name, limit=4096):
        return _get(self.c, 0, xid, self.atoms[name], 0, 0, limit)

    def reply(self, cookie):
        ptr = _reply(self.c, cookie, None)
        if not ptr:
            return b""
        try:
            # XCB replies have a 32-byte header. The wire length includes
            # alignment padding, so use value_len for the actual payload.
            fmt = _B.from_address(ptr + 1).value
            count = _U.from_address(ptr + 16).value
            size = count * (fmt // 8)
            if fmt in (8, 16, 32) and size <= _U.from_address(ptr + 4).value * 4:
                return C.string_at(ptr + 32, size)
            return b""
        finally:
            _free(ptr)

    def read(self, xid, name):
        return self.reply(self.request(xid, name))

    def clients(self):
        return list(_words(self.read(self.root, "_NET_CLIENT_LIST")))

    def watch(self, xid, mask):
        _select(self.c, xid, 1 << 11, C.byref(_U(mask)))

    def message(self, xid, kind, *args, direct=False):
        data = [x & 0xFFFFFFFF for x in args] + [0] * (5 - len(args))
        event = struct.pack("=BBH7I", 33, 32, 0, xid, self.atoms[kind], *data)
        _send(self.c, 0, xid if direct else self.root, 0 if direct else _TO_WM, event)

    def request_owner(self, xid):
        return _request_pid(self.c, 1, struct.pack("=II", xid, 2)) if self.xres else None

    def owner(self, cookie, props):
        # A client-supplied PID is display-only, never proof of ownership.
        if cookie is not None:
            ptr = _pid_reply(self.c, cookie, None)
            if ptr:
                try:
                    if (
                        _U.from_address(ptr + 4).value >= 4
                        and _U.from_address(ptr + 8).value
                        and _U.from_address(ptr + 36).value == 2
                    ):
                        pid = _U.from_address(ptr + 44).value
                        if 0 < pid < 0x80000000:
                            return pid, True
                    return None, False
                finally:
                    _free(ptr)
        machine = _text(props["WM_CLIENT_MACHINE"]).lower()
        if machine in _LOCAL_HOSTS:
            return _number(props["_NET_WM_PID"]) or None, False
        return None, False

    def finish(self):
        _flush(self.c)
        # Wait for the X server to read our last request before disconnect.
        self.read(self.root, "_NET_CURRENT_DESKTOP")
        self.check()


def _stamp():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF or 1


class WindowMonitor:
    """Use a single thread. Pass icons=False to skip icon reads and Qt."""

    def __init__(self, probe=True, icons=True):
        self.error = ""
        self._display = None
        self._cache = {}
        self._icons = icons
        self._pending = {}
        self._probe = probe
        self._next_probe = {}

    def close(self):
        if self._display:
            self._display.close()
            self._display = None
        self._cache.clear()
        self._pending.clear()
        self._next_probe.clear()

    def sample(self):
        try:
            if self._display is None:
                self._display = _Display()
                if self._probe:
                    # _NET_WM_PING replies are client messages at the root.
                    self._display.watch(self._display.root, (1 << 17) | (1 << 19))
            rows = self._sample(self._display)
            self.error = ""
            return rows
        except RuntimeError as exc:
            self.error = str(exc)
            self.close()
            return []

    def _drain(self, d):
        # Bound the work even under continuous property changes.
        for _ in range(8192):
            ptr = _event(d.c)
            if not ptr:
                break
            data = C.string_at(ptr, 32)
            _free(ptr)
            kind = data[0] & 127
            fields = _words(data)
            if kind == 28 and fields[2] == d.atoms["_NET_WM_ICON"]:
                self._cache.pop(fields[1], None)
            elif (
                kind == 33
                and fields[2] == d.atoms["WM_PROTOCOLS"]
                and fields[3] == d.atoms["_NET_WM_PING"]
            ):
                xid = fields[5]
                if self._pending.get(xid, (None,))[0] == fields[4]:
                    del self._pending[xid]

    def _status(self, d, xid, state, protocols, now):
        if state in (b"T", b"t", b"Z", b"X", b"x"):
            return "Not Responding"
        if self._probe and d.atoms["_NET_WM_PING"] in _words(protocols):
            # Never synchronously wait for a client. Keep the first missed
            # reply time even if a delayed client needs a second probe.
            stamp, first, last = self._pending.get(xid, (None, now, 0))
            if stamp is not None and now - last > 10:
                stamp = None
            if stamp is None and now >= self._next_probe.get(xid, 0):
                stamp = _stamp()
                d.message(xid, "WM_PROTOCOLS", d.atoms["_NET_WM_PING"], stamp, xid, direct=True)
                self._pending[xid] = stamp, first, now
                self._next_probe[xid] = now + 3
            if now - first >= 5:
                return "Not Responding"
        return "Running"

    def _sample(self, d):
        clients = d.clients()
        if not clients and d.atoms["_NET_CLIENT_LIST"] not in _words(d.read(d.root, "_NET_SUPPORTED")):
            raise RuntimeError("The X11 window manager does not provide an application list.")
        self._drain(d)
        for cache in (self._cache, self._pending, self._next_probe):
            for old in cache.keys() - set(clients):
                del cache[old]
        # Pipeline the small reads so dozens of windows take a handful of
        # round trips. Retrieve large icon properties only after invalidation.
        requests = {}
        for xid in clients:
            props = {name: d.request(xid, name) for name in _PROPERTIES}
            requests[xid] = props, d.request_owner(xid)
        now = time.monotonic()
        result = []
        kinds = {d.atoms[a] for a in _DISPLAY_TYPES}
        for xid, (cookies, pid_cookie) in requests.items():
            props = {name: d.reply(cookie) for name, cookie in cookies.items()}
            pid, verified = d.owner(pid_cookie, props)
            states = _words(props["_NET_WM_STATE"])
            types = _words(props["_NET_WM_WINDOW_TYPE"])
            if d.atoms["_NET_WM_STATE_SKIP_TASKBAR"] in states or (
                types and not kinds.intersection(types)
            ):
                continue
            title, app = _labels(props)
            if not title:
                continue
            state, start = _proc(pid) if verified else (None, None)
            icon = None
            if self._icons:
                identity = pid, start, app
                if xid not in self._cache or self._cache[xid][0] != identity:
                    d.watch(xid, 1 << 22)  # PropertyChangeMask for _NET_WM_ICON
                    pixels = d.reply(d.request(xid, "_NET_WM_ICON", 512 * 1024))
                    self._cache[xid] = identity, _icon(pixels)
                icon = self._cache[xid][1]
            desktop = _number(props["_NET_WM_DESKTOP"])
            result.append(
                {
                    "xid": xid,
                    "pid": pid,
                    "start": start,
                    "verified": verified,
                    "title": title,
                    "app": app,
                    "icon": icon,
                    "desktop": -1 if desktop == 0xFFFFFFFF else desktop,
                    "status": self._status(d, xid, state, props["WM_PROTOCOLS"], now),
                    "minimized": d.atoms["_NET_WM_STATE_HIDDEN"] in states,
                }
            )
        _flush(d.c)
        d.check()
        return result


def _unminimize(d, xid):
    flags = _words(d.read(xid, "_NET_WM_STATE"))
    if d.atoms["_NET_WM_STATE_HIDDEN"] in flags:
        d.message(xid, "_NET_ACTIVE_WINDOW", 2, _stamp(), 0)


def _restore(d, xid):
    _unminimize(d, xid)
    d.message(
        xid, "_NET_WM_STATE", 0, d.atoms["_NET_WM_STATE_FULLSCREEN"], d.atoms["_NET_WM_STATE_SHADED"], 2
    )
    d.message(
        xid,
        "_NET_WM_STATE",
        0,
        d.atoms["_NET_WM_STATE_MAXIMIZED_HORZ"],
        d.atoms["_NET_WM_STATE_MAXIMIZED_VERT"],
        2,
    )


def _validate(d, xid, expected):
    """Check the server's credentials, ignoring a local client's declared PID."""
    if expected.get("xid", xid) != xid:
        raise RuntimeError("The selected window has changed.")
    cookie = d.request_owner(xid)
    names = ("WM_CLIENT_MACHINE", "_NET_WM_PID", "WM_CLASS", "_NET_WM_NAME", "WM_NAME")
    props = {name: d.read(xid, name) for name in names}
    pid, verified = d.owner(cookie, props)
    if expected.get("pid") is not None:
        if not verified or not expected.get("verified", True):
            raise RuntimeError("X11 cannot verify the owner of this window.")
        if pid != expected["pid"]:
            raise RuntimeError("The window now belongs to another process.")
        state, start = _proc(pid)
        if start is None or start != expected.get("start") or state in (b"Z", b"X", b"x"):
            raise RuntimeError("The window’s original process is no longer available.")
    else:
        # A remote window can have no local process at all. Permit only a
        # window-level request after both its title and class still match.
        title, app = _labels(props)
        if pid or not title or title != expected.get("title") or app != expected.get("app"):
            raise RuntimeError("The selected window has changed.")


def validate_window(xid, expected):
    """Revalidate an Applications row before following it to a process."""
    with closing(_Display()) as d:
        if xid not in d.clients():
            raise RuntimeError("The window is no longer open.")
        _validate(d, xid, expected)


def window_action(xid, action, expected=None):
    """Send a window-manager request. In particular, never XKillClient on close."""
    with closing(_Display()) as d:
        if xid not in d.clients():
            raise RuntimeError("The window is no longer open.")
        if expected is not None:
            _validate(d, xid, expected)
        stamp = _stamp()
        if action == "close":
            delete = d.atoms["WM_DELETE_WINDOW"]
            if delete not in _words(d.read(xid, "WM_PROTOCOLS")):
                raise RuntimeError("This window does not support a normal close request.")
            d.message(xid, "WM_PROTOCOLS", delete, stamp, direct=True)
        elif action == "minimize":
            d.message(xid, "WM_CHANGE_STATE", 3)
        elif action == "maximize":
            _unminimize(d, xid)
            d.message(
                xid,
                "_NET_WM_STATE",
                1,
                d.atoms["_NET_WM_STATE_MAXIMIZED_HORZ"],
                d.atoms["_NET_WM_STATE_MAXIMIZED_VERT"],
                2,
            )
        elif action == "restore":
            _restore(d, xid)
        elif action in ("switch", "front"):
            desk = _number(d.read(xid, "_NET_WM_DESKTOP"), 0xFFFFFFFF)
            if desk != 0xFFFFFFFF and desk != _number(d.read(d.root, "_NET_CURRENT_DESKTOP")):
                d.message(d.root, "_NET_CURRENT_DESKTOP", desk, stamp)
            if action == "front":
                d.message(xid, "_NET_RESTACK_WINDOW", 2, 0, 0)
            d.message(xid, "_NET_ACTIVE_WINDOW", 2, stamp, 0)
        else:
            raise ValueError("Unknown window command.")
        d.finish()


def _rectangles(area, count, mode):
    x, y, w, h = area
    if mode == "cascade":
        step = min(30, min(w, h) // (max(1, count - 1) * 3))
        inset = step * (count - 1)
        for i in range(count):
            yield x + step * i, y + step * i, w - inset, h - inset
    elif mode == "horizontal":
        for i in range(count):
            top = i * h // count
            yield x, y + top, w, (i + 1) * h // count - top
    elif mode == "vertical":
        for i in range(count):
            left = i * w // count
            yield x + left, y, (i + 1) * w // count - left, h
    else:
        raise ValueError("Unknown window arrangement.")


def arrange(xids, mode, expected=None):
    """Tile or cascade the selected windows inside the current desktop work area."""
    xids = list(dict.fromkeys(xids))
    if not xids:
        return
    with closing(_Display()) as d:
        if not set(xids).issubset(d.clients()):
            raise RuntimeError("A selected window is no longer open.")
        if expected is not None:
            rows = {row["xid"]: row for row in expected}
            if not set(xids).issubset(rows):
                raise RuntimeError("A selected window is missing from the snapshot.")
            # Check every target before restoring or moving even the first.
            for xid in xids:
                _validate(d, xid, rows[xid])
        pos = 4 * _number(d.read(d.root, "_NET_CURRENT_DESKTOP"))
        area = _words(d.read(d.root, "_NET_WORKAREA"))[pos : pos + 4]
        if len(area) != 4 or not area[2] or not area[3]:
            area = (0, 0, *d.size)
        boxes = list(_rectangles(area, len(xids), mode))
        for xid in xids:
            _restore(d, xid)
        _flush(d.c)
        for xid, (x, y, w, h) in zip(xids, boxes):
            frame = _words(d.read(xid, "_NET_FRAME_EXTENTS"))
            shadow = _words(d.read(xid, "_GTK_FRAME_EXTENTS"))
            if len(frame) == 4:
                w -= frame[0] + frame[1]
                h -= frame[2] + frame[3]
            if len(shadow) == 4:
                x -= shadow[0]
                y -= shadow[2]
                w += shadow[0] + shadow[1]
                h += shadow[2] + shadow[3]
            # NorthWestGravity, x/y/width/height supplied, source = pager.
            d.message(xid, "_NET_MOVERESIZE_WINDOW", 1 | 0xF00 | 0x2000, x, y, max(w, 1), max(h, 1))
        d.finish()
