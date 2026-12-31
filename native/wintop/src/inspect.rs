//! Read-only live property sheets. Ignore results for dismissed pages.
use crate::{
    actions::{find, Job},
    dialog::{Cmd, Dialog, Mode, Topic},
    spec::*,
    table::*,
    App,
};
use serde_json::{json, Value as V};
use std::collections::{HashMap, HashSet};

fn family(s: &V, root: &V) -> Vec<(String, Cmd)> {
    let Some(target) = find(s, root) else {
        return vec![];
    };
    let mut process = HashMap::new();
    let mut children: HashMap<u64, Vec<&V>> = HashMap::new();
    for p in list(&s["processes"]) {
        if let Some(pid) = p["pid"].as_u64() {
            process.insert(pid, p);
            if let Some(ppid) = p["ppid"].as_u64() {
                children.entry(ppid).or_default().push(p)
            }
        }
    }
    let mut parents = vec![];
    let mut seen = HashSet::new();
    let pid = target["pid"].as_u64().unwrap();
    seen.insert(pid);
    let mut p = target;
    while let Some(parent) = p["ppid"].as_u64().and_then(|id| process.get(&id).copied()) {
        if num(&parent["start"]) > num(&p["start"]) || !seen.insert(parent["pid"].as_u64().unwrap())
        {
            break;
        }
        parents.push(parent);
        p = parent;
    }
    let mut pairs = vec![];
    for (i, p) in parents.iter().rev().enumerate() {
        pairs.push((vec![false; i.min(16)], *p))
    }
    let mut stack = vec![(vec![false; parents.len().min(16)], target)];
    while let Some((branches, p)) = stack.pop() {
        if let Some(kids) = children.get(&p["pid"].as_u64().unwrap()) {
            let mut last = true;
            for &child in kids.iter().rev() {
                if num(&child["start"]) < num(&p["start"])
                    || !seen.insert(child["pid"].as_u64().unwrap())
                {
                    continue;
                }
                let mut next = branches[branches.len().saturating_sub(15)..].to_vec();
                next.push(!last);
                last = false;
                stack.push((next, child));
            }
        }
        pairs.push((branches, p));
    }
    pairs
        .into_iter()
        .map(|(branches, p)| {
            let mut prefix = String::new();
            if let Some((more, ancestors)) = branches.split_last() {
                for v in ancestors {
                    prefix += if *v { "│ " } else { "  " }
                }
                prefix += if *more { "├─" } else { "└─" };
            }
            let marker = if p["pid"] == pid { ">" } else { " " };
            let line = format!(
                "{marker}{:>8} {:>7} {:>10} {:>10}  {prefix}{}",
                text(&p["pid"]),
                f_pct(&p["cpu"]),
                size(num(&p["rss"])),
                size(num(&p["vram"])),
                name(p)
            );
            (
                line,
                Cmd::Process(json!({"pid":p["pid"],"start":p["start"]})),
            )
        })
        .collect()
}
fn f_pct(v: &V) -> String {
    v.as_f64()
        .map(|x| format!("{x:.1}%"))
        .unwrap_or_else(|| "—".into())
}
fn property_lines(p: &V, data: &V, section: usize) -> Vec<String> {
    let mut lines = vec![];
    match section {
        0 => {
            for k in [
                "name",
                "pid",
                "ppid",
                "user",
                "status",
                "started",
                "cpu",
                "time",
                "threads",
                "priority",
                "nice",
                "fds",
                "session",
                "gpu",
                "engine",
                "vram",
                "read_rate",
                "write_rate",
                "read",
                "write",
            ] {
                if let Some(col) = COLS[PROC].iter().find(|c| c.key == k) {
                    lines.push(format!("{:<20} {}", col.title, value(p, *col)))
                }
            }
            lines.push(format!(
                "Executable           {}",
                text(&data["exe"]).if_empty(&text(&p["exe"]))
            ));
            lines.push(format!("Working directory    {}", text(&data["cwd"])));
            lines.push(format!(
                "Command Line         {}",
                safe_command(if data["command"].is_null() {
                    &p["command"]
                } else {
                    &data["command"]
                })
            ));
        }
        1 => {
            for k in ["rss", "vms", "peak", "shared", "faults", "vram"] {
                if let Some(col) = COLS[PROC].iter().find(|c| c.key == k) {
                    lines.push(format!("{:<20} {}", col.title, value(p, *col)))
                }
            }
            if let Some(memory) = data["memory"].as_object() {
                for (k, n) in memory {
                    lines.push(format!("{k:<20} {}", size(num(n))))
                }
            }
        }
        2 => {
            lines.push("      TID     CPU Time    CPU    Priority    State    Name".into());
            for t in list(&data["threads"]) {
                lines.push(format!(
                    "{:>9} {:>12} {:>6} {:>11} {:>8}    {}",
                    text(&t["tid"]),
                    duration(num(&t["cpu_time"])),
                    text(&t["cpu"]),
                    text(&t["priority"]),
                    text(&t["state"]),
                    name(t)
                ))
            }
        }
        _ => {
            lines.push("     FD    Type             Target".into());
            if let Some(error) = data["files_error"].as_str() {
                lines.push(error.into());
            }
            for t in list(&data["files"]) {
                lines.push(format!(
                    "{:>7}    {:<16} {}",
                    text(&t["fd"]),
                    text(&t["type"]),
                    text(&t["target"])
                ))
            }
        }
    }
    if section > 1 && lines.len() == 1 {
        lines.push("No entries reported.".into())
    }
    lines
}
trait Fallback {
    fn if_empty(self, fallback: &str) -> String;
}
impl Fallback for String {
    fn if_empty(self, fallback: &str) -> String {
        if self.is_empty() {
            fallback.into()
        } else {
            self
        }
    }
}

fn resources(page: &str, data: &V) -> Vec<String> {
    let mut rows = vec![];
    match page {
        "Disk I/O" => {
            let activity = |p: &V| {
                p["read_rate"].as_f64().unwrap_or(0.) + p["write_rate"].as_f64().unwrap_or(0.)
            };
            let mut ps: Vec<_> = list(&data["processes"])
                .iter()
                .filter(|p| activity(p) > 0.)
                .collect();
            ps.sort_by(|a, b| activity(b).total_cmp(&activity(a)));
            rows.push("     PID       Read/s      Write/s        Total/s   Image Name".into());
            for p in ps {
                rows.push(format!(
                    "{:>8} {:>12} {:>12} {:>14}   {}",
                    text(&p["pid"]),
                    rate(num(&p["read_rate"])),
                    rate(num(&p["write_rate"])),
                    rate(activity(p)),
                    name(p)
                ))
            }
        }
        "Connections" => {
            rows.push(
                "     PID   Protocol  Local Address              Remote Address             State"
                    .into(),
            );
            for r in list(data) {
                rows.push(format!(
                    "{:>8}   {:<9} {:<26} {:<26} {:<13} {}",
                    text(&r["pid"]),
                    text(&r["protocol"]),
                    text(&r["local"]),
                    text(&r["remote"]),
                    text(&r["status"]),
                    name(r)
                ))
            }
        }
        _ => {
            rows.push("Device              FS              Total        Used        Free      Use   Mount".into());
            for r in list(data) {
                rows.push(format!(
                    "{:<19} {:<9} {:>11} {:>11} {:>11} {:>8}   {}",
                    text(&r["device"]),
                    text(&r["fs"]),
                    size(num(&r["total"])),
                    size(num(&r["used"])),
                    size(num(&r["free"])),
                    f_pct(&r["percent"]),
                    text(&r["mount"])
                ))
            }
        }
    }
    if rows.len() == 1 {
        rows.push("No entries reported.".into())
    }
    rows
}

impl App {
    pub fn info(&mut self, topic: Topic) {
        let title = match &topic {
            Topic::Help => "wintop Help".into(),
            Topic::Resource(_) => "Resource Monitor".into(),
            Topic::Sensors => {
                if list(&self.s["temperatures"]).is_empty() {
                    self.message("No temperature readings available.");
                    return;
                }
                "Temperatures".into()
            }
            Topic::Properties(p) => format!("{} Properties  (PID {})", name(p), p["pid"]),
            Topic::Row(page, _) => format!("{}  -  Details", TABS[*page]),
        };
        self.popup = Some(Dialog::new(title, Mode::Info(topic)));
        self.live_dialog()
    }
    pub fn show_tree(&mut self, root: V) {
        let mut d = Dialog::new(
            format!("Process Tree  -  {}   PID {}", name(&root), root["pid"]),
            Mode::Tree(root),
        );
        d.items = if let Mode::Tree(ref r) = d.mode {
            family(&self.s, r)
        } else {
            vec![]
        };
        d.pos = d
            .items
            .iter()
            .position(|(line, _)| line.starts_with('>'))
            .unwrap_or_default();
        self.popup = Some(d)
    }
    pub fn live_dialog(&mut self) {
        let Some(mut d) = self.popup.take() else {
            return;
        };
        let mut request = None;
        match &d.mode {
            Mode::Tree(r) => {
                let selected = d.items.get(d.pos).and_then(|(_, cmd)| match cmd {
                    Cmd::Process(p) => Some(p.clone()),
                    _ => None,
                });
                d.items = family(&self.s, r);
                if let Some(selected) = selected {
                    if let Some(pos) = d
                        .items
                        .iter()
                        .position(|(_, cmd)| matches!(cmd,Cmd::Process(p) if p==&selected))
                    {
                        d.pos = pos
                    } else {
                        d.items.clear();
                        d.pos = 0;
                        d.mode = Mode::Notice;
                        d.lines = vec!["The selected process has exited.".into()]
                    }
                }
            }
            Mode::Info(topic) => {
                let page = topic.pages()[d.section];
                match topic {
                    Topic::Help => {
                        d.lines = match d.section {
                            0 => HELP.iter().map(|s| s.to_string()).collect(),
                            1 => NOTES.iter().map(|s| s.to_string()).collect(),
                            _ => {
                                let mut lines = vec![
                                    format!(
                                        "wintop   /   Classic Task Manager for {}",
                                        std::env::consts::OS
                                    ),
                                    "GNU General Public License v3".to_string(),
                                ];
                                for k in ["window_error", "gpu_error", "net_warning"] {
                                    if let Some(msg) = self.s[k].as_str().filter(|s| !s.is_empty())
                                    {
                                        lines.push(msg.to_owned())
                                    }
                                }
                                lines.extend(list(&self.s["warnings"]).iter().map(text));
                                lines
                            }
                        }
                    }
                    Topic::Sensors => {
                        d.lines.clear();
                        d.temps.clear();
                        for r in list(&self.s["temperatures"]) {
                            if let Some(t) = r["celsius"].as_f64() {
                                d.temps.push(t);
                                let reading =
                                    format!("{t:.1}{}", if self.ascii { "C" } else { "°C" });
                                let mut line =
                                    format!("{reading:<10}{}   {}", name(r), text(&r["source"]));
                                if let Some(age) = r["age"].as_u64() {
                                    line += &format!("   cached {age} s ago")
                                }
                                d.lines.push(line)
                            }
                        }
                        if d.lines.is_empty() {
                            d.lines.push("No temperature readings available.".into())
                        }
                    }
                    Topic::Row(page, key) => {
                        let raw = source(&self.s, *page, &self.opt);
                        let v = &self.views[*page];
                        d.lines.clear();
                        if let Some(r) = v.item(raw).filter(|r| id(*page, r) == *key) {
                            if let Some(notes) = r["usage_tip"].as_str() {
                                d.lines.extend(notes.lines().map(String::from));
                                d.lines.push(String::new())
                            }
                            for col in v.cols() {
                                if col.key != "temp" || r["temp"].is_number() {
                                    d.lines
                                        .push(format!("{:<20}  {}", col.title, value(r, col)))
                                }
                            }
                        } else {
                            d.lines.push("The selected entry has gone away.".into())
                        }
                    }
                    Topic::Properties(p) => {
                        if find(&self.s, p).is_some() {
                            request =
                                Some(json!({"op":"details","pid":p["pid"],"start":p["start"]}))
                        } else {
                            d.lines = vec!["The original process has exited.".into()]
                        }
                    }
                    Topic::Resource(_) => match page {
                        "Disk I/O" => d.lines = resources(page, &self.s),
                        "Connections" => request = Some(json!({"op":"connections"})),
                        _ => request = Some(json!({"op":"volumes"})),
                    },
                }
            }
            _ => (),
        }
        if let Some(req) = request {
            if d.lines.is_empty() {
                d.lines.push("Reading...".into())
            }
            if d.pending.is_none() && self.work.send(Job::Read(d.id, d.section, req)).is_ok() {
                d.pending = Some(d.section)
            }
        }
        self.popup = Some(d)
    }
    pub fn receive_page(&mut self, data: Result<V, String>) {
        let Some(d) = self.popup.as_mut() else { return };
        let Mode::Info(t) = &d.mode else { return };
        d.lines = match data {
            Err(e) => vec![e],
            Ok(v) => match t {
                Topic::Resource(_) => resources(t.pages()[d.section], &v),
                Topic::Properties(r) => {
                    if let Some(p) = find(&self.s, r) {
                        property_lines(p, &v, d.section)
                    } else {
                        vec!["The original process has exited.".into()]
                    }
                }
                _ => return,
            },
        }
    }
}
