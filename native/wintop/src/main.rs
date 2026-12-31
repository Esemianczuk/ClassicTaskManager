//! Native Classic Task Manager for the terminal.
mod actions;
mod dialog;
mod inspect;
mod plots;
mod screen;
mod spec;
mod table;
mod ui;

use crate::{
    dialog::Dialog,
    plots::Plots,
    screen::{Area, Canvas, Hit},
    spec::*,
    table::*,
};
use clap::Parser;
use crossterm::{
    cursor::{Hide, Show},
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind,
        KeyModifiers,
    },
    execute,
    terminal::{self, EnterAlternateScreen, LeaveAlternateScreen},
};
use ratatui::{backend::CrosstermBackend, buffer::Buffer, layout::Rect, Terminal};
use serde_json::Value as V;
use std::{
    env,
    io::{self, IsTerminal, Write},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};
use unicode_width::UnicodeWidthStr;

// Page IDs are stable keys for the view, column and selection models.
// Only the display order determines keyboard shortcuts and numeric CLI tabs.
const TAB_ORDER: [usize; 8] = [APPS, PROC, SVC, PERF, GPU, NET, USERS, DISKS];

#[derive(Clone, Copy, PartialEq, Eq, Debug, clap::ValueEnum)]
enum Merge {
    Stacked,
    SideBySide,
}

fn tab_index(s: &str) -> Result<usize, String> {
    let key = s.to_ascii_lowercase();
    match key.as_str() {
        "cpu" => Ok(PERF),
        "adapter" => Ok(ADAPTERS),
        _ => TABS
            .iter()
            .position(|name| name.eq_ignore_ascii_case(s))
            .or_else(|| SHORT.iter().position(|name| name.eq_ignore_ascii_case(s)))
            .or_else(|| {
                key.parse::<usize>()
                    .ok()
                    .filter(|n| (1..=8).contains(n))
                    .map(|n| TAB_ORDER[n - 1])
            })
            .ok_or_else(|| "Choose a tab name, 1–8, or adapters.".into()),
    }
}
#[derive(Parser)]
#[command(
    version,
    about = "wintop — Classic Task Manager for terminals",
    after_help = "1–8 switch tabs. F9 opens actions. ? shows help. q quits."
)]
struct Cli {
    /// Applications, Processes, Services, Performance, GPU, Networking, Users, Drives, Adapters
    #[arg(long,value_parser=tab_index,value_name="NAME")]
    tab: Option<usize>,
    /// Combine Performance and GPU in one view
    #[arg(long, value_enum)]
    merge: Option<Merge>,
    /// Open one graph per logical CPU
    #[arg(long)]
    logical: bool,
    /// Seconds between samples (0.25 to 60)
    #[arg(long, default_value_t = 1., value_name = "SECONDS")]
    interval: f64,
    /// Use only printable ASCII cells
    #[arg(long)]
    ascii: bool,
    /// Use monochrome highlighting
    #[arg(long)]
    no_color: bool,
    /// Print a plain snapshot and exit (automatic for pipes)
    #[arg(long)]
    once: bool,
    /// Snapshot columns
    #[arg(long,value_parser=clap::value_parser!(u16).range(58..=600))]
    width: Option<u16>,
    /// Snapshot rows
    #[arg(long,value_parser=clap::value_parser!(u16).range(16..=250))]
    height: Option<u16>,
}

struct App {
    s: V,
    opt: Options,
    page: usize,
    merge: Option<Merge>,
    pair_tab: usize,
    views: [View; 9],
    plots: Plots,
    interval: f64,
    paused: bool,
    refresh: bool,
    quit: bool,
    compact: bool,
    ascii: bool,
    mono: bool,
    basic: bool,
    hits: Vec<(Area, Hit)>,
    popup: Option<Dialog>,
    notice: Option<(String, Instant)>,
    last_click: Option<(String, Instant)>,
    work: mpsc::Sender<actions::Job>,
    received: mpsc::Receiver<actions::Response>,
    running: usize,
}
impl App {
    fn new(cli: &Cli) -> Self {
        let term = env::var("TERM").unwrap_or_default();
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"]
            .iter()
            .filter_map(|k| env::var(k).ok())
            .find(|s| !s.is_empty());
        let ascii = cli.ascii
            || term == "linux"
            || (cfg!(unix) && locale.is_some_and(|s| !s.to_lowercase().contains("utf")));
        let desktop = cfg!(any(target_os = "macos", windows)) || env::var_os("DISPLAY").is_some();
        let page = cli.tab.unwrap_or(if cli.logical || cli.merge.is_some() {
            PERF
        } else if desktop {
            APPS
        } else {
            PROC
        });
        let (work, received) = actions::worker();
        Self {
            s: V::Null,
            opt: Options {
                logical: cli.logical,
                ..Default::default()
            },
            page: if cli.merge.is_some() && page == PERF {
                GPU
            } else {
                page
            },
            merge: cli.merge,
            pair_tab: if page == GPU { GPU } else { PERF },
            views: std::array::from_fn(View::new),
            plots: Plots::default(),
            interval: cli.interval,
            paused: false,
            refresh: true,
            quit: false,
            compact: false,
            ascii,
            mono: cli.no_color || env::var_os("NO_COLOR").is_some(),
            basic: !term.contains("256") && env::var_os("COLORTERM").is_none(),
            hits: vec![],
            popup: None,
            notice: None,
            last_click: None,
            work,
            received,
            running: 0,
        }
    }
    fn apply(&mut self, mut s: V) {
        if !s.is_object() || !s["processes"].is_array() {
            self.message("Sampler did not return process data.");
            return;
        }
        let first = self.s.is_null();
        self.opt.device %= list(&s["gpus"]).len().max(1);
        self.plots.apply(&s);
        gpu_rows(&mut s, self.opt.device);
        self.s = s;

        for v in &mut self.views {
            if first && self.s["platform"] == "macos" {
                v.mac_defaults();
            }
            if v.page != PERF {
                v.update(&self.s, &self.opt, first && !matches!(v.page, PROC | NET))
            }
        }
        self.live_dialog()
    }
    fn message(&mut self, msg: impl Into<String>) {
        self.notice = Some((msg.into(), Instant::now() + Duration::from_secs(4)))
    }
    fn frame(&mut self, buf: &mut Buffer) {
        let mut hits = std::mem::take(&mut self.hits);
        hits.clear();
        let mut canvas = Canvas {
            buf,
            ascii: self.ascii,
            mono: self.mono,
            basic: self.basic,
            hits: &mut hits,
        };
        self.draw(&mut canvas);
        self.hits = hits;
    }
}
fn lines(buf: &Buffer) -> String {
    let mut output = String::new();
    for cells in buf.content.chunks(buf.area.width as usize) {
        let mut row = String::new();
        let mut skip = 0;
        for cell in cells {
            if skip > 0 {
                skip -= 1;
                continue;
            }
            let symbol = cell.symbol();
            skip = symbol.width().saturating_sub(1);
            row.push_str(symbol)
        }
        output.push_str(row.trim_end());
        output.push('\n')
    }
    output
}
fn snapshot(cli: &Cli, mut app: App) -> io::Result<()> {
    let mut reader = ctm_core::Monitor::new();
    app.apply(reader.sample());
    thread::sleep(Duration::from_millis(350));
    app.apply(reader.sample());
    let (w, h) = terminal::size().unwrap_or((120, 36));
    let area = Rect::new(
        0,
        0,
        cli.width.unwrap_or(w.clamp(58, 600)),
        cli.height.unwrap_or(h.clamp(16, 250)),
    );
    let mut buf = Buffer::empty(area);
    app.frame(&mut buf);
    io::stdout().write_all(lines(&buf).as_bytes())
}

struct Restore;
impl Drop for Restore {
    fn drop(&mut self) {
        let _ = execute!(
            io::stdout(),
            DisableMouseCapture,
            LeaveAlternateScreen,
            Show
        );
        let _ = terminal::disable_raw_mode();
    }
}
fn key(k: KeyEvent) -> Option<String> {
    use KeyCode::*;
    if k.kind == KeyEventKind::Release {
        return None;
    }
    if k.modifiers.contains(KeyModifiers::CONTROL) {
        return match k.code {
            Char('c') => Some("ctrl-c".into()),
            Char(c) => Some(format!("ctrl-{c}")),
            _ => None,
        };
    }
    Some(match k.code {
        Char(c) => c.to_string(),
        F(n) => format!("f{n}"),
        Delete if k.modifiers.contains(KeyModifiers::SHIFT) => "K".into(),
        Up => "up".into(),
        Down => "down".into(),
        Left => "left".into(),
        Right => "right".into(),
        PageUp => "pgup".into(),
        PageDown => "pgdn".into(),
        Home => "home".into(),
        End => "end".into(),
        Esc => "esc".into(),
        Backspace => "backspace".into(),
        Enter => "enter".into(),
        Tab => "tab".into(),
        BackTab => "backtab".into(),
        Delete => "delete".into(),
        _ => return None,
    })
}

fn run(mut app: App) -> io::Result<()> {
    terminal::enable_raw_mode()?;
    let _restore = Restore;
    execute!(io::stdout(), EnterAlternateScreen, EnableMouseCapture, Hide)?;
    let mut term = Terminal::new(CrosstermBackend::new(io::stdout()))?;
    term.clear()?;
    // Each terminal owns one sampler worker. Backpressure bounds the queue
    // even when refresh is requested faster than the operating system responds.
    let (request, requests) = mpsc::sync_channel::<bool>(1);
    let (snapshots, receive) = mpsc::sync_channel(1);
    let worker = thread::spawn(move || {
        let mut m = ctm_core::Monitor::new();
        while let Ok(force) = requests.recv() {
            let snapshot = if force { m.sample_force() } else { m.sample() };
            if snapshots.send(snapshot).is_err() {
                break;
            }
        }
    });
    let mut pending = false;
    let mut dirty = true;
    let mut next = Instant::now();
    while !app.quit {
        let now = Instant::now();
        if !pending && (app.refresh || (!app.paused && now >= next)) {
            request
                .send(app.refresh)
                .map_err(|_| io::Error::other("Sampler stopped"))?;
            next = now + Duration::from_secs_f64(app.interval);
            pending = true;
            app.refresh = false;
        }
        match receive.try_recv() {
            Ok(s) => {
                app.apply(s);
                pending = false;
                dirty = true
            }
            Err(mpsc::TryRecvError::Disconnected) => {
                return Err(io::Error::other("Sampler stopped"))
            }
            _ => (),
        }
        while let Ok(response) = app.received.try_recv() {
            app.complete(response);
            dirty = true
        }
        if app.notice.as_ref().is_some_and(|(_, until)| now >= *until) {
            app.notice = None;
            dirty = true
        }
        if dirty {
            term.draw(|frame| app.frame(frame.buffer_mut()))?;
            dirty = false
        }
        if event::poll(Duration::from_millis(if pending { 24 } else { 75 }))? {
            match event::read()? {
                Event::Key(k) => {
                    if let Some(k) = key(k) {
                        if k == "ctrl-c" {
                            app.quit = true
                        } else {
                            app.key(&k)
                        }
                        dirty = true
                    }
                }
                Event::Mouse(mouse) => dirty = app.mouse(mouse),
                Event::Resize(..) => {
                    term.clear()?;
                    dirty = true
                }
                Event::FocusGained => dirty = true,
                _ => (),
            }
        }
    }
    drop(request);
    drop(receive);
    let _ = worker.join();
    Ok(())
}
fn main() {
    let cli = Cli::parse();
    if !(0.25..=60.).contains(&cli.interval) {
        eprintln!("Choose an interval from 0.25 to 60 seconds.");
        std::process::exit(2)
    }
    let app = App::new(&cli);
    let interactive = io::stdin().is_terminal()
        && io::stdout().is_terminal()
        && env::var("TERM").map_or(cfg!(windows), |s| !s.is_empty() && s != "dumb");
    let result = if cli.once || !interactive {
        snapshot(&cli, app)
    } else {
        run(app)
    };
    if let Err(e) = result {
        if e.kind() != io::ErrorKind::BrokenPipe {
            eprintln!("wintop: {e}");
            std::process::exit(1)
        }
    }
}

#[cfg(test)]
mod tests;
