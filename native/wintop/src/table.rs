//! Stable row identity, sortable columns, and bounded rendering. Views store
//! indices into the current snapshot. No PID or row offset alone is a target.
use crate::screen::*;
use crate::spec::*;
use chrono::{DateTime, Local};
use regex::Regex;
use serde_json::{json, Value as V};
use std::{
    cmp::Ordering,
    collections::{HashMap, HashSet},
    sync::LazyLock,
};

pub const APPS: usize = 0;
pub const PROC: usize = 1;
pub const SVC: usize = 2;
pub const PERF: usize = 3;
pub const NET: usize = 4;
pub const USERS: usize = 5;
pub const GPU: usize = 6;
pub const DISKS: usize = 7;
pub const ADAPTERS: usize = 8;

pub fn portable(s: &V) -> bool {
    matches!(s["platform"].as_str(), Some("macos" | "windows"))
}
pub fn list(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub fn text(v: &V) -> String {
    match v {
        V::Null => String::new(),
        V::String(s) => s.clone(),
        v => v.to_string(),
    }
}
pub fn name(v: &V) -> &str {
    v["name"].as_str().unwrap_or_default()
}
pub fn num(v: &V) -> f64 {
    v.as_f64().unwrap_or(f64::NAN)
}
pub fn sum(rows: &[V], key: &str) -> f64 {
    rows.iter()
        .filter_map(|r| r[key].as_f64())
        .reduce(|a, b| a + b)
        .unwrap_or(f64::NAN)
}
pub fn size(mut n: f64) -> String {
    if !n.is_finite() {
        return "—".into();
    }
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"] {
        if n.abs() < 1024. || unit == "PB" {
            return if unit == "B" || n >= 100. {
                format!("{n:.0} {unit}")
            } else {
                format!("{n:.1} {unit}")
            };
        }
        n /= 1024.;
    }
    unreachable!()
}
pub fn number(n: f64) -> String {
    if !n.is_finite() {
        return "-".into();
    }
    let s = format!("{n:.0}");
    let mut out = String::new();
    for (i, c) in s.char_indices() {
        if i > 0 && (s.len() - i) % 3 == 0 && !s[..i].ends_with('-') {
            out.push(',')
        }
        out.push(c)
    }
    out
}
pub fn pct(n: f64) -> String {
    if n.is_finite() {
        format!("{n:.0}%")
    } else {
        "-".into()
    }
}
pub fn rate(n: f64) -> String {
    if n.is_finite() {
        format!("{}/s", size(n))
    } else {
        "-".into()
    }
}
pub fn duration(t: f64) -> String {
    if !t.is_finite() {
        return "—".into();
    }
    let n = t as u64;
    format!("{}:{:02}:{:02}", n / 3600, n / 60 % 60, n % 60)
}

static SECRET: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)pass(word|wd|phrase)?$|token|secret|credential|authoriz|auth$|api.?key|private.?key|access.?key|cookie|bearer|session.?id|client.?key").unwrap()
});
static KEY: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|eyJ)[A-Za-z0-9._-]{12,}").unwrap()
});
pub fn safe_command(s: &V) -> String {
    let args = match s {
        V::Array(args) => args.iter().map(text).collect(),
        V::String(s) => match shell_words::split(s) {
            Ok(a) => a,
            Err(_) => return "—".to_owned(),
        },
        _ => return "—".to_string(),
    };
    let mut out = vec![];
    let mut hide = false;
    for arg in args {
        if hide {
            out.push("[hidden]".to_string());
            hide = false;
            continue;
        }
        let (key, eq) = arg
            .split_once('=')
            .map_or((&*arg, false), |(k, _)| (k, true));
        if !out.is_empty()
            && (matches!(key, "--eval" | "--command" | "-e")
                || (key.starts_with('-') && key.ends_with('c')))
            && out.iter().take(1).chain(out.last()).any(|x| {
                let s = x.rsplit(['/', '\\']).next().unwrap_or(x);
                matches!(
                    s,
                    "bash" | "sh" | "zsh" | "dash" | "ksh" | "fish" | "node" | "perl" | "ruby"
                ) || s.starts_with("python")
            })
        {
            out.push(format!("{key} [script hidden]"));
            break;
        }
        if (key.starts_with('-') || eq) && SECRET.is_match(key) {
            hide = !eq;
            out.push(if eq {
                format!("{key}=[hidden]")
            } else {
                key.to_owned()
            });
        } else if (arg.contains([':', ' ']) && SECRET.is_match(&arg)) || KEY.is_match(&arg) {
            out.push("[hidden]".into())
        } else if arg.contains("://") && arg.contains(['?', '@']) {
            out.push("[URL hidden]".into())
        } else {
            out.push(arg)
        }
    }
    out.join(" ")
}
pub fn value(row: &V, col: Col) -> String {
    let key = col.key;
    let v = &row[key];
    let n = num(v);
    if v.is_null() || v == "" {
        return if key == "temp" {
            String::new()
        } else {
            "—".to_string()
        };
    }
    if matches!(key, "rss" | "vram" | "vms" | "peak" | "shared") {
        return size(n);
    }
    if matches!(key, "queue" | "latency" | "read_ms" | "write_ms") {
        return format!("{n:.2}");
    }
    match col.kind {
        "command" => safe_command(v),
        "pct" if n < 0.1 && n > 0. => "<0.1%".into(),
        "pct" => format!("{n:.1}%"),
        "rate" => rate(n),
        "size" | "kb" => size(n),
        "number" => number(n),
        "temperature" => format!("{n:.1} °C"),
        "cpu_time" => duration(n),
        "stamp" => DateTime::from_timestamp(n as i64, 0)
            .map(|t| {
                t.with_timezone(&Local)
                    .format("%Y-%m-%d %H:%M:%S")
                    .to_string()
            })
            .unwrap_or_default(),
        "desktop" => {
            if n < 0. {
                "All".to_string()
            } else {
                (n as u64 + 1).to_string()
            }
        }
        "speed" if n >= 1000. => format!("{} Gbps", n / 1000.),
        "speed" => format!("{n} Mbps"),
        _ => text(v),
    }
}
fn matches_query(r: &V, q: &str) -> bool {
    if q.is_empty() {
        return true;
    }
    if let Some((field, val)) = q.split_once(':') {
        if field == "user" && !val.is_empty() {
            let user = text(&r["user"]).to_lowercase();
            return user == val || user.rsplit('\\').next() == Some(val);
        }
        if field == "uid" && !val.is_empty() {
            return text(&r["uid"]).to_lowercase() == val;
        }
        if matches!(field, "pid" | "ppid") && val.parse::<u64>().is_ok() {
            return text(&r[field]) == val;
        }
    }
    [
        "name",
        "title",
        "app",
        "description",
        "user",
        "pid",
        "exe",
        "model",
        "ip",
        "status",
        "client",
        "scope",
    ]
    .iter()
    .any(|k| text(&r[*k]).to_lowercase().contains(q))
        || (!r["command"].is_null() && safe_command(&r["command"]).to_lowercase().contains(q))
}
pub fn id(page: usize, r: &V) -> String {
    if page == NET && r["id"].is_null() {
        return json!([r["pid"], r["start"], r["name"]]).to_string();
    }
    if page == SVC && r["unit"].is_null() {
        return json!([r["scope"], r["name"]]).to_string();
    }
    serde_json::to_string(&IDS[page].iter().map(|k| &r[*k]).collect::<Vec<_>>()).unwrap_or_default()
}

pub struct Options {
    pub all: bool,
    pub kernel_threads: bool,
    pub virtuals: bool,
    pub local: bool,
    pub device: usize,
    pub logical: bool,
    pub kernel: bool,
}
impl Default for Options {
    fn default() -> Self {
        Self {
            all: true,
            kernel_threads: false,
            virtuals: false,
            local: true,
            device: 0,
            logical: false,
            kernel: false,
        }
    }
}
pub fn source<'a>(s: &'a V, page: usize, opt: &Options) -> &'a [V] {
    let key = match page {
        APPS => "windows",
        PROC => "processes",
        SVC => "services",
        USERS => "users",
        NET => {
            if opt.local {
                "net_apps"
            } else {
                "net_external"
            }
        }
        ADAPTERS => "net",
        GPU => "gpu_clients",
        DISKS => "disks",
        _ => "",
    };
    list(&s[key])
}
pub fn gpu_rows(s: &mut V, idx: usize) {
    let d = &s["gpus"][idx];
    let mut rows = vec![];
    if let Some(map) = d["processes"].as_object() {
        let procs: HashMap<_, _> = list(&s["processes"])
            .iter()
            .filter_map(|p| Some((p["pid"].as_u64()?, p)))
            .collect();
        for (pid, r) in map {
            let Ok(pid) = pid.parse::<u64>() else {
                continue;
            };
            let mut p=procs.get(&pid).map(|p|(*p).clone()).unwrap_or_else(||json!({"pid":pid,"name":r["name"].as_str().map(String::from).unwrap_or_else(||format!("PID {pid}"))}));
            p["device"] = d["uuid"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map_or_else(|| d["index"].clone(), V::from);
            for (field, key) in [
                ("gpu", "gpu"),
                ("vram", "used"),
                ("engine", "type"),
                ("memory", "memory"),
                ("encoder", "encoder"),
                ("decoder", "decoder"),
            ] {
                p[field] = r[key].clone();
            }
            rows.push(p)
        }
    }
    s["gpu_clients"] = V::Array(rows);
}
pub struct View {
    pub page: usize,
    pub key: &'static str,
    pub desc: bool,
    pub columns: Vec<&'static str>,
    pub query: String,
    pub left: usize,
    pub top: usize,
    pub height: usize,
    pub rows: Vec<usize>,
    pub pos: Option<usize>,
    pub marked: HashSet<String>,
    temp: bool,
    selected: Option<String>,
}
impl View {
    pub fn new(page: usize) -> Self {
        let (key, desc) = DEFAULTS[page];
        Self {
            page,
            key,
            desc,
            columns: COLS[page]
                .iter()
                .filter(|c| c.shown)
                .map(|c| c.key)
                .collect(),
            query: String::new(),
            left: 0,
            top: 0,
            height: 1,
            rows: vec![],
            pos: None,
            marked: HashSet::new(),
            temp: false,
            selected: None,
        }
    }
    /// Keep the same tables on macOS, but default to Darwin's available
    /// counters. Optional columns can still be enabled from the View menu.
    pub fn mac_defaults(&mut self) {
        let (omit, add): (&[&str], &[&str]) = match self.page {
            APPS => (&["gpu", "vram"], &["members", "pid"]),
            PROC => (&["gpu", "vram"], &["threads", "time"]),
            USERS => (&["seat", "started"], &[]),
            SVC => (&["description"], &[]),
            ADAPTERS => (
                &["usage", "speed", "status"],
                &["received", "sent", "errors"],
            ),
            DISKS => (&["busy", "queue", "inflight"], &["reads", "writes"]),
            _ => return,
        };
        self.columns.retain(|k| !omit.contains(k));
        self.columns.extend_from_slice(add);
    }
    pub fn cols(&self) -> impl Iterator<Item = Col> + '_ {
        COLS[self.page]
            .iter()
            .copied()
            .filter(|c| self.temp || c.key != "temp")
    }
    pub fn shown(&self) -> impl Iterator<Item = Col> + '_ {
        self.cols().filter(|c| self.columns.contains(&c.key))
    }
    pub fn item<'a>(&self, raw: &'a [V]) -> Option<&'a V> {
        raw.get(*self.rows.get(self.pos?)?)
    }
    pub fn choose(&mut self, raw: &[V], pos: Option<usize>) {
        self.pos = pos.filter(|&n| n < self.rows.len());
        self.selected = self.item(raw).map(|r| id(self.page, r));
        if let Some(key) = &self.selected {
            if self
                .rows
                .iter()
                .filter(|&&i| id(self.page, &raw[i]) == *key)
                .nth(1)
                .is_some()
            {
                self.pos = None;
                self.selected = None;
            }
        }
        self.reveal()
    }
    pub fn move_by(&mut self, raw: &[V], d: i32) {
        if self.rows.is_empty() {
            return;
        }
        let pos = self
            .pos
            .map_or(self.top as i32 - i32::from(d > 0), |p| p as i32);
        self.choose(
            raw,
            Some((pos.saturating_add(d)).clamp(0, self.rows.len() as i32 - 1) as usize),
        )
    }
    fn reveal(&mut self) {
        let h = self.height.max(1);
        self.top = self.top.min(self.rows.len().saturating_sub(h));
        if let Some(p) = self.pos {
            self.top = self.top.clamp((p + 1).saturating_sub(h), p)
        }
    }
    pub fn sort(&mut self, key: &'static str) {
        self.desc = if self.key == key {
            !self.desc
        } else {
            self.cols()
                .find(|c| c.key == key)
                .is_some_and(|c| !matches!(c.kind, "" | "stamp"))
        };
        self.key = key
    }
    pub fn update(&mut self, s: &V, opt: &Options, first: bool) {
        let raw = source(s, self.page, opt);
        if self.page == DISKS {
            self.temp = raw.iter().any(|r| r["temp"].is_number());
            if !self.temp {
                if self.key == "temp" {
                    self.key = "name";
                    self.desc = false
                }
                if self.shown().next().is_none() {
                    self.columns.insert(0, "name");
                }
            }
        }
        let has_phys = self.page == ADAPTERS && raw.iter().any(|r| r["physical"] == true);
        let q = self.query.trim().to_lowercase();
        self.rows.clear();
        self.rows.extend(
            raw.iter()
                .enumerate()
                .filter(|(_, r)| {
                    match self.page {
                        PROC if (!opt.all && (s["uid"].is_null() || r["uid"] != s["uid"]))
                            || (!opt.kernel_threads && r["kernel"] == true) =>
                        {
                            return false
                        }
                        ADAPTERS if has_phys && !opt.virtuals && r["physical"] != true => {
                            return false
                        }
                        _ => (),
                    }
                    matches_query(r, &q)
                })
                .map(|(idx, _)| idx),
        );
        let key = self.key;
        let reverse = self.desc;
        if COLS[self.page]
            .iter()
            .any(|c| c.key == key && matches!(c.kind, "" | "command"))
        {
            self.rows.sort_by_cached_key(|&i| {
                let r = &raw[i];
                let t = if key == "command" {
                    safe_command(&r[key])
                } else {
                    text(&r[key])
                }
                .to_lowercase();
                (t.is_empty() != reverse, t)
            });
            if reverse {
                self.rows.reverse()
            }
        } else {
            self.rows.sort_by(
                |&i, &j| match (raw[i][key].as_f64(), raw[j][key].as_f64()) {
                    (Some(a), Some(b)) => {
                        if reverse {
                            b.total_cmp(&a)
                        } else {
                            a.total_cmp(&b)
                        }
                    }
                    (None, Some(_)) => Ordering::Greater,
                    (Some(_), None) => Ordering::Less,
                    _ => Ordering::Equal,
                },
            );
        }
        if !self.marked.is_empty() {
            let active: HashSet<_> = self.rows.iter().map(|&i| id(self.page, &raw[i])).collect();
            self.marked.retain(|k| active.contains(k));
        }
        if first && !self.rows.is_empty() {
            let mut initial = 0;
            if matches!(self.page, DISKS | ADAPTERS) {
                let score = |i: usize| {
                    let r = &raw[self.rows[i]];
                    (
                        r["status"] == "Connected",
                        ["tx", "rx", "read_rate", "write_rate"]
                            .iter()
                            .filter_map(|k| r[*k].as_f64())
                            .sum::<f64>(),
                    )
                };
                for i in 1..self.rows.len() {
                    if score(i) > score(initial) {
                        initial = i
                    }
                }
            }
            self.choose(raw, Some(initial))
        } else if let Some(target) = &self.selected {
            let mut hits = self
                .rows
                .iter()
                .enumerate()
                .filter(|(_, i)| id(self.page, &raw[**i]) == *target);
            self.pos = hits.next().map(|(n, _)| n);
            if hits.next().is_some() {
                self.pos = None
            }
            if self.pos.is_none() {
                self.selected = None
            }
        }
        self.reveal();
    }
    fn fields(&mut self, w: usize) -> Vec<(Col, &'static str, usize, usize)> {
        let mut cols: Vec<_> = self.shown().collect();
        self.left = self.left.min(cols.len().saturating_sub(2));
        if self.left > 0 {
            cols.drain(1..1 + self.left);
        }
        let mut fields: Vec<_> = cols
            .into_iter()
            .map(|c| {
                let title = if w < 112 { c.short } else { c.title };
                let mut n = if w < 98 { c.compact } else { c.width };
                let mut min = c.min;
                if self.page == DISKS && self.temp && w < 98 {
                    match c.key {
                        "capacity" => n = 8,
                        "read_rate" | "write_rate" => n = 10,
                        "temp" => n = 7,
                        "model" => min = 12,
                        _ => (),
                    }
                }
                if self.page == NET && c.key == "name" && w >= 75 {
                    min = 16;
                }
                n = n
                    .max(title.len() + 1 + usize::from(c.key == self.key))
                    .max(if c.kind == "pct" { 7 } else { 0 });
                (c, title, n, if min == 0 { n } else { n.min(min) })
            })
            .collect();
        while fields.len() > 1 && fields.iter().map(|f| f.3).sum::<usize>() > w {
            fields.pop();
        }
        while fields.len() > 1 && fields.iter().map(|f| f.2).sum::<usize>() > w {
            let f = fields.iter_mut().max_by_key(|f| f.2 - f.3).unwrap();
            f.2 -= 1;
        }
        if !fields.is_empty() {
            fields[0].2 = fields[0].2.min(w);
            let spare = w.saturating_sub(fields.iter().map(|f| f.2).sum::<usize>());
            let i = fields
                .iter()
                .position(|f| matches!(f.0.key, "description" | "command" | "model" | "exe"))
                .unwrap_or(0);
            fields[i].2 += spare;
        }
        fields
    }
    pub fn draw(&mut self, c: &mut Canvas, a: Area, raw: &[V], empty: &str) {
        if a.h < 2 || a.w < 12 {
            return;
        }
        self.height = (a.h - 1) as usize;
        self.reveal();
        let bar = self.rows.len() > self.height;
        let inner = a.w - i32::from(bar);
        let fields = self.fields(inner as usize);
        c.fill(a, ' ', Paper);
        c.fill(a.at(0, 0, a.w, 1), ' ', Face);
        let mut x = a.x;
        for (col, label, width, _) in &fields {
            let n = *width as i32;
            let sort = col.key == self.key;
            let mark = if !sort {
                ""
            } else if self.desc {
                "▼"
            } else {
                "▲"
            };
            let title = fit(label, n - 1 - i32::from(sort), c.ascii, false) + mark;
            c.button(
                x,
                a.y,
                &title,
                if sort { Sort } else { Bold },
                Hit::Sort(col.key),
            );
            c.put(x + n - 1, a.y, "│", Shade);
            x += n;
        }
        if self.rows.is_empty() {
            c.put(a.x + 1, a.y + 1, fit(empty, inner - 2, c.ascii, false), Dim)
        }
        for (i, &idx) in self
            .rows
            .iter()
            .enumerate()
            .skip(self.top)
            .take(self.height)
        {
            let y = a.y + 1 + (i - self.top) as i32;
            let r = &raw[idx];
            let mut x = a.x;
            let marked = !self.marked.is_empty() && self.marked.contains(&id(self.page, r));
            let selected = self.pos == Some(i) || marked;
            for (col, _, width, _) in &fields {
                let n = *width as i32;
                let right = !matches!(col.kind, "" | "command" | "stamp");
                let role = if selected {
                    Selected
                } else if matches!(r["status"].as_str(), Some("Not Responding" | "Failed")) {
                    Danger
                } else if right {
                    Numeric
                } else {
                    Paper
                };
                if col.kind == "temperature" {
                    c.fill(Area::new(x, y, n, 1), ' ', role);
                    if let Some(t) = r[col.key].as_f64() {
                        let prec = if n >= 9 { 1 } else { 0 };
                        c.temp(
                            x + n
                                - 1
                                - if c.ascii { 1 } else { 2 }
                                - format!("{t:.prec$}").len() as i32,
                            y,
                            t,
                            prec,
                            role,
                        );
                    }
                } else {
                    let mut s = value(r, *col);
                    if marked && x == a.x {
                        s.insert_str(0, "* ")
                    }
                    c.put(x, y, fit(&s, n - 1, c.ascii, right) + " ", role);
                }
                x += n;
            }
            c.hit(Area::new(a.x, y, inner, 1), Hit::Row(i));
        }
        if bar {
            let size = (self.height * self.height / self.rows.len()).max(1);
            let first = (self.height - size) * self.top / (self.rows.len() - self.height);
            for j in 0..self.height {
                let ch = if j >= first && j < first + size {
                    "█"
                } else {
                    "░"
                };
                c.button(
                    a.x + a.w - 1,
                    a.y + 1 + j as i32,
                    ch,
                    Shade,
                    Hit::Row(j * (self.rows.len() - 1) / self.height.saturating_sub(1).max(1)),
                );
            }
        }
    }
}
