//! All system changes go through the same identity-checked native core as Qt.
//! Menu and confirmation arguments are copies of the original selection.
use crate::{
    dialog::{Cmd, Dialog, Mode, Topic},
    screen::{clean, Hit},
    spec::*,
    table::*,
    App, Merge,
};
use serde_json::{json, Value as V};
use std::{
    io::Write,
    path::Path,
    process::{Command, Stdio},
    sync::mpsc,
    thread,
};

pub enum Job {
    Control(V),
    Read(u64, usize, V),
    Copy(String),
    Launch(Vec<String>),
    Location(String),
}
pub struct Response {
    dialog: Option<(u64, usize)>,
    data: Result<V, String>,
}
pub fn worker() -> (mpsc::Sender<Job>, mpsc::Receiver<Response>) {
    let (tx, work) = mpsc::channel();
    let (results, rx) = mpsc::channel();
    thread::spawn(move || {
        while let Ok(task) = work.recv() {
            let mut dialog = None;
            let data = match task {
                Job::Control(req) => ctm_core::action(&req),
                Job::Read(id, i, req) => {
                    dialog = Some((id, i));
                    ctm_core::action(&req)
                }
                Job::Copy(s) => clipboard(s).map(|_| V::from("Copied to the clipboard.")),
                Job::Launch(args) => start(args).map(|_| V::from("Task started.")),
                Job::Location(path) => open(path).map(|_| V::from("Opened location.")),
            };
            if results.send(Response { dialog, data }).is_err() {
                break;
            }
        }
    });
    (tx, rx)
}
fn clipboard(s: String) -> Result<(), String> {
    let mut cmd = if cfg!(windows) {
        Command::new("clip.exe")
    } else if cfg!(target_os = "macos") {
        Command::new("pbcopy")
    } else if std::env::var_os("WAYLAND_DISPLAY").is_some() && std::env::var_os("DISPLAY").is_none()
    {
        Command::new("wl-copy")
    } else {
        let mut x = Command::new("xclip");
        x.args(["-selection", "clipboard", "-in"]);
        x
    };
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("Could not start the clipboard utility. {e}"))?;
    let write = child
        .stdin
        .take()
        .ok_or("Cannot access the clipboard")?
        .write_all(s.as_bytes());
    let status = child.wait().map_err(|e| e.to_string())?;
    write.map_err(|e| e.to_string())?;
    if status.success() {
        Ok(())
    } else {
        Err("Clipboard copy failed.".into())
    }
}
fn open(path: String) -> Result<(), String> {
    let command = if cfg!(windows) {
        "explorer.exe"
    } else if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };
    start(vec![command.into(), path])
}
#[cfg(not(windows))]
fn split_launch(s: &str) -> Result<Vec<String>, String> {
    shell_words::split(s).map_err(|e| e.to_string())
}
#[cfg(windows)]
fn split_launch(s: &str) -> Result<Vec<String>, String> {
    use windows_sys::Win32::{Foundation::LocalFree, UI::Shell::CommandLineToArgvW};
    if s.contains('\0') {
        return Err("Invalid command line.".into());
    }
    let line: Vec<u16> = s.encode_utf16().chain([0]).collect();
    let mut count = 0;
    // SAFETY: pass a NUL-terminated UTF-16 buffer. Windows returns a
    // single allocation containing count NUL-terminated argument strings.
    // Copy those strings before releasing the allocation with LocalFree.
    unsafe {
        let args = CommandLineToArgvW(line.as_ptr(), &mut count);
        if args.is_null() {
            return Err(std::io::Error::last_os_error().to_string());
        }
        let mut result = Vec::new();
        for &arg in std::slice::from_raw_parts(args, count as usize) {
            let mut len = 0;
            while *arg.add(len) != 0 {
                len += 1
            }
            result.push(String::from_utf16_lossy(std::slice::from_raw_parts(
                arg, len,
            )));
        }
        LocalFree(args.cast());
        Ok(result)
    }
}

fn start(args: Vec<String>) -> Result<(), String> {
    let Some((program, args)) = args.split_first() else {
        return Ok(());
    };
    let mut cmd = Command::new(program);
    cmd.args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        unsafe {
            cmd.pre_exec(|| {
                if libc::setsid() < 0 {
                    Err(std::io::Error::last_os_error())
                } else {
                    Ok(())
                }
            });
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0000_0200 | 0x0000_0010);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Could not start {program}. {e}"))?;
    thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}
pub fn find<'a>(s: &'a V, r: &V) -> Option<&'a V> {
    if r["start"].is_null() || !r["pid"].is_number() || r["verified"] == false {
        return None;
    }
    list(&s["processes"])
        .iter()
        .find(|p| p["pid"] == r["pid"] && p["start"] == r["start"])
}
fn request(op: &str, row: &V) -> V {
    json!({"op":op,"pid":row["pid"],"start":row["start"]})
}
impl App {
    pub fn error(&mut self, message: impl Into<String>) {
        let mut d = Dialog::new("Task Manager", Mode::Notice);
        d.lines = message.into().lines().map(String::from).collect();
        self.popup = Some(d)
    }
    pub fn complete(&mut self, response: Response) {
        if let Some((id, section)) = response.dialog {
            if let Some(d) = self.popup.as_mut().filter(|d| d.id == id) {
                d.pending = None;
                if d.section == section {
                    self.receive_page(response.data)
                } else {
                    self.live_dialog()
                }
            }
        } else {
            self.running = self.running.saturating_sub(1);
            match response.data {
                Ok(v) => {
                    self.message(v.as_str().unwrap_or("Action completed."));
                    self.refresh = true
                }
                Err(e) => self.error(e),
            }
        }
    }
    fn submit(&mut self, job: Job) {
        if self.running >= 16 {
            self.message("Waiting for previous actions.");
            return;
        }
        if self.work.send(job).is_ok() {
            self.running += 1
        } else {
            self.error("Action worker exited.")
        }
    }
    pub fn launch(&mut self, s: &str) {
        let s = s.trim();
        if s.is_empty() {
            return;
        }
        let s = if let Some(rest) = s.strip_prefix("~/") {
            std::env::var_os("HOME")
                .map(|h| Path::new(&h).join(rest).to_string_lossy().into_owned())
                .unwrap_or_else(|| s.to_string())
        } else {
            s.to_string()
        };
        if Path::new(&s).is_dir()
            || s.starts_with("https://")
            || s.starts_with("http://")
            || s.starts_with("mailto:")
        {
            self.submit(Job::Location(s));
            return;
        }
        let args = if Path::new(&s).is_file() {
            vec![s]
        } else {
            match split_launch(&s) {
                Ok(a) => a,
                Err(e) => {
                    self.error(e.to_string());
                    return;
                }
            }
        };
        self.submit(Job::Launch(args))
    }
    pub fn toggle(&mut self, k: &str) {
        let page = match k {
            "all" => {
                self.opt.all ^= true;
                PROC
            }
            "threads" => {
                self.opt.kernel_threads ^= true;
                PROC
            }
            "virtual" => {
                self.opt.virtuals ^= true;
                ADAPTERS
            }
            "local" => {
                self.opt.local ^= true;
                NET
            }
            "kernel" => {
                self.opt.kernel ^= true;
                return;
            }
            _ => return,
        };
        let v = &mut self.views[page];
        v.update(&self.s, &self.opt, false);
        if page == ADAPTERS && v.pos.is_none() {
            v.choose(source(&self.s, page, &self.opt), Some(0))
        }
    }
    fn marked(&self) -> Vec<&V> {
        let v = &self.views[APPS];
        let windows = list(&self.s["windows"]);
        v.rows
            .iter()
            .map(|&i| &windows[i])
            .filter(|r| v.marked.contains(&id(APPS, r)))
            .collect()
    }
    pub fn copy_row(&mut self) {
        let Some(r) = self.item() else {
            self.message("Select a row first.");
            return;
        };
        let v = &self.views[self.page];
        let rows = if self.page == APPS && !v.marked.is_empty() {
            self.marked()
        } else {
            vec![r]
        };
        let payload = rows
            .iter()
            .map(|r| {
                v.shown()
                    .map(|c| clean(&value(r, c), false).into_owned())
                    .collect::<Vec<_>>()
                    .join("\t")
            })
            .collect::<Vec<_>>()
            .join("\n");
        self.submit(Job::Copy(payload))
    }
    pub fn menu(&mut self, kind: &str, place: Option<(i32, i32)>) {
        let page = self.page;
        let v = &self.views[page];
        let mut d = Dialog::new(TABS[page], Mode::Menu);
        let kind = match (kind, page) {
            ("sort" | "actions", PERF) => "cpu",
            ("actions", GPU) if self.item().is_none() => "gpu",
            ("g", _) => "gpu",
            _ => kind,
        };
        match kind {
            "f" => {
                d.title = "File".into();
                d.place = Some((1, 2));
                d.add("f2", "New Task (Run...)        F2");
                d.add("q", "Exit                    F10")
            }
            "o" => {
                d.title = "Options".into();
                d.place = Some((7, 2));
                for (k, title, flag) in [
                    ("all", "Show Processes From All Users", self.opt.all),
                    ("threads", "Show Kernel Threads", self.opt.kernel_threads),
                    ("virtual", "Show Virtual Adapters", self.opt.virtuals),
                    ("local", "Include Local / Loopback Traffic", self.opt.local),
                    ("kernel", "Show Kernel Times", self.opt.kernel),
                ] {
                    if (k == "kernel" && !self.kernel_times())
                        || (k == "threads" && portable(&self.s))
                    {
                        continue;
                    }
                    d.choice(title, flag, Cmd::Toggle(k))
                }
                d.add("speed", "Update Speed...")
            }
            "v" | "view" => {
                d.title = "View".into();
                d.place = Some((17, 2));
                d.add("f5", "Refresh Now                 F5");
                d.add("speed", "Update Speed...");
                d.add("p", if self.paused { "Resume" } else { "Pause" });
                if page != PERF {
                    for (k, t) in [
                        ("f3", "Filter...                   F3"),
                        ("f6", "Sort By...                  F6"),
                        ("f8", "Select Columns...           F8"),
                        ("i", "Row Details                  I"),
                        ("y", "Copy Row                     Y"),
                    ] {
                        d.add(k, t)
                    }
                }
                if matches!(page, PERF | NET | ADAPTERS | GPU | DISKS) {
                    d.add("z", "Expand Graphs                Z")
                }
                if page == PERF || self.combined() {
                    d.add("cpu", "CPU History...");
                    if !list(&self.s["temperatures"]).is_empty() {
                        d.add("h", "Temperatures                 H")
                    }
                }
                if page == GPU {
                    d.add("g", "Select GPU...")
                }
                d.add("+", "Performance + GPU...         +");
                if self.merge.is_some() {
                    d.add("-", "Separate Performance and GPU -");
                }
                if matches!(page, NET | ADAPTERS) {
                    d.add("n", "Applications / Adapters      N")
                }
                d.add("r", "Resource Monitor             R")
            }
            "+" => {
                d.title = "Performance + GPU".into();
                d.mode = Mode::Merge;
                d.place = self
                    .hits
                    .iter()
                    .find_map(|(a, hit)| (*hit == Hit::Cmd("+")).then_some((a.x + a.w / 2, 3)));
                d.item("Stacked", Cmd::Merge(Merge::Stacked));
                d.item("Side by side", Cmd::Merge(Merge::SideBySide));
                d.pos = usize::from(self.merge == Some(Merge::SideBySide));
            }
            "speed" => {
                d.title = "Update Speed".into();
                for (i, (label, n)) in [
                    ("High   (0.5 s)", 0.5),
                    ("Normal   (1 s)", 1.),
                    ("Low   (4 s)", 4.),
                    ("Paused", 0.),
                ]
                .into_iter()
                .enumerate()
                {
                    if n == self.interval || (self.paused && n == 0.) {
                        d.pos = i
                    }
                    d.item(label, Cmd::Speed(n))
                }
            }
            "cpu" => {
                d.title = "CPU History".into();
                d.choice(
                    "One Graph, All CPUs",
                    !self.opt.logical,
                    Cmd::Logical(false),
                );
                d.choice(
                    "One Graph Per Logical CPU",
                    self.opt.logical,
                    Cmd::Logical(true),
                );
                if self.kernel_times() {
                    d.choice("Show Kernel Times", self.opt.kernel, Cmd::Toggle("kernel"));
                }
                d.pos = usize::from(self.opt.logical);
            }
            "gpu" => {
                d.title = "Select GPU".into();
                for (i, g) in list(&self.s["gpus"]).iter().enumerate() {
                    d.item(format!("GPU {i}   {}", name(g)), Cmd::Device(i))
                }
                if d.items.is_empty() {
                    self.error("No GPU data available.");
                    return;
                }
                d.pos = self.opt.device
            }
            "sort" => {
                d.title = "Sort By".into();
                for col in v.shown() {
                    let mark = if col.key == v.key {
                        d.pos = d.items.len();
                        if v.desc {
                            "  ▼"
                        } else {
                            "  ▲"
                        }
                    } else {
                        ""
                    };
                    d.item(format!("{}{mark}", col.title), Cmd::Sort(col.key))
                }
            }
            "columns" => {
                d.title = "Select Columns".into();
                d.mode = Mode::Check(None);
                for col in v.cols() {
                    d.item(col.title, Cmd::Sort(col.key));
                    d.chosen.push(v.columns.contains(&col.key))
                }
            }
            "actions" if matches!(page, ADAPTERS | NET) => {
                if let Some(r) = self.item() {
                    if page == NET && r["pid"].is_number() && r["start"].is_number() {
                        d.item(
                            "Go To Process                J",
                            Cmd::Target("goto", r.clone()),
                        );
                        d.item(
                            "Properties               Enter",
                            Cmd::Target("properties", r.clone()),
                        )
                    }
                    d.add("i", "Row Details                  I")
                }
                d.add("r", "Connections...               R");
                d.add("f8", "Select Columns...           F8");
                d.add("n", "Applications / Adapters      N");
                if page == NET {
                    d.choice(
                        "Include Local / Loopback Traffic",
                        self.opt.local,
                        Cmd::Toggle("local"),
                    )
                } else {
                    d.choice(
                        "Show Virtual Adapters",
                        self.opt.virtuals,
                        Cmd::Toggle("virtual"),
                    )
                }
            }
            "actions" => {
                let Some(r) = self.item() else {
                    self.message("Select a row with the arrow keys.");
                    return;
                };
                if matches!(page, PROC | GPU) {
                    self.process_menu(r.clone(), place);
                    return;
                }
                let target = |k| Cmd::Target(k, r.clone());
                match page {
                    APPS => {
                        d.item("Switch To", target("switch"));
                        d.add("i", "Application Totals");
                        for (label, k) in [
                            ("Bring To Front", "front"),
                            ("Minimize", "minimize"),
                            ("Maximize", "maximize"),
                            ("Restore", "restore"),
                            ("Go To Process", "goto"),
                            ("Show Process Tree", "tree"),
                            ("End Task", "close"),
                            ("Force End Process...", "kill"),
                            ("End Process Tree...", "kill_tree"),
                        ] {
                            d.item(label, target(k))
                        }
                        if v.marked.len() > 1 {
                            let rows = self.marked();
                            for (label, k) in [
                                ("Cascade", "cascade"),
                                ("Tile Horizontally", "horizontal"),
                                ("Tile Vertically", "vertical"),
                            ] {
                                d.item(
                                    label,
                                    Cmd::Send(json!({"op":"arrange","action":k,"windows":rows})),
                                );
                            }
                        }
                    }
                    SVC => {
                        if r["pid"].is_number() {
                            d.item("Go To Process", target("service_process"))
                        }
                        if r["active"] == "active" {
                            d.item("Stop Service...", target("stop"))
                        } else {
                            d.item("Start Service...", target("start"))
                        }
                        d.item("Restart Service...", target("restart"))
                    }
                    USERS => {
                        for (label, k) in [
                            ("Show Processes", "by_user"),
                            ("Switch To...", "activate"),
                            ("Lock...", "lock-session"),
                            ("Log Off...", "terminate-session"),
                        ] {
                            if k != "by_user"
                                && (self.s["platform"] == "macos"
                                    || (k == "activate" && self.s["platform"] == "windows"))
                            {
                                continue;
                            }
                            d.item(label, target(k))
                        }
                    }
                    _ => {
                        d.add("r", "Resource Monitor");
                        d.add("f8", "Select Columns")
                    }
                }
            }
            _ => return,
        }
        d.place = place.or(d.place);
        if !d.items.is_empty() {
            self.popup = Some(d)
        }
    }
    fn process_menu(&mut self, r: V, place: Option<(i32, i32)>) {
        let Some(p) = find(&self.s, &r) else {
            self.error("The selected process has exited or its PID has been reused.");
            return;
        };
        let mut d = Dialog::new(format!("{}   PID {}", name(p), p["pid"]), Mode::Menu);
        d.place = place;
        let target = |op| Cmd::Target(op, p.clone());
        d.item("End Process                         Del", target("kill"));
        d.item("End Process Tree                    K", target("kill_tree"));
        let win32 = self.s["platform"] == "windows";
        d.item(
            if win32 {
                "Request Close (WM_CLOSE)"
            } else {
                "Request Termination (SIGTERM)"
            },
            target("terminate"),
        );
        if win32 {
            // Windows does not expose an aggregate process suspension flag.
            d.item("Suspend", target("suspend"));
            d.item("Resume", target("resume"))
        } else if matches!(p["state"].as_str(), Some("T" | "t"))
            || matches!(p["status"].as_str(), Some("Stop" | "Stopped"))
        {
            d.item("Resume", target("resume"))
        } else {
            d.item("Suspend", target("suspend"))
        }
        d.item("Set Priority...", target("priority"));
        if self.s["platform"] != "macos" {
            d.item("Set Affinity...", target("choose_affinity"));
        }
        d.item("Show Process Tree                  F4", target("tree"));
        if self.page != PROC {
            d.item("Go To Process", target("goto"))
        }
        if let Some(parent) = list(&self.s["processes"])
            .iter()
            .find(|x| x["pid"] == p["ppid"] && num(&x["start"]) <= num(&p["start"]))
        {
            d.item("Go To Parent", Cmd::Target("goto", parent.clone()))
        }
        if !p["engine"].is_null() && self.page != GPU {
            d.item("Go To GPU", target("go_gpu"))
        }
        if list(&self.s["services"])
            .iter()
            .any(|s| s["pid"] == p["pid"])
        {
            d.item("Go To Service", target("go_service"))
        }
        if p["exe"].is_string() {
            d.item("Open File Location", target("location"))
        }
        d.item(
            "Properties                      Enter",
            target("properties"),
        );
        d.pos = d.items.len() - 1;
        self.popup = Some(d)
    }
    pub fn apply_choices(
        &mut self,
        target: Option<V>,
        items: Vec<(String, Cmd)>,
        chosen: Vec<bool>,
    ) {
        let selected = items
            .into_iter()
            .zip(chosen)
            .filter_map(|((_, item), on)| on.then_some(item));
        if let Some(p) = target {
            let ids: Vec<_> = selected
                .filter_map(|item| match item {
                    Cmd::Device(n) => Some(n),
                    _ => None,
                })
                .collect();
            if ids.is_empty() {
                self.error("Select at least one processor.");
                return;
            }
            self.control("affinity", p, json!(ids))
        } else {
            let v = &mut self.views[self.page];
            let fields: Vec<_> = selected
                .filter_map(|item| match item {
                    Cmd::Sort(k) => Some(k),
                    _ => None,
                })
                .filter(|k| *k != "temp" || v.cols().any(|c| c.key == "temp"))
                .collect();
            if fields.is_empty() {
                self.error("Select at least one column.");
                return;
            }
            v.columns = fields;
            v.left = 0;
            if !v.columns.contains(&v.key) {
                v.sort(v.columns[0]);
                v.update(&self.s, &self.opt, false)
            }
        }
    }
    pub fn dispatch(&mut self, cmd: Cmd) {
        match cmd {
            Cmd::Key(k) => self.key(k),
            Cmd::Toggle(k) => self.toggle(k),
            Cmd::Speed(n) => {
                self.paused = n == 0.;
                if !self.paused {
                    self.interval = n;
                    self.refresh = true
                }
            }
            Cmd::Sort(k) => self.sort(k),
            Cmd::Merge(layout) => {
                self.merge = Some(layout);
                self.tab(self.pair_tab);
            }
            Cmd::Logical(flag) => self.opt.logical = flag,
            Cmd::Device(idx) => self.device(idx),
            Cmd::Process(p) => self.process_menu(p, None),
            Cmd::Target(k, v) => self.target(k, v),
            Cmd::Send(req) => self.submit(Job::Control(req)),
            Cmd::Nice(n, p) => self.control("nice", p, json!(n)),
        }
    }
    fn device(&mut self, idx: usize) {
        if idx >= list(&self.s["gpus"]).len() {
            self.message("This GPU has been removed.");
            return;
        }
        self.opt.device = idx;
        gpu_rows(&mut self.s, idx);
        self.tab(GPU);
        self.views[GPU].update(&self.s, &self.opt, true)
    }
    fn goto(&mut self, page: usize, r: &V) {
        self.tab(page);
        let v = &mut self.views[page];
        v.query.clear();
        if page == PROC {
            self.opt.all = true;
            if r["kernel"] == true {
                self.opt.kernel_threads = true
            }
        }
        v.update(&self.s, &self.opt, false);
        let raw = source(&self.s, page, &self.opt);
        let pos = v.rows.iter().position(|&i| {
            raw[i]["pid"] == r["pid"] && (page == SVC || raw[i]["start"] == r["start"])
        });
        v.choose(raw, pos);
        if pos.is_none() {
            self.message("The selected entry is no longer available.")
        }
    }
    pub fn selected_cmd(&mut self, command: &'static str) {
        if let Some(r) = self.item() {
            self.target(command, r.clone())
        } else {
            self.message("Select a row first.")
        }
    }
    fn target(&mut self, op: &'static str, r: V) {
        match op {
            "close" | "maximize" | "restore" | "minimize" | "switch" | "front" => {
                let rows = if matches!(op, "switch" | "front") {
                    vec![]
                } else {
                    self.marked().into_iter().cloned().collect::<Vec<_>>()
                };
                let mut requests = if rows.len() > 1 { rows } else { vec![r] };
                for row in &mut requests {
                    row["op"] = json!("window");
                    row["action"] = json!(op)
                }
                for request in requests {
                    self.submit(Job::Control(request))
                }
                return;
            }
            "activate" | "lock-session" | "terminate-session" | "start" | "restart" | "stop" => {
                let session = matches!(op, "activate" | "lock-session" | "terminate-session");
                let mut req = r.clone();
                req["op"] = json!(if session { "session" } else { "service" });
                req["action"] = json!(op);
                let label = match op {
                    "activate" => "Switch To",
                    "lock-session" => "Lock",
                    "terminate-session" => "Log Off",
                    "start" => "Start",
                    "restart" => "Restart",
                    _ => "Stop",
                };
                let mut d = Dialog::new(
                    if session { "Users" } else { "Services" },
                    Mode::Confirm(label.into(), req),
                );
                d.lines.push(if session {
                    format!("{label} {} (session {})?", name(&r), text(&r["sid"]))
                } else {
                    format!("{label} {} ({})?", name(&r), text(&r["scope"]))
                });
                if op == "terminate-session" {
                    d.lines.push(
                        "All programs in that session will close. Unsaved work will be lost."
                            .into(),
                    )
                }
                self.popup = Some(d);
                return;
            }
            "by_user" => {
                self.opt.all = true;
                self.tab(PROC);
                let v = &mut self.views[PROC];
                v.query = if r["uid"].is_null() {
                    format!("user:{}", name(&r))
                } else {
                    format!("uid:{}", text(&r["uid"]))
                };
                v.update(&self.s, &self.opt, true);
                return;
            }
            "service_process" => {
                if let Some(p) = list(&self.s["processes"])
                    .iter()
                    .find(|p| p["pid"] == r["pid"])
                {
                    self.goto(PROC, &p.clone())
                } else {
                    self.message("The service process has exited.")
                }
                return;
            }
            _ => (),
        }
        if !r["xid"].is_null() {
            let mut req = r.clone();
            req["op"] = json!("window");
            req["action"] = json!("validate");
            if let Err(e) = ctm_core::action(&req) {
                self.error(e);
                return;
            }
        }
        let Some(p) = find(&self.s, &r).cloned() else {
            self.error(
                "No verified process. The owner may have exited or its PID may have changed.",
            );
            return;
        };
        match op {
            "goto" => self.goto(PROC, &p),
            "go_service" => self.goto(SVC, &p),
            "go_gpu" => {
                let key = p["pid"].to_string();
                if let Some(idx) = list(&self.s["gpus"])
                    .iter()
                    .position(|g| !g["processes"][&key].is_null())
                {
                    self.device(idx);
                    self.goto(GPU, &p)
                } else {
                    self.message("This process is no longer using a GPU.")
                }
            }
            "location" => {
                if let Some(parent) = p["exe"].as_str().and_then(|exe| Path::new(exe).parent()) {
                    self.submit(Job::Location(parent.to_string_lossy().into_owned()))
                }
            }
            "tree" => self.show_tree(p),
            "properties" => self.info(Topic::Properties(p)),
            "priority" => {
                let mut d = Dialog::new("Set Priority", Mode::Menu);
                d.pos = 2;
                for (label, n) in [
                    ("High", -10),
                    ("Above Normal", -5),
                    ("Normal", 0),
                    ("Below Normal", 5),
                    ("Low", 10),
                    ("Idle", 19),
                ] {
                    let win32 = self.s["platform"] == "windows";
                    if win32 && n == 10 {
                        continue;
                    }
                    let mark = if p["nice"] == n {
                        d.pos = d.items.len();
                        '*'
                    } else {
                        ' '
                    };
                    d.item(
                        if win32 {
                            label.to_owned()
                        } else {
                            format!("{mark} {label:<18} {n:>3}")
                        },
                        Cmd::Nice(n, p.clone()),
                    );
                }
                self.popup = Some(d)
            }
            "choose_affinity" => {
                let current = match ctm_core::action(&request("get_affinity", &p)) {
                    Ok(v) => v,
                    Err(e) => {
                        self.error(e);
                        return;
                    }
                };
                let mut d = Dialog::new("Processor Affinity", Mode::Check(Some(p)));
                for id in list(&self.s["cpu_ids"]) {
                    if let Some(n) = id.as_u64() {
                        d.item(format!("CPU {n}"), Cmd::Device(n as usize));
                        d.chosen.push(list(&current).contains(id))
                    }
                }
                if d.items.is_empty() {
                    self.error("No online CPU IDs were reported.");
                    return;
                }
                self.popup = Some(d)
            }
            _ => self.control(op, p, V::Null),
        }
    }
    fn control(&mut self, op: &str, p: V, extra: V) {
        if find(&self.s, &p).is_none() {
            self.error("The original process has exited.");
            return;
        }
        if p["kernel"] == true
            || p["protected"] == true
            || p["pid"] == 1
            || p["pid"] == std::process::id()
        {
            self.error("This process is protected.");
            return;
        }
        let mut req = request(op, &p);
        req["value"] = extra.clone();
        let label = match op {
            "kill" => "End Process",
            "kill_tree" => "End Process Tree",
            "terminate" => "Request Termination",
            "suspend" => "Suspend",
            "resume" => {
                self.submit(Job::Control(req));
                return;
            }
            "nice" => "Change Priority",
            "affinity" => "Set Affinity",
            _ => return,
        };
        let mut d = Dialog::new(label, Mode::Confirm(label.into(), req));
        d.lines.push(format!(
            "{}   PID {}   {}",
            name(&p),
            p["pid"],
            text(&p["user"])
        ));
        if (self.page == GPU || !p["engine"].is_null())
            && matches!(op, "kill" | "kill_tree" | "terminate")
        {
            d.lines
                .push("This affects the entire process, including its GPU work.".into())
        }
        if !p["command"].is_null() {
            d.lines
                .push(safe_command(&p["command"]).chars().take(200).collect())
        }
        if op == "kill_tree" {
            let members = match ctm_core::action(&request("tree", &p)) {
                Ok(v) => v,
                Err(e) => {
                    self.error(e);
                    return;
                }
            };
            d.lines.push(format!(
                "End all {} processes and any new descendants? Unsaved work will be lost.",
                list(&members).len()
            ));
            for row in list(&members) {
                d.lines
                    .push(format!("{:>8}  {}", text(&row["pid"]), name(row)))
            }
        } else {
            d.lines.push(match op {
                "kill" => "Force this process to close? Unsaved work will be lost.".into(),
                "terminate" => {
                    "Request termination? The program may handle or ignore the request.".into()
                }
                "suspend" => "Stop execution until resumed? Allocations stay in memory.".into(),
                "nice" if self.s["platform"] == "windows" => {
                    let class = match extra.as_i64() {
                        Some(-10) => "High",
                        Some(-5) => "Above Normal",
                        Some(0) => "Normal",
                        Some(5) => "Below Normal",
                        _ => "Idle",
                    };
                    format!("Set the process priority class to {class}?")
                }
                "nice" if self.s["platform"] == "macos" => {
                    format!("Set process nice level to {extra}?")
                }
                "nice" => format!("Set nice level to {extra} for all threads?"),
                "affinity" => format!("Apply to all threads on CPUs {extra}?"),
                _ => unreachable!(),
            })
        }
        self.popup = Some(d)
    }
}
