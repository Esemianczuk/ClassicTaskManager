//! Classic command bar, tabs, status strip, and unified mouse/keyboard input.
use crate::{
    dialog::{Dialog, Mode, Topic},
    screen::*,
    spec::*,
    table::*,
    App, Merge, TAB_ORDER,
};
use chrono::Local;
use crossterm::event::{MouseButton, MouseEvent, MouseEventKind};
use serde_json::Value as V;
use std::time::{Duration, Instant};
use unicode_width::UnicodeWidthStr;
impl App {
    pub fn kernel_times(&self) -> bool {
        !portable(&self.s) || self.s["cpu"][0][1].is_number()
    }
    pub fn shared_gpu(&self) -> bool {
        self.s["gpus"][self.opt.device]["shared_memory"] == true && self.views[GPU].rows.is_empty()
    }
    pub fn raw(&self) -> &[V] {
        source(&self.s, self.page, &self.opt)
    }
    pub fn item(&self) -> Option<&V> {
        self.views[self.page].item(self.raw())
    }
    pub fn combined(&self) -> bool {
        self.merge.is_some() && self.page == GPU
    }
    pub fn tab(&mut self, n: usize) {
        // The combined view uses the same live GPU client table and selection
        // as the standalone GPU tab. Keep the requested tab for separation.
        let n = if matches!(n, PERF | GPU) {
            self.pair_tab = n;
            if self.merge.is_some() {
                GPU
            } else {
                n
            }
        } else {
            n
        };
        if n != self.page {
            self.compact = false
        }
        self.page = n;
        self.last_click = None;
    }
    fn speed(&self) -> String {
        if self.paused {
            "Paused".into()
        } else if self.interval == 0.5 {
            "High".into()
        } else if self.interval == 1. {
            "Normal".into()
        } else if self.interval == 4. {
            "Low".into()
        } else {
            format!("{}s", self.interval)
        }
    }
    pub fn sort(&mut self, key: &'static str) {
        let v = &mut self.views[self.page];
        v.sort(key);
        v.update(&self.s, &self.opt, false)
    }
    fn move_by(&mut self, d: i32) {
        let raw = source(&self.s, self.page, &self.opt);
        self.views[self.page].move_by(raw, d);
    }
    pub fn key(&mut self, k: &str) {
        if self.popup.is_some() {
            self.dialog_key(k);
            return;
        }
        let page = self.page;
        let v = &self.views[page];
        if self.compact
            && !matches!(
                k,
                "q" | "f10"
                    | "f5"
                    | "p"
                    | "f7"
                    | " "
                    | "?"
                    | "f1"
                    | "k"
                    | "c"
                    | "g"
                    | "tab"
                    | "backtab"
                    | "1"
                    | "2"
                    | "3"
                    | "4"
                    | "5"
                    | "6"
                    | "7"
                    | "8"
                    | "down"
                    | "up"
                    | "z"
                    | "esc"
                    | "a"
                    | "enter"
                    | "f9"
                    | "h"
                    | "n"
                    | "l"
                    | "j"
                    | "cpu"
                    | "view"
                    | "+"
                    | "-"
            )
        {
            return;
        }
        match k {
            "q" | "f10" => {
                if self.running == 0 {
                    self.quit = true
                } else {
                    self.message("Waiting for an action to finish.")
                }
            }
            "f5" => {
                self.refresh = true;
                self.message("Refreshing...")
            }
            "+" => self.menu("+", None),
            "-" if self.merge.is_some() => {
                self.merge = None;
                if page == GPU {
                    self.tab(self.pair_tab);
                }
            }
            "tab" | "backtab" => {
                let page = if page == ADAPTERS { NET } else { page };
                let pos = TAB_ORDER.iter().position(|&p| p == page).unwrap();
                let step = if k == "tab" { 1 } else { 7 };
                let mut next = TAB_ORDER[(pos + step) % 8];
                if self.merge.is_some() && next == PERF && page == GPU {
                    next = SVC;
                }
                self.tab(next)
            }
            "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" => {
                self.tab(TAB_ORDER[(k.as_bytes()[0] - b'1') as usize])
            }
            "z" | "esc" if self.compact => self.compact = false,
            "z" if matches!(page, NET | ADAPTERS | DISKS | PERF | GPU) => self.compact = true,
            "esc" => {
                let v = &mut self.views[page];
                v.marked.clear();
                if v.query.is_empty() && matches!(page, NET | PROC) {
                    v.choose(&[], None);
                    v.top = 0;
                }
                if !v.query.is_empty() {
                    v.query.clear();
                    v.update(&self.s, &self.opt, false)
                }
            }
            "c" | "k" => {
                if !self.combined() {
                    self.tab(PERF);
                }
                if k == "c" {
                    self.opt.logical ^= true
                } else if self.kernel_times() {
                    self.opt.kernel ^= true
                } else {
                    self.message("Kernel time is unavailable on this platform.")
                }
            }
            "h" => self.info(Topic::Sensors),
            "n" if matches!(page, NET | ADAPTERS) => {
                self.tab(if page == NET { ADAPTERS } else { NET })
            }
            "l" if page == NET => self.toggle("local"),
            "j" if page == NET => self.selected_cmd("goto"),
            " " if page == APPS => {
                if let Some(row) = self.item() {
                    let tag = id(page, row);
                    let marked = &mut self.views[page].marked;
                    if !marked.remove(&tag) {
                        marked.insert(tag);
                    }
                }
            }
            " " | "p" | "f7" => {
                self.paused ^= true;
                self.refresh = !self.paused;
            }
            "up" | "down" | "pgup" | "pgdn" | "home" | "end" if page != PERF => {
                if !self.compact || matches!(page, NET | DISKS | ADAPTERS) {
                    self.move_by(movement(k, v.height, 1));
                }
            }
            "left" | "right" if page != PERF => {
                self.views[page].left =
                    v.left
                        .saturating_add_signed(if k == "left" { -1 } else { 1 })
            }
            "f1" | "?" => self.info(Topic::Help),
            "f2" | "ctrl-n" => {
                self.popup = Some(Dialog::edit(
                    "Create New Task",
                    "Open a program, folder, file or URL. Quote arguments with spaces.",
                    "",
                    true,
                ))
            }
            "f3" | "/" | "ctrl-f" if page != PERF => {
                self.popup = Some(Dialog::edit(
                    "Find",
                    "Search text, pid:123, ppid:123 or uid:1000. Leave empty to clear.",
                    &v.query,
                    false,
                ))
            }
            "f4" | "t" if matches!(page, PROC | APPS | GPU) => self.selected_cmd("tree"),
            "f6" | "s" => self.menu("sort", None),
            "f8" if page != PERF => self.menu("columns", None),
            "a" | "f9" | "enter" if self.compact => self.menu(
                match page {
                    PERF => "cpu",
                    GPU => "gpu",
                    _ => "view",
                },
                None,
            ),
            "f9" | "a" => self.menu("actions", None),
            "enter" => match page {
                APPS => self.selected_cmd("switch"),
                GPU if self.shared_gpu() => self.menu("gpu", None),
                PROC | GPU | NET => self.selected_cmd("properties"),
                DISKS | ADAPTERS => self.key("r"),
                _ => self.menu("actions", None),
            },
            "delete" | "K" if matches!(page, PROC | GPU | APPS) => self.selected_cmd(if k == "K" {
                "kill_tree"
            } else if page == APPS {
                "close"
            } else {
                "kill"
            }),
            "f" | "o" | "v" | "g" | "cpu" | "speed" | "view" => self.menu(k, None),
            "y" => self.copy_row(),
            "r" => self.info(Topic::Resource(matches!(page, NET | ADAPTERS))),
            "i" => {
                if let Some(r) = self.item() {
                    self.info(Topic::Row(page, id(page, r)))
                } else {
                    self.message("Select a row first.")
                }
            }
            "virtual" => self.toggle("virtual"),
            _ => (),
        }
    }
    pub fn mouse(&mut self, event: MouseEvent) -> bool {
        use MouseEventKind::*;
        if matches!(event.kind, ScrollDown | ScrollUp) {
            for _ in 0..3 {
                self.key(if event.kind == ScrollDown {
                    "down"
                } else {
                    "up"
                })
            }
            return true;
        }
        if !matches!(event.kind, Down(MouseButton::Left | MouseButton::Right)) {
            return false;
        }
        let right = event.kind == Down(MouseButton::Right);
        let (x, y) = (event.column as i32, event.row as i32);
        let h = self
            .hits
            .iter()
            .rev()
            .find(|(a, _)| a.contains(x, y))
            .map(|(_, h)| *h);
        if let Some(d) = self.popup.as_mut() {
            match h {
                None if matches!(d.mode, Mode::Menu | Mode::Merge) => self.popup = None,
                _ if right => (),
                Some(Hit::Item(i)) => {
                    d.pos = i;
                    let k = if matches!(d.mode, Mode::Check(_)) {
                        " "
                    } else {
                        "enter"
                    };
                    self.key(k)
                }
                Some(Hit::Section(i)) => {
                    d.section = i;
                    d.top = 0;
                    self.live_dialog()
                }
                Some(Hit::Confirm(yes)) => self.key(if yes { "y" } else { "n" }),
                Some(Hit::Cmd(k)) => self.key(k),
                _ => (),
            }
            return true;
        }
        match h {
            Some(Hit::Cmd("+" | "-")) if right => self.key("+"),
            Some(Hit::Cmd(k)) if !right => self.key(k),
            Some(Hit::Tab(page)) if !right => self.tab(page),
            Some(Hit::Sort(k)) => {
                if right {
                    self.menu("columns", None)
                } else {
                    self.sort(k)
                }
            }
            Some(hit @ (Hit::Row(_) | Hit::Plot(_))) => {
                let tag = if let Hit::Row(i) = hit {
                    let raw = source(&self.s, self.page, &self.opt);
                    self.views[self.page].choose(raw, Some(i));
                    let Some(r) = self.item() else { return true };
                    format!("{}{}", self.page, id(self.page, r))
                } else {
                    format!("{hit:?}")
                };
                if right {
                    let menu = match hit {
                        Hit::Plot(PERF) => "cpu",
                        Hit::Plot(GPU) => "gpu",
                        Hit::Plot(_) => "view",
                        _ => "actions",
                    };
                    self.menu(menu, Some((x, y)));
                    self.last_click = None;
                } else if self.last_click.as_ref().is_some_and(|(t, when)| {
                    t == &tag && when.elapsed() < Duration::from_millis(400)
                }) {
                    self.key(if matches!(hit, Hit::Plot(_)) {
                        "z"
                    } else {
                        "enter"
                    });
                    self.last_click = None
                } else {
                    self.last_click = Some((tag, Instant::now()))
                }
            }
            _ => return false,
        }
        true
    }
    fn header(&self, c: &mut Canvas) {
        let w = c.width();
        c.fill(Area::new(0, 0, w, 1), ' ', Title);
        c.put(1, 0, if c.ascii { "|^|" } else { "▂▆▃" }, TitleIcon);
        c.put(5, 0, "wintop", Title);
        c.put(13, 0, "Task Manager", TitleDim);
        c.put(
            w - 15,
            0,
            Local::now().format("%H:%M:%S").to_string(),
            TitleDim,
        );
        c.button(w - 4, 0, "[x]", Button, Hit::Cmd("q"));
        let mut x = 1;
        for (label, k) in [
            ("File", "f"),
            ("Options", "o"),
            ("View", "v"),
            (
                if self.page == APPS {
                    "Windows"
                } else {
                    "Actions"
                },
                "a",
            ),
            ("Help", "?"),
        ] {
            c.button(x, 1, &format!(" {label} "), Face, Hit::Cmd(k));
            x += label.len() as i32 + 3;
        }
        let speed = format!(
            "{}{} ▼",
            if w >= 72 { "Update Speed  " } else { "" },
            self.speed()
        );
        c.button(
            w - speed.width() as i32 - 2,
            1,
            &speed,
            if self.paused { Warning } else { Blue },
            Hit::Cmd("speed"),
        );
        let labels: &[&str] = if w >= 97 {
            &TABS[..8]
        } else if w >= 77 {
            &SHORT
        } else {
            &["Apps", "Proc", "Svc", "CPU", "Net", "User", "GPU", "Disk"]
        };
        let extra = w
            - 4
            - i32::from(self.merge.is_some())
            - labels.iter().map(|s| s.len() as i32 + 3).sum::<i32>();
        x = 1;
        for (i, page) in TAB_ORDER.into_iter().enumerate() {
            let label = labels[page];
            let title = format!("{} {label}", i + 1);
            let n = title.len()
                + (extra.div_euclid(8) + i32::from((i as i32) < extra.rem_euclid(8))).clamp(0, 4)
                    as usize;
            let active = self.page == page
                || (self.page == ADAPTERS && page == NET)
                || (self.combined() && page == PERF);
            let margin = n - title.len();
            let left = margin / 2 + (margin & n & 1);
            c.button(
                x,
                2,
                &format!("{}{title}{}", " ".repeat(left), " ".repeat(margin - left)),
                if active { Tab } else { Face },
                Hit::Tab(page),
            );
            x += n as i32;
            if page == PERF {
                if self.merge.is_some() {
                    c.button(x, 2, "[-]", Active, Hit::Cmd("-"));
                    c.button(x + 3, 2, "▼", Active, Hit::Cmd("+"));
                    x += 4;
                } else {
                    c.button(x, 2, "[+]", Blue, Hit::Cmd("+"));
                    x += 3;
                }
            } else {
                c.put(x, 2, "│", Shade);
                x += 1;
            }
        }
    }
    fn network_tabs(&self, c: &mut Canvas, a: Area) -> Area {
        let mut x = a.x;
        for page in [NET, ADAPTERS] {
            let name = if page == NET {
                "Applications"
            } else {
                "Adapters"
            };
            let on = self.page == page;
            let label = if on {
                format!("[ {name} ]")
            } else {
                format!("  {name}  ")
            };
            c.button(x, a.y, &label, if on { Tab } else { Face }, Hit::Tab(page));
            x += label.len() as i32 + 1;
        }
        let (set, label, key) = if self.page == NET {
            (
                self.opt.local,
                if a.w < 70 {
                    "Local (L)"
                } else {
                    "Include local / loopback (L)"
                },
                "l",
            )
        } else {
            (
                self.opt.virtuals,
                if a.w < 70 {
                    "Virtual adapters"
                } else {
                    "Show virtual adapters"
                },
                "virtual",
            )
        };
        let text = format!("[{}] {label}", if set { "x" } else { " " });
        let right = a.x + a.w - text.len() as i32 - 1;
        if x + 9 <= right {
            c.put(x, a.y, "N Switch", Blue)
        }
        c.button(right, a.y, &text, Button, Hit::Cmd(key));
        let warning = self.s["net_warning"].as_str().unwrap_or("");
        let n = if self.page == NET && !warning.is_empty() {
            c.put(
                a.x + 1,
                a.y + 1,
                fit(warning, a.w - 2, c.ascii, false),
                Warning,
            );
            2
        } else {
            1
        };
        a.at(0, n, a.w, a.h - n)
    }
    fn combined_plots(&self, c: &mut Canvas, a: Area, layout: Merge) -> Area {
        // Share a full-width client table so both orientations keep room for
        // the process name, GPU counters, and sortable columns.
        let clients = if self.compact || self.shared_gpu() || list(&self.s["gpus"]).is_empty() {
            0
        } else {
            (a.h / 4).clamp(2, 12)
        };
        let h = a.h - clients;
        let (cpu, gpu) = match layout {
            Merge::Stacked => {
                let top = (h * 6 / 11).min(h - 4);
                (a.at(0, 0, a.w, top), a.at(0, top, a.w, h - top))
            }
            Merge::SideBySide => {
                let left = a.w / 2;
                (a.at(0, 0, left, h), a.at(left, 0, a.w - left, h))
            }
        };
        self.plots.performance(c, cpu, &self.s, &self.opt, true);
        self.plots.graphics(c, gpu, &self.s, self.opt.device, true);
        c.hit(cpu, Hit::Plot(PERF));
        c.hit(gpu, Hit::Plot(GPU));
        a.at(0, h, a.w, clients)
    }
    fn content(&mut self, c: &mut Canvas, mut a: Area) {
        let page = self.page;
        if self.s.is_null() {
            c.frame(a, "Task Manager");
            c.put(a.x + 3, a.y + 2, "Collecting system data...", Blue);
            return;
        }
        if page == PERF {
            self.plots.performance(c, a, &self.s, &self.opt, false);
            c.hit(a, Hit::Plot(PERF));
            return;
        }
        if matches!(page, NET | ADAPTERS) {
            a = self.network_tabs(c, a)
        }
        if let (GPU, Some(layout)) = (page, self.merge) {
            a = self.combined_plots(c, a, layout);
            if a.h == 0 {
                return;
            }
        } else if matches!(page, NET | ADAPTERS | GPU | DISKS) {
            let h = if self.compact || (page == GPU && self.shared_gpu()) {
                a.h
            } else {
                ((a.h as f64 * 0.56).round() as i32).min(a.h - 4).max(5)
            };
            let plot = a.at(0, 0, a.w, h);
            match page {
                GPU => self
                    .plots
                    .graphics(c, plot, &self.s, self.opt.device, false),
                NET => self.plots.network(
                    c,
                    plot,
                    self.item(),
                    self.opt.local,
                    self.views[page].query.is_empty(),
                ),
                _ => self
                    .plots
                    .transfers(c, plot, &self.s, self.item(), page == DISKS),
            }
            c.hit(plot, Hit::Plot(page));
            if h == a.h {
                return;
            }
            a = a.at(0, h, a.w, a.h - h)
        }
        let warnings = list(&self.s["warnings"])
            .iter()
            .map(text)
            .collect::<Vec<_>>()
            .join("  ");
        let msg = if !self.views[page].query.is_empty() {
            "No matches. Press Esc to clear the filter."
        } else {
            match page {
                APPS => self.s["window_error"]
                    .as_str()
                    .filter(|t| !t.is_empty())
                    .unwrap_or("No visible windows"),
                GPU => "No GPU clients reported",
                DISKS => "No physical drives reported",
                NET => "No application socket data available.",
                ADAPTERS => "No network adapters",
                SVC | USERS if !warnings.is_empty() => &warnings,
                SVC => "No services reported",
                USERS => "No sessions reported",
                _ => "No entries",
            }
        };
        let raw = source(&self.s, page, &self.opt);
        self.views[page].draw(c, a, raw, msg);
    }
    fn footer(&self, c: &mut Canvas) {
        let w = c.width();
        let y = c.height() - 3;
        let v = &self.views[self.page];
        let entries = match self.page {
            APPS => vec![
                ("End Task", "delete"),
                ("Switch To", "enter"),
                ("New Task...", "f2"),
            ],
            PROC => vec![
                ("Properties", "enter"),
                ("Tree", "t"),
                ("End Process", "delete"),
            ],
            SVC => vec![("Actions", "a"), ("Refresh", "f5")],
            PERF => {
                let sensors = !list(&self.s["temperatures"]).is_empty();
                if sensors && w < 76 {
                    vec![
                        ("CPU", "c"),
                        ("Kernel", "k"),
                        ("Temps", "h"),
                        ("Resources", "r"),
                    ]
                } else {
                    let mut e = vec![
                        (
                            if self.opt.logical {
                                "All CPUs"
                            } else {
                                "Logical CPUs"
                            },
                            "c",
                        ),
                        ("Kernel Times", "k"),
                    ];
                    if sensors {
                        e.push(("Temperatures", "h"))
                    }
                    e.push(("Resource Monitor...", "r"));
                    e
                }
            }
            NET if w < 72 => vec![
                ("Process", "j"),
                ("Properties", "enter"),
                ("Resources", "r"),
            ],
            NET => vec![
                ("Go To Process", "j"),
                ("Properties", "enter"),
                ("Resource Monitor...", "r"),
            ],
            ADAPTERS => vec![("Options", "o"), ("Resource Monitor...", "r")],
            USERS => vec![("Actions", "a")],
            GPU if self.combined() => {
                let mut entries = vec![
                    (
                        if w < 86 {
                            "CPU"
                        } else if self.opt.logical {
                            "All CPUs"
                        } else {
                            "Logical CPUs"
                        },
                        "c",
                    ),
                    ("Kernel", "k"),
                ];
                if !list(&self.s["temperatures"]).is_empty() {
                    entries.push(("Temps", "h"));
                }
                if !list(&self.s["gpus"]).is_empty() {
                    entries.push(("GPU", "g"));
                }
                if !self.shared_gpu() && w >= 86 {
                    entries.push(("Properties", "enter"));
                    entries.push(("End Process", "delete"));
                }
                entries
            }
            GPU if self.shared_gpu() => vec![("GPU", "g"), ("Expand", "z")],
            GPU => vec![
                ("GPU", "g"),
                ("Properties", "enter"),
                ("End Process", "delete"),
            ],
            _ => vec![("Columns", "f8"), ("Resource Monitor...", "r")],
        };
        let mut x = w - 1;
        for (label, k) in entries.into_iter().rev() {
            if k == "k" && !self.kernel_times() {
                continue;
            }
            x -= label.len() as i32 + 4;
            c.button(x, y, &format!("[ {label} ]"), Button, Hit::Cmd(k));
            x -= 1
        }
        if let Some((s, _)) = &self.notice {
            c.put(1, y, fit(s, w - 2, c.ascii, false), Blue);
            c.hit(Area::new(0, y, w, 1), Hit::Cmd(""));
        } else {
            let label = if self.page == GPU && self.shared_gpu() {
                if x >= 51 {
                    "Per-process GPU counters unavailable on this device."
                } else {
                    "Device totals"
                }
                .to_owned()
            } else if self.combined() && list(&self.s["gpus"]).is_empty() {
                "Performance + GPU".to_string()
            } else if self.page == PERF {
                if x >= 23 {
                    "Right-click CPU graph"
                } else if x >= 12 {
                    "CPU History"
                } else {
                    ""
                }
                .to_string()
            } else {
                let at = v.pos.map_or("–".into(), |i| (i + 1).to_string());
                let mut t = format!("{at}/{}", v.rows.len());
                if self.combined() && x >= 19 {
                    t = format!("GPU clients  {t}");
                }
                if !v.query.is_empty() {
                    t += &format!("  Filter  {}", v.query)
                } else if !v.marked.is_empty() {
                    t += &format!("  {} marked", v.marked.len())
                } else if self.page == PROC && x >= 29 {
                    t += if self.opt.all {
                        "  All users"
                    } else {
                        "  Current user"
                    }
                } else if self.page == APPS {
                    t += "  Space marks tasks"
                }
                t
            };
            c.put(1, y, fit(&label, x - 1, c.ascii, false), Blue)
        }
        if !self.s.is_null() {
            let p = list(&self.s["processes"]);
            let mem = &self.s["mem"];
            let mut stats = vec![
                format!("Processes  {}", p.len()),
                format!("CPU  {}", pct(num(&self.s["cpu"][0][0]))),
            ];
            if w >= 97 {
                stats.push(format!("Threads  {}", number(sum(p, "threads"))))
            }
            stats.push(format!(
                "GPU  {}",
                pct(num(&self.s["gpus"][self.opt.device]["gpu"]))
            ));
            let (used, total) = (num(&mem["InUse"]), num(&mem["MemTotal"]));
            stats.push(if w < 74 {
                format!("RAM  {}", pct(100. * used / total))
            } else {
                format!("RAM  {} / {}", size(used), size(total))
            });
            c.put(
                1,
                y + 1,
                fit(&stats.join("  │  "), w - 2, c.ascii, false),
                Bold,
            )
        }
        let mut keys = [
            "Help",
            "New",
            "Find",
            "Tree",
            "Refresh",
            "Sort",
            if self.paused { "Resume" } else { "Pause" },
            "Columns",
            "Actions",
            "Quit",
        ];
        if w < 92 {
            keys[4] = "Ref";
            keys[7] = "Cols";
            keys[8] = "Menu"
        }
        if w < 78 {
            keys[0] = "?";
            keys[2] = "/";
            keys[6] = if self.paused { "Run" } else { "Hold" };
            keys[7] = "Col";
            keys[8] = "Act"
        }
        let extra = w - 1 - keys.iter().map(|k| k.len() as i32 + 3).sum::<i32>();
        let mut x = 0;
        for (i, label) in keys.iter().enumerate() {
            let action = ["f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10"][i];
            let n = (label.len() as i32
                + 1
                + extra.div_euclid(10)
                + i32::from((i as i32) < extra.rem_euclid(10)))
            .max(0);
            c.put(x, y + 2, action.to_uppercase(), Key);
            let k = action.len() as i32;
            c.put(x + k, y + 2, fit(label, n, c.ascii, false), Button);
            c.hit(Area::new(x, y + 2, n + k, 1), Hit::Cmd(action));
            x += n + k;
        }
    }
    pub fn draw(&mut self, c: &mut Canvas) {
        let (w, h) = (c.width(), c.height());
        let a = Area::new(0, 0, w, h);
        c.fill(a, ' ', Face);
        if w < 58 || h < 16 {
            c.put(0, 0, "wintop   Resize to 58 x 16 or larger   q Quit", Title);
            return;
        }
        if self.compact {
            self.content(c, a.at(0, 0, w, h - 1));
            c.put(
                0,
                h - 1,
                fit(
                    &format!(
                        " wintop   {}   {}     Esc Restore   F5 Refresh   q Quit",
                        if self.combined() {
                            "Performance + GPU"
                        } else {
                            TABS[self.page]
                        },
                        self.speed()
                    ),
                    w,
                    c.ascii,
                    false,
                ),
                Title,
            );
        } else {
            self.header(c);
            self.content(c, a.at(1, 3, w - 2, h - 6));
            self.footer(c)
        }
        if let Some(d) = self.popup.as_mut() {
            d.draw(c)
        }
    }
}
pub fn movement(key: &str, h: usize, cols: usize) -> i32 {
    let step = cols as i32;
    match key {
        "up" => -step,
        "down" => step,
        "pgup" => -(h as i32) * step,
        "pgdn" => h as i32 * step,
        "home" => i32::MIN,
        "end" => i32::MAX,
        _ => 0,
    }
}
