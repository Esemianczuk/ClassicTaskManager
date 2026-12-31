//! Render through Ratatui's cell buffer for both the interactive and plain paths.
//! Keep hit regions in cell coordinates so mouse and keyboard share commands.
use ratatui::{
    buffer::Buffer,
    style::{Color, Modifier, Style},
};
use std::borrow::Cow;
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};
pub use Role::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    Cmd(&'static str),
    Tab(usize),
    Row(usize),
    Sort(&'static str),
    Plot(usize),
    Item(usize),
    Section(usize),
    Confirm(bool),
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Area {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}
impl Area {
    pub fn new(x: i32, y: i32, w: i32, h: i32) -> Self {
        Self { x, y, w, h }
    }
    pub fn at(self, x: i32, y: i32, w: i32, h: i32) -> Self {
        Self::new(self.x + x, self.y + y, w.min(self.w - x), h.min(self.h - y))
    }
    pub fn contains(self, x: i32, y: i32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }
    pub fn body(self) -> Self {
        self.at(1, 1, self.w - 2, self.h - 2)
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    Face,
    Bold,
    Shade,
    Light,
    Blue,
    Title,
    TitleDim,
    Selected,
    Paper,
    Numeric,
    Danger,
    Dim,
    Sort,
    Tab,
    Graph,
    Grid,
    Red,
    Yellow,
    White,
    Cyan,
    Shadow,
    Warning,
    Cool,
    Warm,
    Hot,
    CoolPaper,
    WarmPaper,
    HotPaper,
    CoolSelected,
    WarmSelected,
    HotSelected,
    Key,
    TitleIcon,
    Button,
    Active,
}
impl Role {
    fn style(self, mono: bool, basic: bool) -> Style {
        let (fg, bg, f, b) = match self {
            Face => (16, 252, 0, 7),
            Bold => (16, 252, 0, 7),
            Shade => (242, 252, 0, 7),
            Light => (231, 252, 7, 7),
            Blue => (18, 252, 4, 7),
            Title => (231, 18, 7, 4),
            TitleDim => (153, 18, 7, 4),
            Selected => (231, 18, 7, 4),
            Paper => (16, 231, 0, 7),
            Numeric => (17, 231, 4, 7),
            Danger => (124, 231, 1, 7),
            Dim => (244, 231, 0, 7),
            Sort => (17, 250, 0, 7),
            Tab => (18, 231, 4, 7),
            Graph => (46, 16, 2, 0),
            Grid => (22, 16, 2, 0),
            Red => (196, 16, 1, 0),
            Yellow => (226, 16, 3, 0),
            White => (231, 16, 7, 0),
            Cyan => (51, 16, 6, 0),
            Shadow => (240, 240, 0, 0),
            Warning => (124, 252, 1, 7),
            Cool => (22, 252, 2, 7),
            Warm => (130, 252, 3, 7),
            Hot => (124, 252, 1, 7),
            CoolPaper => (22, 231, 2, 7),
            WarmPaper => (130, 231, 3, 7),
            HotPaper => (124, 231, 1, 7),
            CoolSelected => (120, 18, 2, 4),
            WarmSelected => (221, 18, 3, 4),
            HotSelected => (210, 18, 1, 4),
            Key => (231, 18, 7, 4),
            TitleIcon => (46, 18, 2, 4),
            Button => (16, 252, 0, 7),
            Active => (231, 18, 7, 4),
        };
        let mut style = Style::reset();
        if mono {
            if matches!(
                self,
                Selected
                    | Tab
                    | Sort
                    | Active
                    | Title
                    | Key
                    | CoolSelected
                    | HotSelected
                    | WarmSelected
            ) {
                return style.add_modifier(Modifier::REVERSED);
            }
        } else {
            let (fg, bg) = if basic {
                (if self == Light { 0 } else { f }, b)
            } else {
                (fg, bg)
            };
            style = style.fg(Color::Indexed(fg)).bg(Color::Indexed(bg));
        }
        if matches!(
            self,
            Title
                | Bold
                | Tab
                | Key
                | Warning
                | Active
                | TitleIcon
                | Cool
                | Warm
                | Hot
                | CoolSelected
                | HotSelected
                | WarmSelected
                | CoolPaper
                | HotPaper
                | WarmPaper
        ) {
            style = style.add_modifier(Modifier::BOLD);
        }
        if (mono && matches!(self, Graph | Red | Yellow))
            || (basic && !mono && matches!(self, Graph | Light | White | Cyan | Red | Yellow))
        {
            style = style.add_modifier(Modifier::BOLD)
        }
        if (mono && self == Shade) || ((mono || basic) && self == Grid) {
            style = style.add_modifier(Modifier::DIM)
        }
        style
    }
}
pub fn color(t: f64, on: Role) -> Role {
    let colors = match on {
        Selected => [CoolSelected, WarmSelected, HotSelected],
        Paper => [CoolPaper, WarmPaper, HotPaper],
        _ => [Cool, Warm, Hot],
    };
    colors[usize::from(t >= 60.) + usize::from(t >= 80.)]
}

pub fn clean(s: &str, ascii: bool) -> Cow<'_, str> {
    if s.bytes().all(|c| (32..127).contains(&c)) {
        return Cow::Borrowed(s);
    }
    Cow::Owned(
        s.chars()
            .map(|c| {
                if c.is_control()
                    || c.width().unwrap_or(0) == 0
                    || matches!(c, '\u{2028}' | '\u{2029}')
                {
                    return if c.is_whitespace() { ' ' } else { '?' };
                }
                if !ascii || c.is_ascii() {
                    return c;
                }
                match c {
                    '─' | '–' | '—' | '━' => '-',
                    '│' | '┃' => '|',
                    '┌' | '┐' | '└' | '┘' | '├' | '┤' | '┬' | '┴' | '┼' => '+',
                    '▲' | '↑' => '^',
                    '▼' | '↓' => 'v',
                    '◀' | '←' => '<',
                    '▶' | '→' => '>',
                    '░' | '…' | '·' => '.',
                    '▒' => ':',
                    '▓' | '█' | '▄' | '▀' => '#',
                    '×' => 'x',
                    '•' => 'o',
                    '°' => '-',
                    _ => '?',
                }
            })
            .collect(),
    )
}
pub fn fit(s: &str, w: i32, ascii: bool, right: bool) -> String {
    if w <= 0 {
        return String::new();
    }
    let s = clean(s, ascii);
    let n = w as usize;
    let len = s.width();
    if len <= n {
        let pad = " ".repeat(n - len);
        if right {
            format!("{pad}{s}")
        } else {
            format!("{s}{pad}")
        }
    } else {
        let mut left = n - 1;
        let mut text: String = s
            .chars()
            .take_while(|c| {
                let v = c.width().unwrap_or(1);
                if v <= left {
                    left -= v;
                    true
                } else {
                    false
                }
            })
            .collect();
        text.push(if ascii { '.' } else { '…' });
        text.push_str(&" ".repeat(left));
        text
    }
}

pub struct Canvas<'a> {
    pub buf: &'a mut Buffer,
    pub ascii: bool,
    pub mono: bool,
    pub basic: bool,
    pub hits: &'a mut Vec<(Area, Hit)>,
}
impl Canvas<'_> {
    pub fn width(&self) -> i32 {
        self.buf.area.width.into()
    }
    pub fn height(&self) -> i32 {
        self.buf.area.height.into()
    }
    pub fn put(&mut self, x: i32, y: i32, s: impl AsRef<str>, role: Role) {
        if x < 0 || y < 0 || x >= self.width() || y >= self.height() {
            return;
        }
        self.buf.set_string(
            x as u16,
            y as u16,
            clean(s.as_ref(), self.ascii),
            role.style(self.mono, self.basic),
        );
    }
    pub fn fill(&mut self, a: Area, c: char, role: Role) {
        if a.w <= 0 || a.h <= 0 {
            return;
        }
        let s = c.to_string().repeat(a.w as usize);
        for y in a.y..a.y + a.h {
            self.put(a.x, y, &s, role)
        }
    }
    pub fn hit(&mut self, a: Area, action: Hit) {
        self.hits.push((a, action));
    }
    pub fn button(&mut self, x: i32, y: i32, label: &str, role: Role, action: Hit) {
        self.put(x, y, label, role);
        self.hit(Area::new(x, y, label.width() as i32, 1), action);
    }
    pub fn frame(&mut self, a: Area, title: &str) -> Area {
        if a.w < 2 || a.h < 2 {
            return a.body();
        }
        let rule = "─".repeat((a.w - 2) as usize);
        self.put(a.x, a.y, format!("┌{rule}┐"), Shade);
        self.put(a.x, a.y + a.h - 1, format!("└{rule}┘"), Light);
        self.fill(a.at(0, 1, 1, a.h - 2), '│', Shade);
        self.fill(a.at(a.w - 1, 1, 1, a.h - 2), '│', Light);
        if !title.is_empty() && a.w > 5 {
            let width = (title.width() as i32).min(a.w - 5);
            self.put(
                a.x + 2,
                a.y,
                format!(
                    " {} ",
                    title.chars().take(width as usize).collect::<String>()
                ),
                Face,
            );
        }
        a.body()
    }
    pub fn temp(&mut self, x: i32, y: i32, t: f64, prec: usize, base: Role) {
        let digits = format!("{t:.prec$}");
        self.put(x, y, &digits, color(t, base));
        self.put(
            x + digits.len() as i32,
            y,
            if self.ascii { "C" } else { "°C" },
            base,
        )
    }
}
