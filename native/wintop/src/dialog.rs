//! Dialogs hold the original target at opening, even while live rows reorder.
use crate::{screen::*, ui::movement, App};
use serde_json::Value as V;
use std::sync::atomic::{AtomicU64, Ordering};
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};
static NEXT: AtomicU64 = AtomicU64::new(1);

pub enum Cmd {
    Key(&'static str),
    Toggle(&'static str),
    Speed(f64),
    Sort(&'static str),
    Device(usize),
    Target(&'static str, V),
    Nice(i32, V),
    Process(V),
    Send(V),
    Logical(bool),
    Merge(crate::Merge),
}
pub enum Topic {
    Help,
    Sensors,
    Resource(bool),
    Row(usize, String),
    Properties(V),
}
impl Topic {
    pub fn pages(&self) -> &'static [&'static str] {
        match self {
            Self::Help => &["Keyboard", "Counters", "About"],
            Self::Sensors => &["All Sensors"],
            Self::Resource(true) => &["Connections", "Disk I/O", "Volumes"],
            Self::Resource(false) => &["Disk I/O", "Volumes", "Connections"],
            Self::Row(..) => &["Details"],
            Self::Properties(_) => &["General", "Memory", "Threads", "Open Files"],
        }
    }
}
pub enum Mode {
    Menu,
    Merge,
    Edit(bool),
    Check(Option<V>),
    Tree(V),
    Info(Topic),
    Confirm(String, V),
    Notice,
}
pub struct Dialog {
    pub id: u64,
    pub title: String,
    pub mode: Mode,
    pub pos: usize,
    pub place: Option<(i32, i32)>,
    pub items: Vec<(String, Cmd)>,
    pub chosen: Vec<bool>,
    pub lines: Vec<String>,
    pub temps: Vec<f64>,
    pub section: usize,
    pub top: usize,
    pub pending: Option<usize>,
    left: usize,
    rows: usize,
    cols: usize,
    count: usize,
    edit: Vec<char>,
}
impl Dialog {
    pub fn new(title: impl Into<String>, mode: Mode) -> Self {
        Self {
            id: NEXT.fetch_add(1, Ordering::Relaxed),
            title: title.into(),
            mode,
            pos: 0,
            place: None,
            items: vec![],
            chosen: vec![],
            lines: vec![],
            temps: vec![],
            section: 0,
            top: 0,
            pending: None,
            left: 0,
            rows: 1,
            cols: 1,
            count: 0,
            edit: vec![],
        }
    }
    pub fn edit(title: &str, hint: &str, initial: &str, run: bool) -> Self {
        let mut d = Self::new(title, Mode::Edit(run));
        d.lines.push(hint.into());
        d.edit = initial.chars().collect();
        d.pos = d.edit.len();
        d
    }
    pub fn item(&mut self, label: impl Into<String>, cmd: Cmd) {
        self.items.push((label.into(), cmd))
    }
    pub fn add(&mut self, key: &'static str, label: &str) {
        self.item(label, Cmd::Key(key))
    }
    pub fn choice(&mut self, label: &str, checked: bool, cmd: Cmd) {
        self.item(
            format!("[{}] {label}", if checked { "x" } else { " " }),
            cmd,
        )
    }
    fn draw_layouts(&self, c: &mut Canvas) {
        let (anchor, y) = self.place.unwrap_or((c.width() / 2, 3));
        let x = (anchor - 20).clamp(0, c.width() - 42);
        let menu = Area::new(x, y, 41, 10);
        c.fill(Area::new(x + 1, y + 1, 41, 10), ' ', Shadow);
        c.fill(menu, ' ', Face);
        c.frame(menu, "");
        c.put(x + 1, y, format!(" {:35}[x]", self.title), Title);
        c.hit(menu.at(37, 0, 3, 1), Hit::Cmd("esc"));
        for (i, (label, _)) in self.items.iter().enumerate() {
            let tile = menu.at(2 + 19 * i as i32, 1, 18, 6);
            let role = if self.pos == i { Active } else { Bold };
            c.fill(tile, ' ', role);
            let panels = if i == 0 {
                [tile.at(2, 0, 14, 2), tile.at(2, 3, 14, 2)]
            } else {
                [tile.at(2, 0, 6, 5), tile.at(9, 0, 7, 5)]
            };
            for (rect, title) in panels.into_iter().zip(["CPU", "GPU"]) {
                c.fill(rect, ' ', Graph);
                c.put(rect.x + (rect.w - 3) / 2, rect.y + rect.h / 2, title, Graph);
            }
            c.put(tile.x, tile.y + 5, format!("{label:^18}"), role);
            c.hit(tile, Hit::Item(i));
        }
        c.put(x + 3, y + 8, "←→ Layout   Enter Apply   Esc Back", Blue);
    }
    pub fn draw(&mut self, c: &mut Canvas) {
        c.hits.clear();
        if matches!(self.mode, Mode::Merge) {
            self.draw_layouts(c);
            return;
        }
        let mut w = (c.width() - 4).min(104);
        let mut h = c.height() - 4;
        let mut cols = 1;
        let mut wrapped = vec![];
        if matches!(self.mode, Mode::Menu | Mode::Check(_)) {
            w = w.min(
                self.items
                    .iter()
                    .map(|v| v.0.width() as i32 + 9)
                    .max()
                    .unwrap_or(32)
                    .max(32)
                    .max(self.title.width() as i32 + 8),
            );
            if let Mode::Check(ref target) = self.mode {
                w = (c.width() - 4).min(w.max(if target.is_some() { 68 } else { 46 }));
                if target.is_some() {
                    cols = ((w - 4) / 12).max(1)
                }
            }
            h = h
                .min((self.items.len() as i32 + cols - 1) / cols + 4)
                .max(5);
        } else if !matches!(self.mode, Mode::Tree(_)) {
            let info = matches!(self.mode, Mode::Info(_));
            if !info {
                w = w.min(if matches!(self.mode, Mode::Edit(_)) {
                    76
                } else {
                    74
                })
            }
            for (i, line) in self.lines.iter().enumerate() {
                let mut temp = self.temps.get(i).copied();
                let text = clean(line, c.ascii);
                let mut part = String::new();
                let mut n = 0;
                for ch in text.chars() {
                    let count = ch.width().unwrap_or(1) as i32;
                    if n + count > w - 6 {
                        wrapped.push((std::mem::take(&mut part), temp.take()));
                        n = 0
                    }
                    part.push(ch);
                    n += count;
                }
                wrapped.push((part, temp));
            }
            if !info {
                let extra = if matches!(self.mode, Mode::Edit(_)) {
                    6
                } else {
                    4
                };
                h = h.min((wrapped.len() as i32 + extra).max(6));
            }
        }
        let (x, y) = self
            .place
            .unwrap_or(((c.width() - w) / 2, (c.height() - h) / 2));
        let x = x.clamp(0, c.width() - w - 1);
        let mut y = y.clamp(0, c.height() - h - 1);
        c.fill(Area::new(x + 1, y + 1, w, h), ' ', Shadow);
        let area = Area::new(x, y, w, h);
        c.fill(area, ' ', Face);
        c.frame(area, "");
        c.put(
            x + 1,
            y,
            format!(" {}[x]", fit(&self.title, w - 6, c.ascii, false)),
            Title,
        );
        c.hit(Area::new(x + w - 4, y, 3, 1), Hit::Cmd("esc"));
        let x = x + 2;
        let mut w = w - 4;
        let footer = y + h - 2;
        y += 1;
        if let Mode::Info(ref topic) = self.mode {
            let mut left = x;
            for (i, title) in topic.pages().iter().enumerate() {
                let n = (w / topic.pages().len() as i32).min(title.len() as i32 + 3);
                c.button(
                    left,
                    y,
                    &format!(" {}", fit(title, n - 1, c.ascii, false)),
                    if self.section == i { Selected } else { Bold },
                    Hit::Section(i),
                );
                left += n;
            }
            y += 1;
        }
        if matches!(self.mode, Mode::Tree(_)) {
            c.put(
                x,
                y,
                fit(
                    "      PID     CPU     Memory    GPU Mem  Image Name",
                    w,
                    c.ascii,
                    false,
                ),
                Bold,
            );
            y += 1;
        }
        self.rows = (footer - y - i32::from(!matches!(self.mode, Mode::Tree(_) | Mode::Info(_))))
            .max(1) as usize;
        self.cols = cols as usize;
        self.count = wrapped.len();
        match self.mode {
            Mode::Edit(_) => {
                for (j, (line, _)) in wrapped.iter().take(self.rows - 1).enumerate() {
                    c.put(x, y + j as i32, line, Face)
                }
                let mut start = self.pos;
                let mut offset = 0;
                while start > 0 {
                    let inc = self.edit[start - 1].width().unwrap_or(1) as i32;
                    if offset + inc > w - 2 {
                        break;
                    }
                    start -= 1;
                    offset += inc;
                }
                let prefix = self.edit[start..self.pos].iter().collect::<String>();
                let line = self.edit[start..].iter().collect::<String>();
                c.put(x, footer - 2, fit(&line, w, c.ascii, false), Paper);
                c.put(
                    x + clean(&prefix, c.ascii).width() as i32,
                    footer - 2,
                    self.edit.get(self.pos).copied().unwrap_or(' ').to_string(),
                    Selected,
                );
            }
            Mode::Check(_) | Mode::Menu | Mode::Tree(_) => {
                let menu = matches!(self.mode, Mode::Menu);
                self.count = self.items.len().div_ceil(self.cols);
                let pos = self.pos / self.cols;
                self.top = self
                    .top
                    .clamp((pos + 1).saturating_sub(self.rows), pos)
                    .min(self.count.saturating_sub(self.rows));
                c.fill(
                    Area::new(x, y, w, self.rows as i32),
                    ' ',
                    if menu { Face } else { Paper },
                );
                if self.count == 0 {
                    c.put(x + 1, y, "This process has exited.", Dim)
                }
                let n = w / cols;
                for (i, (label, _)) in self
                    .items
                    .iter()
                    .enumerate()
                    .skip(self.top * self.cols)
                    .take(self.rows * self.cols)
                {
                    let col = x + (i % self.cols) as i32 * n;
                    let row = y + (i / self.cols - self.top) as i32;
                    let label = if matches!(self.mode, Mode::Check(_)) {
                        format!("[{}] {label}", if self.chosen[i] { "x" } else { " " })
                    } else {
                        label.chars().skip(self.left).collect()
                    };
                    let role = if i == self.pos {
                        Selected
                    } else if menu {
                        Face
                    } else {
                        Paper
                    };
                    c.button(
                        col,
                        row,
                        &format!(" {}", fit(&label, n - 1, c.ascii, false)),
                        role,
                        Hit::Item(i),
                    );
                }
            }
            _ => {
                self.top = self.top.min(self.count.saturating_sub(self.rows));
                c.fill(Area::new(x, y, w, self.rows as i32), ' ', Paper);
                for (j, (line, temp)) in wrapped.iter().skip(self.top).take(self.rows).enumerate() {
                    c.put(x + 1, y + j as i32, fit(line, w - 1, c.ascii, false), Paper);
                    if let Some(t) = temp {
                        c.put(x + 1, y + j as i32, format!("{t:.1}"), color(*t, Paper))
                    }
                }
            }
        }
        if self.count > self.rows {
            if self.top > 0 {
                c.put(x + w, y, "▲", Blue)
            }
            if self.top + self.rows < self.count {
                c.put(x + w, y + self.rows as i32 - 1, "▼", Blue)
            }
        }
        if let Mode::Confirm(ref label, _) = self.mode {
            let mut col = x + w;
            for (i, text) in ["Cancel", label].iter().enumerate() {
                let label = format!("[ {text} ]");
                col -= label.width() as i32;
                c.button(
                    col,
                    footer,
                    &label,
                    if self.pos == i { Active } else { Button },
                    Hit::Confirm(i == 1),
                );
                col -= 2
            }
            c.put(x, footer, "Y / N", Warning);
        } else {
            let hint = match self.mode {
                Mode::Tree(_) => "Enter Actions   ↑↓ Select   ←→ Pan",
                Mode::Info(_) => "←→ Pages   ↑↓ Scroll   F5 Refresh",
                Mode::Menu => "Enter Select",
                Mode::Check(_) => {
                    c.button(x + w - 9, footer, "[ Apply ]", Button, Hit::Cmd("enter"));
                    w -= 10;
                    "Space Toggle   A All"
                }
                Mode::Edit(_) => "Enter OK   Ctrl+U Clear",
                _ => "Enter OK",
            };
            c.put(
                x,
                footer,
                fit(&format!("{hint}   Esc Back"), w, c.ascii, false),
                Blue,
            );
        }
    }
    fn edit_key(&mut self, k: &str) {
        match k {
            "left" => self.pos = self.pos.saturating_sub(1),
            "right" => self.pos = (self.pos + 1).min(self.edit.len()),
            "home" | "ctrl-a" => self.pos = 0,
            "end" | "ctrl-e" => self.pos = self.edit.len(),
            "backspace" if self.pos > 0 => {
                self.pos -= 1;
                self.edit.remove(self.pos);
            }
            "delete" if self.pos < self.edit.len() => {
                self.edit.remove(self.pos);
            }
            "ctrl-u" => {
                self.edit.drain(..self.pos);
                self.pos = 0
            }
            _ if self.edit.len() < 4096 && k.chars().count() == 1 => {
                self.edit.insert(self.pos, k.chars().next().unwrap());
                self.pos += 1
            }
            _ => (),
        }
    }
}
impl App {
    pub fn dialog_key(&mut self, k: &str) {
        let d = self.popup.as_mut().unwrap();
        let is_edit = matches!(d.mode, Mode::Edit(_));
        if k == "esc" || (!is_edit && k == "q") {
            self.popup = None;
            return;
        }
        if k == "enter" || matches!(d.mode, Mode::Tree(_)) && matches!(k, "a" | "f9") {
            self.accept();
            return;
        }
        if is_edit {
            d.edit_key(k);
            return;
        }
        match (&d.mode, k) {
            (Mode::Merge, "left" | "right" | "up" | "down" | "tab" | "backtab") => d.pos ^= 1,
            (Mode::Confirm(..), "y" | "n") => {
                d.pos = usize::from(k == "y");
                self.accept()
            }
            (Mode::Confirm(..), "left" | "right" | "tab" | "backtab") => d.pos ^= 1,
            (Mode::Info(t), "left" | "right" | "tab" | "backtab") => {
                let n = t.pages().len();
                d.section = (d.section
                    + if matches!(k, "right" | "tab") {
                        1
                    } else {
                        n - 1
                    })
                    % n;
                d.top = 0;
                d.lines.clear();
                self.live_dialog()
            }
            (Mode::Tree(_) | Mode::Info(_), "f5") => self.refresh = true,
            (Mode::Tree(_), "right") => d.left += 10,
            (Mode::Tree(_), "left") => d.left = d.left.saturating_sub(10),
            (Mode::Check(_), " ") => {
                if let Some(check) = d.chosen.get_mut(d.pos) {
                    *check ^= true
                }
            }
            (Mode::Check(_), "a") => {
                let all = d.chosen.iter().all(|v| *v);
                d.chosen.fill(!all)
            }
            (Mode::Menu, _) if k.len() == 1 && !d.items.is_empty() => {
                let len = d.items.len();
                for i in 1..=len {
                    let j = (d.pos + i) % len;
                    if d.items[j]
                        .0
                        .trim()
                        .to_lowercase()
                        .starts_with(&k.to_lowercase())
                    {
                        d.pos = j;
                        break;
                    }
                }
            }
            _ => {
                let mut delta = movement(k, d.rows, d.cols);
                if matches!(d.mode, Mode::Check(_)) {
                    match k {
                        "left" => delta = -1,
                        "right" => delta = 1,
                        _ => (),
                    }
                }
                if matches!(d.mode, Mode::Menu | Mode::Tree(_) | Mode::Check(_)) {
                    d.pos = d
                        .pos
                        .saturating_add_signed(delta as isize)
                        .min(d.items.len().saturating_sub(1));
                } else {
                    d.top = d
                        .top
                        .saturating_add_signed(delta as isize)
                        .min(d.count.saturating_sub(d.rows))
                }
            }
        }
    }
    fn accept(&mut self) {
        let mut d = self.popup.take().unwrap();
        match d.mode {
            Mode::Menu | Mode::Merge | Mode::Tree(_) => {
                if d.pos < d.items.len() {
                    self.dispatch(d.items.swap_remove(d.pos).1)
                }
            }
            Mode::Edit(run) => {
                let value = d.edit.into_iter().collect::<String>();
                if run {
                    self.launch(&value)
                } else {
                    let v = &mut self.views[self.page];
                    v.query = value;
                    v.top = 0;
                    v.update(&self.s, &self.opt, true)
                }
            }
            Mode::Check(target) => self.apply_choices(target, d.items, d.chosen),
            Mode::Confirm(_, req) if d.pos == 1 => self.dispatch(Cmd::Send(req)),
            _ => (),
        }
    }
}
