//! EWMH window list and commands. XRes, never a client-supplied PID, verifies ownership.
use anyhow::{ensure, Context, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet},
    time::{Duration, Instant},
};
use x11rb::{
    connection::Connection,
    protocol::{
        res::{self, ClientIdMask, ClientIdSpec},
        xproto::*,
        Event,
    },
    rust_connection::RustConnection,
};
const PROPS: [&str; 7] = [
    "_NET_WM_NAME",
    "WM_NAME",
    "WM_CLASS",
    "_NET_WM_DESKTOP",
    "_NET_WM_WINDOW_TYPE",
    "_NET_WM_STATE",
    "WM_PROTOCOLS",
];
const EXTRA: [&str; 23] = [
    "_NET_WM_WINDOW_TYPE_NORMAL",
    "_NET_WM_WINDOW_TYPE_DIALOG",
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
    "_NET_WM_PID",
    "WM_CLIENT_MACHINE",
];
fn stamp() -> u32 {
    static FIRST: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut t) } == 0 {
        (t.tv_sec * 1000 + t.tv_nsec / 1000000) as u32
    } else {
        FIRST.get_or_init(Instant::now).elapsed().as_millis() as u32
    }
}
fn words(v: &[u8]) -> Vec<u32> {
    v.chunks_exact(4)
        .map(|v| u32::from_ne_bytes(v.try_into().unwrap()))
        .collect()
}
fn text(v: &[u8]) -> String {
    String::from_utf8_lossy(v)
        .trim_end_matches('\0')
        .trim()
        .to_string()
}
fn icon(raw: &[u32]) -> Option<String> {
    let mut input = raw;
    let mut best = None;
    while input.len() >= 2 {
        let (w, h) = (input[0], input[1]);
        if w == 0 || h == 0 || w > 2048 || h > 2048 {
            break;
        }
        let count = (w * h) as usize;
        let Some(v) = input.get(2..2 + count) else {
            break;
        };
        let score = w.abs_diff(48) + h.abs_diff(48);
        if w <= 256 && h <= 256 && best.is_none_or(|(s, _, _, _)| score < s) {
            best = Some((score, w, h, v))
        }
        input = &input[2 + count..];
    }
    let (_, w, h, pixels) = best?;
    let bytes: Vec<_> = pixels
        .iter()
        .flat_map(|v| v.rotate_left(8).to_be_bytes())
        .collect();
    let mut out = vec![];
    {
        let mut enc = png::Encoder::new(&mut out, w, h);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        enc.set_compression(png::Compression::Fast);
        enc.write_header().ok()?.write_image_data(&bytes).ok()?;
    }
    Some(STANDARD.encode(out))
}
type IconCacheEntry = (Option<u32>, Option<u64>, Option<String>);
struct State {
    conn: RustConnection,
    root: u32,
    atoms: HashMap<&'static str, u32>,
    res: bool,
    icons: HashMap<u32, IconCacheEntry>,
    pending: HashMap<u32, (u32, Instant, Instant)>,
    last: HashMap<u32, Instant>,
}
impl State {
    fn new(watch: bool) -> Result<Self> {
        let (conn, n) = x11rb::connect(None)?;
        let root = conn.setup().roots[n].root;
        let res = res::query_version(&conn, 1, 2)
            .ok()
            .and_then(|r| r.reply().ok())
            .is_some_and(|v| (v.server_major, v.server_minor) >= (1, 2));
        let cookies = PROPS
            .into_iter()
            .chain(EXTRA)
            .map(|a| Ok((a, conn.intern_atom(false, a.as_bytes())?)))
            .collect::<Result<Vec<_>>>()?;
        let mut atoms = HashMap::new();
        for (a, c) in cookies {
            atoms.insert(a, c.reply()?.atom);
        }
        if watch {
            conn.change_window_attributes(
                root,
                &ChangeWindowAttributesAux::new()
                    .event_mask(EventMask::SUBSTRUCTURE_NOTIFY | EventMask::STRUCTURE_NOTIFY),
            )?
            .check()?
        }
        Ok(Self {
            conn,
            root,
            res,
            atoms,
            icons: HashMap::new(),
            pending: HashMap::new(),
            last: HashMap::new(),
        })
    }
    fn get(&self, x: u32, key: &str) -> Vec<u32> {
        self.conn
            .get_property(
                false,
                x,
                self.atoms[key],
                AtomEnum::ANY,
                0,
                if key == "_NET_WM_ICON" { 524288 } else { 65536 },
            )
            .ok()
            .and_then(|c| c.reply().ok())
            .map(|r| words(&r.value))
            .unwrap_or_default()
    }
    fn send(&self, x: u32, kind: &str, data: [u32; 5]) -> Result<()> {
        let direct = kind == "WM_PROTOCOLS";
        let e = ClientMessageEvent::new(32, x, self.atoms[kind], data);
        let cookie = self.conn.send_event(
            false,
            if direct { x } else { self.root },
            if direct {
                EventMask::NO_EVENT
            } else {
                EventMask::SUBSTRUCTURE_REDIRECT | EventMask::SUBSTRUCTURE_NOTIFY
            },
            e,
        )?;
        if direct && data[0] == self.atoms["_NET_WM_PING"] {
            cookie.ignore_error()
        } else {
            cookie.check()?
        }
        Ok(())
    }
    fn poll(&mut self, watch: bool) -> Result<Vec<V>> {
        for _ in 0..8192 {
            match self.conn.poll_for_event()? {
                None => break,
                Some(Event::PropertyNotify(p)) if p.atom == self.atoms["_NET_WM_ICON"] => {
                    self.icons.remove(&p.window);
                }
                Some(Event::ClientMessage(ev)) if ev.type_ == self.atoms["WM_PROTOCOLS"] => {
                    let d = ev.data.as_data32();
                    if d[0] == self.atoms["_NET_WM_PING"]
                        && self.pending.get(&d[2]).is_some_and(|v| v.0 == d[1])
                    {
                        self.pending.remove(&d[2]);
                    }
                }
                _ => (),
            }
        }
        let clients = self.get(self.root, "_NET_CLIENT_LIST");
        ensure!(
            !clients.is_empty()
                || self
                    .get(self.root, "_NET_SUPPORTED")
                    .contains(&self.atoms["_NET_CLIENT_LIST"]),
            "No EWMH application list"
        );
        let live: HashSet<_> = clients.iter().copied().collect();
        self.icons.retain(|k, _| live.contains(k));
        self.pending.retain(|k, _| live.contains(k));
        self.last.retain(|k, _| live.contains(k));
        let mut requests = vec![];
        for x in clients {
            let mut props = vec![];
            for key in PROPS {
                props.push(self.conn.get_property(
                    false,
                    x,
                    self.atoms[key],
                    AtomEnum::ANY,
                    0,
                    4096,
                )?)
            }
            let owner = if self.res {
                res::query_client_ids(
                    &self.conn,
                    &[ClientIdSpec {
                        client: x,
                        mask: ClientIdMask::LOCAL_CLIENT_PID,
                    }],
                )
                .ok()
            } else {
                None
            };
            requests.push((x, props, owner));
        }
        let mut rows = vec![];
        for (x, props, owner) in requests {
            let v: Vec<Vec<u8>> = props
                .into_iter()
                .map(|c| c.reply().map(|r| r.value).unwrap_or_default())
                .collect();
            let pid = owner
                .and_then(|o| o.reply().ok())
                .and_then(|r| {
                    r.ids
                        .into_iter()
                        .find(|v| v.spec.mask.contains(ClientIdMask::LOCAL_CLIENT_PID))?
                        .value
                        .first()
                        .copied()
                })
                .filter(|&p| p > 0);
            let kind = words(&v[4]);
            let states = words(&v[5]);
            if states.contains(&self.atoms["_NET_WM_STATE_SKIP_TASKBAR"])
                || (!kind.is_empty()
                    && !kind.iter().any(|a| {
                        *a == self.atoms["_NET_WM_WINDOW_TYPE_NORMAL"]
                            || *a == self.atoms["_NET_WM_WINDOW_TYPE_DIALOG"]
                    }))
            {
                continue;
            }
            let app = text(&v[2]).rsplit('\0').next().unwrap_or("").to_owned();
            let Some(title) = [text(&v[0]), text(&v[1]), app.clone()]
                .into_iter()
                .find(|s| !s.is_empty())
            else {
                continue;
            };
            let desk = words(&v[3]).first().copied().map(|d| d as i32);
            let stat = pid
                .map(|id| crate::system::read(format!("/proc/{id}/stat")))
                .unwrap_or_default();
            let mut fields = stat
                .rsplit_once(") ")
                .map(|(_, s)| s)
                .unwrap_or("")
                .split_whitespace();
            let stopped = matches!(fields.next(), Some("T" | "t" | "X" | "Z" | "x"));
            let start = fields.nth(18).and_then(|v| v.parse::<u64>().ok());
            let now = Instant::now();
            let mut hung = stopped;
            if watch {
                if self
                    .icons
                    .get(&x)
                    .is_none_or(|v| (v.0, v.1) != (pid, start))
                {
                    self.conn
                        .change_window_attributes(
                            x,
                            &ChangeWindowAttributesAux::new()
                                .event_mask(EventMask::PROPERTY_CHANGE),
                        )?
                        .ignore_error();
                    self.icons
                        .insert(x, (pid, start, icon(&self.get(x, "_NET_WM_ICON"))));
                }
                if words(&v[6]).contains(&self.atoms["_NET_WM_PING"]) {
                    let first = self.pending.get(&x).map(|t| t.1).unwrap_or(now);
                    if self
                        .pending
                        .get(&x)
                        .is_none_or(|t| t.2.elapsed() > Duration::from_secs(10))
                        && self
                            .last
                            .get(&x)
                            .is_none_or(|t| t.elapsed() > Duration::from_secs(3))
                    {
                        let time = stamp();
                        self.send(
                            x,
                            "WM_PROTOCOLS",
                            [self.atoms["_NET_WM_PING"], time, x, 0, 0],
                        )?;
                        self.pending.insert(x, (time, first, now));
                        self.last.insert(x, now);
                    }
                    hung |= first.elapsed() >= Duration::from_secs(5);
                }
            }
            rows.push(json!({"xid":x,"pid":pid,"start":start,"verified":pid.is_some()&&start.is_some(),"title":title,"app":app,"desktop":desk,"status":if hung{"Not Responding"}else{"Running"},"minimized":states.contains(&self.atoms["_NET_WM_STATE_HIDDEN"]),"icon_png":self.icons.get(&x).and_then(|v|v.2.as_ref())}));
        }
        self.conn.flush()?;
        Ok(rows)
    }
    fn command(&self, x: u32, cmd: &str) -> Result<()> {
        let a = &self.atoms;
        let time = stamp();
        let activate = || self.send(x, "_NET_ACTIVE_WINDOW", [2, time, 0, 0, 0]);
        match cmd {
            "validate" => (),
            "close" => {
                ensure!(
                    self.get(x, "WM_PROTOCOLS").contains(&a["WM_DELETE_WINDOW"]),
                    "No normal close protocol"
                );
                self.send(x, "WM_PROTOCOLS", [a["WM_DELETE_WINDOW"], time, 0, 0, 0])?
            }
            "minimize" => self.send(x, "WM_CHANGE_STATE", [3, 0, 0, 0, 0])?,
            "restore" | "maximize" => {
                if self
                    .get(x, "_NET_WM_STATE")
                    .contains(&a["_NET_WM_STATE_HIDDEN"])
                {
                    activate()?;
                }
                if cmd == "restore" {
                    self.send(
                        x,
                        "_NET_WM_STATE",
                        [
                            0,
                            a["_NET_WM_STATE_FULLSCREEN"],
                            a["_NET_WM_STATE_SHADED"],
                            2,
                            0,
                        ],
                    )?;
                }
                self.send(
                    x,
                    "_NET_WM_STATE",
                    [
                        (cmd == "maximize") as u32,
                        a["_NET_WM_STATE_MAXIMIZED_HORZ"],
                        a["_NET_WM_STATE_MAXIMIZED_VERT"],
                        2,
                        0,
                    ],
                )?
            }
            "switch" | "front" => {
                if let Some(&desk) = self.get(x, "_NET_WM_DESKTOP").first() {
                    if desk != u32::MAX
                        && Some(&desk) != self.get(self.root, "_NET_CURRENT_DESKTOP").first()
                    {
                        self.send(self.root, "_NET_CURRENT_DESKTOP", [desk, time, 0, 0, 0])?
                    }
                }
                if cmd == "front" {
                    self.send(x, "_NET_RESTACK_WINDOW", [2, 0, 0, 0, 0])?
                }
                activate()?;
            }
            _ => anyhow::bail!("Unknown window action"),
        }
        Ok(())
    }
}
#[derive(Default)]
pub struct Windows(Option<State>);
impl Windows {
    pub fn sample(&mut self) -> Result<Vec<V>> {
        if self.0.is_none() {
            self.0 = Some(State::new(true)?)
        }
        let out = self.0.as_mut().unwrap().poll(true);
        if out.is_err() {
            self.0 = None;
        }
        out
    }
}
fn rect(area: &[u32], count: u32, i: u32, mode: &str) -> [i64; 4] {
    let (x, y, w, h, n, i) = (
        area[0] as i64,
        area[1] as i64,
        area[2] as i64,
        area[3] as i64,
        count as i64,
        i as i64,
    );
    match mode {
        "horizontal" => [x, y + i * h / n, w, (i + 1) * h / n - i * h / n],
        "vertical" => [x + i * w / n, y, (i + 1) * w / n - i * w / n, h],
        _ => {
            let step = 30.min(w.min(h) / ((n - 1).max(1) * 3));
            [
                x + step * i,
                y + step * i,
                w - step * (n - 1),
                h - step * (n - 1),
            ]
        }
    }
}
pub fn action(req: &V) -> Result<V> {
    let mut state = State::new(false)?;
    let windows = state.poll(false)?;
    let check = |r: &V| -> Result<u32> {
        let now = windows
            .iter()
            .find(|w| w["xid"] == r["xid"])
            .context("Window closed")?;
        if r["pid"].is_number() {
            ensure!(
                now["verified"] == true
                    && now["pid"] == r["pid"]
                    && now["start"] == r["start"]
                    && r["verified"] != false,
                "Window owner changed"
            )
        } else {
            ensure!(
                now["pid"].is_null() && now["app"] == r["app"] && now["title"] == r["title"],
                "Window identity changed"
            )
        }
        Ok(now["xid"].as_u64().unwrap() as u32)
    };
    let cmd = req["action"].as_str().unwrap_or_default();
    if req["op"] == "window" {
        state.command(check(req)?, cmd)?
    } else {
        ensure!(
            matches!(cmd, "horizontal" | "vertical" | "cascade"),
            "Unknown layout"
        );
        let rows = req["windows"]
            .as_array()
            .context("Missing selected windows")?;
        let targets = rows.iter().map(check).collect::<Result<Vec<_>>>()?;
        ensure!(!targets.is_empty(), "Select one or more windows");
        let desk = state
            .get(state.root, "_NET_CURRENT_DESKTOP")
            .first()
            .copied()
            .unwrap_or(0) as usize;
        let areas = state.get(state.root, "_NET_WORKAREA");
        let geo = state.conn.get_geometry(state.root)?.reply()?;
        let fallback = [0, 0, geo.width.into(), geo.height.into()];
        let area = areas
            .get(desk * 4..desk * 4 + 4)
            .filter(|a| a[2] > 0 && a[3] > 0)
            .unwrap_or(&fallback);
        for (i, &x) in targets.iter().enumerate() {
            state.command(x, "restore")?;
            let [mut l, mut t, mut w, mut h] = rect(area, targets.len() as u32, i as u32, cmd);
            for (key, f) in [("_NET_FRAME_EXTENTS", -1), ("_GTK_FRAME_EXTENTS", 1)] {
                let a = state.get(x, key);
                if a.len() == 4 {
                    w += f * (a[0] as i64 + a[1] as i64);
                    h += f * (a[2] as i64 + a[3] as i64);
                    if f == 1 {
                        l -= a[0] as i64;
                        t -= a[2] as i64;
                    }
                }
            }
            state.send(
                x,
                "_NET_MOVERESIZE_WINDOW",
                [0x2f01, l as u32, t as u32, w.max(1) as u32, h.max(1) as u32],
            )?;
        }
    }
    state.conn.flush()?;
    Ok(json!({}))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tiling() {
        assert_eq!(rect(&[1, 2, 101, 301], 2, 1, "vertical"), [51, 2, 51, 301]);
    }
    #[test]
    fn truncated_icon() {
        assert!(icon(&[256, 256, 0]).is_none());
        assert!(icon(&[1, 1, 0xff337788]).is_some());
    }
}
