//! Bounded histories for every visible sensor and device. A missing point
//! breaks the trace, and disconnecting a device discards its old history.
use crate::{screen::*, table::*};
use serde_json::{json, Value as V};
use std::collections::{HashMap, VecDeque};
use unicode_width::UnicodeWidthStr;
const GAP: f64 = f64::NAN;
const MAX: usize = 192;
type Sample = [f64; 5];
type Series = VecDeque<Sample>;
#[derive(Default)]
pub struct Plots {
    history: HashMap<String, Series>,
    totals: [V; 2],
}

fn f(n: f64, places: usize, suffix: &str) -> String {
    if !n.is_finite() {
        "-".into()
    } else if places == 0 {
        format!("{}{suffix}", number(n))
    } else {
        format!("{n:.places$}{suffix}")
    }
}
fn memory(v: &V) -> String {
    v.as_f64().map(size).unwrap_or_else(|| "-".into())
}
fn ratio(used: &V, total: &V) -> f64 {
    let total = num(total);
    if total > 0. {
        num(used) * 100. / total
    } else {
        GAP
    }
}
fn partition(length: i32, n: i32, i: i32) -> (i32, i32) {
    let offset = i * length / n;
    (offset, (i + 1) * length / n - offset)
}
fn clocks_missing(s: &V) -> bool {
    !list(&s["ghz"]).iter().any(V::is_number)
}
fn clocks_are_uniform(s: &V) -> bool {
    list(&s["ghz"]).windows(2).all(|w| w[0] == w[1])
}
fn card(d: &V) -> String {
    format!("gpu{}{}", d["uuid"], d["index"])
}
fn device(row: &V, disk: bool) -> String {
    if disk {
        format!("drive{}", id(DISKS, row))
    } else {
        format!("adapter{}", name(row))
    }
}
fn highlight(rows: &[V], gpu_shown: bool) -> Vec<(&'static str, f64)> {
    let mut selected = vec![];
    for (kind, label) in [
        ("cpu", "CPU"),
        ("gpu", "GPU"),
        ("memory", "RAM"),
        ("drive", "Disk"),
        ("network", "NIC"),
        ("board", "Board"),
        ("other", "Sensor"),
    ] {
        if gpu_shown && kind == "gpu" {
            continue;
        }
        let rank = |r: &V| {
            let s = name(r).to_lowercase();
            kind == "cpu"
                && ["tctl", "package", "tdie", "x86_pkg"]
                    .iter()
                    .any(|k| s.contains(k))
        };
        if let Some(r) = rows
            .iter()
            .filter(|r| r["kind"] == kind && r["celsius"].is_number())
            .max_by(|a, b| {
                rank(a)
                    .cmp(&rank(b))
                    .then_with(|| num(&a["celsius"]).total_cmp(&num(&b["celsius"])))
            })
        {
            selected.push((label, num(&r["celsius"])));
            if selected.len() == 2 {
                break;
            }
        }
    }
    selected
}
// Leave a single header above a pair of graphs. At the smallest supported
// terminal height the two histories still have room for a one-cell trace.
fn paired_graphs(a: Area) -> (Area, Area) {
    let h = a.h - 1;
    if a.w < 56 || h >= 7 {
        let top = (h * 3 / 5).min(h - 3);
        (a.at(0, 1, a.w, top), a.at(0, 1 + top, a.w, h - top))
    } else {
        let left = a.w / 2;
        (a.at(0, 1, left, h), a.at(left, 1, a.w - left, h))
    }
}
fn heading(c: &mut Canvas, a: Area, label: &str, suffix: &str, temps: &[f64]) {
    let mut room = a.w - 2;
    if !suffix.is_empty() && (suffix.width() as i32) < room - 14 {
        let x = a.x + a.w - 1 - suffix.width() as i32;
        c.put(x, a.y, suffix, Blue);
        let mut p = 0;
        for &n in temps {
            let digits = format!("{n:.0}");
            let token = digits.clone() + if c.ascii { "C" } else { "°C" };
            if let Some(pos) = suffix[p..].find(&token) {
                p += pos;
                c.put(x + suffix[..p].width() as i32, a.y, &digits, color(n, Face));
                p += token.len();
            }
        }
        room -= suffix.width() as i32 + 2;
    }
    if room > 8 && label.width() as i32 > room {
        let head = fit(label, room - 2, c.ascii, false);
        let title = head
            .strip_suffix(if c.ascii { '.' } else { '…' })
            .unwrap_or(&head)
            .trim_end()
            .to_string()
            + "...";
        c.put(
            a.x + 1,
            a.y,
            fit(&title, room, c.ascii, false).trim_end(),
            Bold,
        )
    } else {
        c.put(
            a.x + 1,
            a.y,
            fit(label, room, c.ascii, false).trim_end(),
            Bold,
        )
    }
}
fn fields(c: &mut Canvas, a: Area, y: i32, pairs: &[(&str, String)]) {
    if y >= a.h {
        return;
    }
    let mut x = 1;
    for (k, v) in pairs {
        let n = k.width() as i32 + i32::from(!k.is_empty());
        if x + n + v.width() as i32 > a.w {
            continue;
        }
        c.put(a.x + x, a.y + y, k, Face);
        c.put(a.x + x + n, a.y + y, v, Blue);
        x += v.width() as i32 + n + 3;
    }
}
fn meter(c: &mut Canvas, a: Area, title: &str, p: f64, label: &str, kernel: f64) {
    let a = c.frame(a, title);
    if a.h <= 0 {
        return;
    }
    c.fill(a, ' ', Graph);
    let bars = a.h - 1;
    let units = if c.ascii { 1 } else { 2 };
    let lit = ((bars * units) as f64 * p.clamp(0., 100.) / 100.).round_ties_even() as i32;
    let red = (bars as f64 * kernel.clamp(0., 100.) / 100.).round_ties_even() as i32;
    let w = ((a.w - 3) / 2).clamp(1, 5);
    for i in 0..bars {
        let n = (lit - i * units).clamp(0, units);
        let symbol = match (c.ascii, n) {
            (true, 0) => ".",
            (true, _) => "#",
            (_, 0) => "░",
            (_, 1) => "▄",
            _ => "█",
        };
        let role = if n == 0 {
            Grid
        } else if i < red {
            Red
        } else {
            Graph
        };
        let bar = symbol.repeat(w as usize);
        c.put(
            a.x + (a.w - 2 * w - 1) / 2,
            a.y + bars - i - 1,
            format!("{bar} {bar}"),
            role,
        );
    }
    c.put(
        a.x + (a.w - label.width() as i32).max(0) / 2,
        a.y + bars,
        label,
        Graph,
    )
}
fn trace(c: &mut Canvas, a: Area, points: &Series, field: usize, scale: f64, role: Role) {
    let step = (a.w / 48).max(1);
    let height = a.h * if c.ascii { 1 } else { 4 } - 1;
    let mut last = None;
    for (i, p) in points
        .iter()
        .rev()
        .take(((a.w + step - 1) / step + 1) as usize)
        .enumerate()
        .rev()
    {
        let end = a.w - 1 - i as i32 * step;
        let ratio = (p[field] / scale).clamp(0., 1.);
        if !ratio.is_finite() {
            last = None;
            continue;
        }
        let target = ((1. - ratio) * height as f64).round_ties_even() as i32;
        let mut old = last.unwrap_or(target);
        let start = if last.is_some() { end - step + 1 } else { end };
        for x in start..=end {
            let n = (target as f64
                + (last.unwrap_or(target) - target) as f64 * (end - x) as f64 / step as f64)
                .round_ties_even() as i32;
            if x >= 0 {
                let lo = n.min(old);
                let hi = n.max(old);
                if c.ascii && height == 0 {
                    let glyph = b"._-=*#"[(ratio * 5.).round_ties_even() as usize] as char;
                    c.put(a.x + x, a.y, glyph.to_string(), role)
                } else if c.ascii {
                    for y in lo..=hi {
                        c.put(a.x + x, a.y + y, if y == n { "*" } else { "|" }, role)
                    }
                } else {
                    let mid = (n + old) / 2;
                    for cell in lo / 4..=hi / 4 {
                        let mut dots = 0;
                        for y in lo.max(cell * 4)..=hi.min(cell * 4 + 3) {
                            if (old.min(mid)..=old.max(mid)).contains(&y) {
                                dots |= [1, 2, 4, 64][(y % 4) as usize]
                            }
                            if (n.min(mid)..=n.max(mid)).contains(&y) {
                                dots |= [8, 16, 32, 128][(y % 4) as usize]
                            }
                        }
                        let ch = char::from_u32(0x2800 + dots).unwrap();
                        c.put(a.x + x, a.y + cell, ch.to_string(), role)
                    }
                }
            }
            old = n;
        }
        last = Some(target)
    }
}
fn plot(
    c: &mut Canvas,
    a: Area,
    points: &Series,
    field: usize,
    scale: f64,
    role: Role,
    second: Option<(usize, Role)>,
) {
    if a.h < 1 || a.w < 1 {
        return;
    }
    for y in 0..a.h {
        let line = if a.h > 2 && (a.h - 1 - y) % 3 == 0 {
            "┼───────"
        } else {
            "│       "
        };
        c.put(
            a.x,
            a.y + y,
            line.chars().cycle().take(a.w as usize).collect::<String>(),
            Grid,
        )
    }
    if let Some((i, r)) = second {
        trace(c, a, points, i, scale, r)
    }
    trace(c, a, points, field, scale, role)
}
fn scale(points: &Series, width: i32, offset: usize) -> f64 {
    let step = (width / 48).max(1);
    let n = ((width + step - 1) / step + 1).max(1) as usize;
    let peak = points
        .iter()
        .rev()
        .take(n)
        .flat_map(|p| p[offset..].iter().copied())
        .fold(1024., f64::max);
    2f64.powf(peak.log2().ceil())
}
impl Plots {
    pub fn apply(&mut self, s: &V) {
        let mut next = HashMap::with_capacity(self.history.len());
        let mut add = |k: String, v: Sample| {
            let mut h = self.history.remove(&k).unwrap_or_default();
            if h.len() == MAX {
                h.pop_front();
            }
            h.push_back(v);
            next.insert(k, h);
        };
        for (i, cpu) in list(&s["cpu"]).iter().enumerate() {
            let key = if i == 0 {
                "cpu".into()
            } else {
                format!("core{}", s["cpu_ids"][i - 1])
            };
            add(key, [num(&cpu[0]), num(&cpu[1]), GAP, GAP, GAP]);
        }
        let m = &s["mem"];
        add(
            "ram".into(),
            [ratio(&m["InUse"], &m["MemTotal"]), GAP, GAP, GAP, GAP],
        );
        for (key, fields) in [
            ("disks", ["busy", "read_rate", "write_rate"]),
            ("net", ["usage", "rx", "tx"]),
        ] {
            for r in list(&s[key]) {
                add(
                    device(r, key == "disks"),
                    [
                        num(&r[fields[0]]),
                        num(&r[fields[1]]),
                        num(&r[fields[2]]),
                        GAP,
                        GAP,
                    ],
                );
            }
        }
        for (i, key) in ["net_apps", "net_external"].iter().enumerate() {
            let rows = list(&s[*key]);
            let mut total = json!({"name":"All Applications"});
            for field in ["rx", "tx", "total", "tcp", "udp", "listeners"] {
                total[field] = json!(sum(rows, field))
            }
            if !rows.is_empty() {
                for r in rows.iter().chain([&total]) {
                    add(
                        format!("{key}{}", r["id"]),
                        [num(&r["rx"]), num(&r["tx"]), num(&r["total"]), GAP, GAP],
                    );
                }
            }
            self.totals[i] = total;
        }
        for r in list(&s["gpus"]) {
            add(
                card(r),
                [
                    num(&r["gpu"]),
                    if r["shared_memory"] == true {
                        num(&r["used"])
                    } else {
                        ratio(&r["used"], &r["total"])
                    },
                    num(&r["encoder"]),
                    num(&r["decoder"]),
                    num(&r["memory"]),
                ],
            );
        }
        self.history = next;
    }
    pub fn performance(&self, c: &mut Canvas, a: Area, s: &V, opt: &Options, combined: bool) {
        let Some(cpu) = self.history.get("cpu") else {
            return;
        };
        let usage = cpu.back().unwrap()[0];
        let kernel = cpu.back().unwrap()[1];
        let count = list(&s["cpu_ids"]).len();
        let logical = opt.logical && count != 0;
        let mem = &s["mem"];
        let used = size(num(&mem["InUse"]));
        let total = size(num(&mem["MemTotal"]));
        let ram = ratio(&mem["InUse"], &mem["MemTotal"]);
        let clocks: Vec<_> = list(&s["ghz"]).iter().filter_map(V::as_f64).collect();
        let mean = f(clocks.iter().sum::<f64>() / clocks.len() as f64, 2, " GHz");
        let mut speeds = format!("{count} CPUs   Avg {mean}");
        if a.w >= 94 {
            speeds += &format!(
                "   Max {}",
                f(clocks.into_iter().fold(GAP, f64::max), 2, " GHz")
            )
        }
        // The portable sampler can expose nominal frequency, not individual
        // core clocks. Do not label a repeated nominal value as live telemetry.
        let nominal = portable(s) && clocks_are_uniform(s);
        if clocks_missing(s) {
            speeds = format!("{count} CPUs");
        } else if nominal {
            speeds = format!("{count} CPUs   Reported {mean}");
        }
        let model = s["cpu_model"].as_str().unwrap_or("Processor");
        let mut highs = highlight(
            list(&s["temperatures"]),
            combined && s["gpus"][opt.device]["temp"].is_number(),
        );
        if combined && a.w < 70 {
            highs.truncate(1);
        }
        let values: Vec<_> = highs.iter().map(|r| r.1).collect();
        let temps = highs
            .iter()
            .map(|(label, n)| format!("{label} {n:.0}{}", if c.ascii { "C" } else { "°C" }))
            .collect::<Vec<_>>()
            .join("   ");
        let overlay = opt.kernel.then_some((1, Red));
        if combined && (a.h < 10 || a.w < 56) {
            heading(c, a, model, &temps, &values);
            let (load, memory) = paired_graphs(a);
            let fits = count <= ((load.w - 2) * (load.h - 2)) as usize;
            let mut title = if logical && !fits {
                format!("CPU total {}", pct(usage))
            } else {
                format!("CPU {}", pct(usage))
            };
            if !clocks_missing(s) {
                let clock = if nominal {
                    format!("Reported {mean}")
                } else {
                    mean
                };
                if title.len() + clock.len() + 7 <= load.w as usize {
                    title += &format!("  {clock}");
                }
            }
            let threads = format!("  {count} CPUs");
            if logical && fits && title.len() + threads.len() + 5 <= load.w as usize {
                title += &threads;
            }
            let grid = c.frame(load, &title);
            if logical && fits {
                self.cores(c, grid, s, overlay, !nominal)
            } else {
                plot(c, grid, cpu, 0, 100., Graph, overlay)
            }
            let ram_title = format!("RAM {}  {used} / {total}", pct(ram));
            let ram_title = if ram_title.len() + 5 <= memory.w as usize {
                ram_title
            } else {
                format!("RAM {}  {used}", pct(ram))
            };
            let grid = c.frame(memory, &ram_title);
            plot(c, grid, &self.history["ram"], 0, 100., Graph, None);
            return;
        }
        let below =
            !temps.is_empty() && model.width() + speeds.width() + temps.width() + 8 > a.w as usize;
        let right = if below {
            temps
        } else if temps.is_empty() {
            speeds.clone()
        } else {
            format!("{speeds}   {temps}")
        };
        heading(c, a, model, &right, &values);
        let mut stats = match a.h {
            29.. => 10,
            18.. => 5,
            14.. => 2,
            _ => 1,
        };
        if logical && count >= 48 && (28..33).contains(&a.h) {
            stats = 5
        }
        if combined && a.w < 70 {
            stats = stats.min(2);
        }
        let available = a.h - stats - 1;
        let mut ch =
            (available as f64 * if logical { 0.66 } else { 0.54 }).round_ties_even() as i32;
        if logical && count == 64 {
            ch = match available {
                22.. => ch.max(18),
                14.. => ch.max(10),
                10.. => 6,
                _ => ch,
            }
        }
        let mh = available - ch;
        let mw = if combined || a.w >= 72 { 14 } else { 12 };
        meter(
            c,
            a.at(0, 1, mw, ch),
            "CPU Usage",
            usage,
            &pct(usage),
            if opt.kernel { kernel } else { GAP },
        );
        meter(c, a.at(0, 1 + ch, mw, mh), "Mem Usage", ram, &used, GAP);
        let mut title = "CPU Usage History".to_string();
        if below {
            if a.w < 72 && !nominal && !clocks_missing(s) {
                title = format!("CPU History  {mean}")
            } else {
                title += &format!("  {speeds}")
            }
        } else if logical {
            title += &format!("  {count} CPUs");
            if !nominal && !clocks_missing(s) {
                title += " / GHz"
            }
        }
        if opt.kernel {
            title += &format!("  Kernel {}", pct(kernel))
        }
        let grid = c.frame(a.at(mw, 1, a.w - mw, ch), &title);
        if logical {
            self.cores(c, grid, s, overlay, !nominal)
        } else {
            plot(c, grid, cpu, 0, 100., Graph, overlay)
        }
        let label = if a.w >= 73 {
            "Physical Memory Usage History"
        } else {
            "RAM"
        };
        let grid = c.frame(
            a.at(mw, ch + 1, a.w - mw, mh),
            &format!("{label}  {used} / {total}  {}", pct(ram)),
        );
        plot(c, grid, &self.history["ram"], 0, 100., Graph, None);
        stats_block(c, a.at(0, a.h - stats, a.w, stats), s)
    }
    fn cores(
        &self,
        c: &mut Canvas,
        a: Area,
        s: &V,
        overlay: Option<(usize, Role)>,
        show_ghz: bool,
    ) {
        if a.h < 1 || a.w < 1 {
            return;
        }
        let ids = list(&s["cpu_ids"]);
        let count = ids.len() as i32;
        let mut cols = (count + a.h - 1) / a.h;
        while cols < count && cols * 2 <= a.w / 7 && (count + cols - 1) / cols > a.h / 3 {
            cols *= 2
        }
        if count == 64 && a.w >= 48 && a.h >= 4 {
            cols = if a.h >= 16 || (a.h >= 8 && a.w < 112) {
                8
            } else {
                16
            }
        }
        cols = cols.min(count).min(a.w);
        let rows = ((count + cols - 1) / cols).min(a.h);
        let min_width = a.w / cols - i32::from(cols > 1);
        c.fill(a, ' ', Grid);
        for (i, id) in ids.iter().enumerate() {
            let Some(hist) = self.history.get(&format!("core{id}")) else {
                continue;
            };
            let (r, col) = (i as i32 / cols, i as i32 % cols);
            if r >= rows {
                break;
            }
            let (x, w) = partition(a.w, cols, col);
            let (y, h) = partition(a.h, rows, r);
            let mut tile = a.at(x, y, w - i32::from(w > 2 && col < cols - 1), h);
            let label = format!("{:02}", id.as_u64().unwrap_or(i as u64));
            if a.h >= rows * 2 && min_width >= 3 {
                c.put(tile.x, tile.y, &label, White);
                let room = min_width - label.len() as i32 - 1;
                let clock = num(&s["ghz"][i]);
                let mut freq = f(clock, 2, " GHz");
                if freq.len() as i32 > room {
                    freq = f(clock, if room >= 4 { 2 } else { 1 }, "")
                }
                if show_ghz && clock.is_finite() && (freq.len() as i32) <= room {
                    c.put(tile.x + tile.w - freq.len() as i32, tile.y, freq, Cyan)
                }
                tile = tile.at(0, 1, tile.w, tile.h - 1);
            } else if min_width >= label.len() as i32 + 3 {
                c.put(tile.x, tile.y, &label, White);
                tile = tile.at(label.len() as i32, 0, tile.w, tile.h);
            }
            plot(c, tile, hist, 0, 100., Graph, overlay)
        }
    }
    pub fn graphics(&self, c: &mut Canvas, a: Area, s: &V, idx: usize, combined: bool) {
        let d = &s["gpus"][idx];
        let Some(h) = self.history.get(&card(d)) else {
            let inner = c.frame(a, "GPU");
            heading(
                c,
                inner,
                s["gpu_error"]
                    .as_str()
                    .filter(|x| !x.is_empty())
                    .unwrap_or("No GPU data available."),
                "",
                &[],
            );
            return;
        };
        let [usage, _, enc, dec, mc] = *h.back().unwrap();
        let mut model = name(d);
        if combined && a.w < 48 {
            // Preserve the model number at the end of a long adapter name.
            while model.width() + 17 > a.w as usize {
                let Some((_, end)) = model.split_once(' ') else {
                    break;
                };
                model = end;
            }
        }
        let heading = format!("GPU {}   {}", text(&d["index"]), model);
        if combined && (a.w < 56 || a.h < 7) {
            let unified = d["shared_memory"] == true;
            let power = d["watts"]
                .as_f64()
                .map(|n| f(n, 0, " W"))
                .unwrap_or_default();
            let suffix = if heading.width() + power.len() + 11 > a.w as usize {
                ""
            } else {
                &power
            };
            device_heading(c, a, d, &heading, suffix);
            let (load, mem) = paired_graphs(a);
            let has_memory = !unified || d["used"].is_number();
            let full = a.at(0, 1, a.w, a.h - 1);
            if usage.is_finite() || !unified {
                let grid = c.frame(
                    if has_memory { load } else { full },
                    &format!("GPU {}", pct(usage)),
                );
                plot(
                    c,
                    grid,
                    h,
                    0,
                    100.,
                    Graph,
                    (!unified).then_some((4, Yellow)),
                );
            }
            if has_memory {
                let tile = if unified && !usage.is_finite() {
                    full
                } else {
                    mem
                };
                let (label, limit) = if unified {
                    let limit = scale(h, tile.w, 1);
                    (
                        format!("Unified {}  Scale {}", memory(&d["used"]), size(limit)),
                        limit,
                    )
                } else {
                    (
                        format!("VRAM {} / {}", memory(&d["used"]), memory(&d["total"])),
                        100.,
                    )
                };
                let grid = c.frame(tile, &label);
                plot(c, grid, h, 1, limit, Graph, None);
            }
            return;
        }
        if d["shared_memory"] == true {
            // Apple reports actual unified memory used, without a dedicated
            // VRAM capacity. Plot byte counts, with an explicit vertical scale.
            let show_bytes = d["used"].is_number();
            let show_load = usage.is_finite();
            let panels = if show_bytes && show_load { 2 } else { 1 };
            let limit = scale(h, a.w / panels, 1);
            let suffix = if show_bytes {
                format!("Memory scale  {}", size(limit))
            } else {
                String::new()
            };
            device_heading(c, a, d, &heading, &suffix);
            let mw = if show_load && a.h >= 11 && a.w >= 72 {
                14
            } else {
                0
            };
            if mw > 0 {
                meter(
                    c,
                    a.at(0, 1, mw, a.h - 1),
                    "GPU Usage",
                    usage,
                    &pct(usage),
                    GAP,
                );
            }
            let panel = |i| {
                let (x, w) = partition(a.w - mw, panels, i);
                a.at(mw + x, 1, w, a.h - 1)
            };
            if show_load {
                let a = c.frame(panel(0), &format!("GPU Usage History {}", pct(usage)));
                plot(c, a, h, 0, 100., Graph, None);
            }
            if show_bytes {
                let a = c.frame(
                    panel(panels - 1),
                    &format!("Unified Memory {}", memory(&d["used"])),
                );
                plot(c, a, h, 1, limit, Graph, None);
            }
            return;
        }
        let mut sensors = format!(
            "Fan {}   {} / {} W",
            pct(num(&d["fan"])),
            f(num(&d["watts"]), 0, ""),
            f(num(&d["limit"]), 0, "")
        );
        if combined && heading.width() + sensors.len() + 11 > a.w as usize {
            sensors = d["watts"]
                .as_f64()
                .map(|n| f(n, 0, " W"))
                .unwrap_or_default();
        }
        device_heading(c, a, d, &heading, &sensors);
        let vram = format!("{} / {}", size(num(&d["used"])), size(num(&d["total"])));
        let large = a.h >= 11;
        let mw = if large && a.w >= 72 { 14 } else { 0 };
        if mw > 0 {
            meter(
                c,
                a.at(0, 1, mw, a.h - 2),
                "GPU Usage",
                usage,
                &pct(usage),
                GAP,
            )
        }
        let codec = if a.w >= 65 { 13.max(a.w / 6) } else { a.w / 6 };
        let widths = [a.w / 4, a.w - 2 * codec - a.w / 4, codec, codec];
        let fields_data = [
            ("GPU Usage History", "GPU", pct(usage)),
            ("Video Memory", "VRAM", vram),
            ("Video Encode", "Enc", pct(enc)),
            ("Video Decode", "Dec", pct(dec)),
        ];
        for (i, (long, short, v)) in fields_data.iter().enumerate() {
            let tile = if large {
                let (x, w) = partition(a.w - mw, 2, i as i32 % 2);
                let (y, h) = partition(a.h - 2, 2, i as i32 / 2);
                a.at(mw + x, 1 + y, w, h)
            } else {
                a.at(widths[..i].iter().sum(), 1, widths[i], a.h - 2)
            };
            let label = if long.len() + v.len() + 6 <= tile.w as usize {
                long
            } else {
                short
            };
            let inner = c.frame(tile, &format!("{label} {v}"));
            plot(c, inner, h, i, 100., Graph, (i == 0).then_some((4, Yellow)))
        }
        fields(
            c,
            a,
            a.h - 1,
            &[
                ("Core", f(num(&d["core_clock"]), 0, " MHz")),
                ("Memory", f(num(&d["mem_clock"]), 0, " MHz")),
                ("Mem I/O", pct(mc)),
                (
                    "",
                    if d["pstate"].is_null() {
                        "-".into()
                    } else {
                        format!("P{}", d["pstate"])
                    },
                ),
                (
                    "Driver",
                    d["driver"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .unwrap_or("-")
                        .to_owned(),
                ),
            ],
        );
    }
    pub fn network(&self, c: &mut Canvas, a: Area, r: Option<&V>, local: bool, all: bool) {
        let idx = usize::from(!local);
        let scope = ["net_apps", "net_external"][idx];
        let row = r.or_else(|| all.then_some(&self.totals[idx]));
        let Some((r, h)) =
            row.and_then(|v| Some((v, self.history.get(&format!("{scope}{}", v["id"]))?)))
        else {
            let inner = c.frame(a, "TCP Activity");
            heading(
                c,
                inner,
                "Select an application to view TCP transfer rates.",
                "",
                &[],
            );
            return;
        };
        let mut title = name(r).to_owned();
        if !r["pid"].is_null() {
            title += &format!("   PID {}", r["pid"])
        }
        let count = if a.w >= 96 { 3 } else { 2 };
        let max = scale(h, (a.w + count - 1) / count - 2, 0);
        let last = h.back().unwrap();
        let mut suffix = format!("Scale  {}", rate(max));
        if count == 2 {
            suffix = format!("TCP total  {}   {suffix}", rate(last[2]))
        }
        heading(c, a, &title, &suffix, &[]);
        for i in 0..count {
            let (x, w) = partition(a.w, count, i);
            let index = i as usize;
            let panel = c.frame(
                a.at(x, 1, w, a.h - 2),
                &format!(
                    "{}  {}",
                    ["TCP Receive", "TCP Send", "TCP Total"][index],
                    rate(last[index])
                ),
            );
            plot(c, panel, h, index, max, [Graph, Yellow, Cyan][index], None)
        }
        let mut parts = vec![
            ("TCP data sockets", number(num(&r["tcp"]))),
            ("UDP sockets", number(num(&r["udp"]))),
            ("TCP listeners", number(num(&r["listeners"]))),
        ];
        if r["members"].is_number() {
            parts.push(("Processes", number(num(&r["members"]))))
        }
        fields(c, a, a.h - 1, &parts)
    }
    pub fn transfers(&self, c: &mut Canvas, a: Area, s: &V, selected: Option<&V>, disk: bool) {
        let data = list(&s[if disk { "disks" } else { "net" }]);
        let rank = |r: &V| {
            if disk {
                r["read_rate"].as_f64().unwrap_or(0.) + r["write_rate"].as_f64().unwrap_or(0.)
            } else {
                r["rx"].as_f64().unwrap_or(0.) + r["tx"].as_f64().unwrap_or(0.)
            }
        };
        let Some(r) = selected.or_else(|| data.iter().max_by(|l, r| rank(l).total_cmp(&rank(r))))
        else {
            let inner = c.frame(
                a,
                if disk {
                    "Disk Activity"
                } else {
                    "Network Activity"
                },
            );
            heading(c, inner, "No counters available for this device.", "", &[]);
            return;
        };
        let Some(h) = self.history.get(&device(r, disk)) else {
            return;
        };
        let details = if disk {
            format!(
                "{}   {}   {}   {}",
                name(r),
                text(&r["model"]),
                text(&r["type"]),
                size(num(&r["capacity"]))
            )
        } else if s["platform"] == "macos" {
            name(r).to_owned()
        } else {
            format!(
                "{}   {}   {}",
                name(r),
                text(&r["status"]),
                f(num(&r["speed"]), 0, " Mbps")
            )
        };
        let labels = if disk {
            ["Active", "Read", "Write"]
        } else {
            ["Link", "Receive", "Send"]
        };
        let footer = if disk && a.h >= 10 { 2 } else { 1 };
        let ch = a.h - footer - 1;
        let apple = s["platform"] == "macos";
        let mw = if apple && !h.back().unwrap()[0].is_finite() {
            0
        } else {
            16.max(a.w / 5)
        };
        let limit = scale(h, (a.w - mw + 1) / 2, 1);
        device_heading(c, a, r, &details, &format!("Scale  {}", rate(limit)));
        let latest = h.back().unwrap();
        if mw > 0 {
            let meter = c.frame(
                a.at(0, 1, mw, ch),
                &format!("{} {}", labels[0], pct(latest[0])),
            );
            plot(c, meter, h, 0, 100., Graph, None);
        }
        for i in 1..=2 {
            let (x, w) = partition(a.w - mw, 2, i as i32 - 1);
            let panel = c.frame(
                a.at(mw + x, 1, w, ch),
                &format!("{} {}", labels[i], rate(latest[i])),
            );
            plot(
                c,
                panel,
                h,
                i,
                limit,
                if i == 1 { Graph } else { Yellow },
                None,
            )
        }
        if apple && disk {
            let mut values = vec![
                ("IOPS", number(num(&r["iops"]))),
                ("Avg", f(num(&r["latency"]), 2, " ms")),
                ("Read", f(num(&r["read_ms"]), 2, " ms")),
                ("Write", f(num(&r["write_ms"]), 2, " ms")),
            ];
            values.retain(|(_, v)| v != "-");
            fields(c, a, a.h - footer, &values);
            if footer == 2 {
                fields(
                    c,
                    a,
                    a.h - 1,
                    &[
                        ("Total read", memory(&r["read"])),
                        ("Written", memory(&r["write"])),
                    ],
                );
            }
        } else if disk {
            fields(
                c,
                a,
                a.h - footer,
                &[
                    ("IOPS", number(num(&r["iops"]))),
                    ("Avg", f(num(&r["latency"]), 2, " ms")),
                    ("Queue", f(num(&r["queue"]), 2, "")),
                    ("In flight", number(num(&r["inflight"]))),
                    ("I/O PSI", f(num(&s["io_pressure"]), 2, "%")),
                ],
            );
            if footer == 2 {
                fields(
                    c,
                    a,
                    a.h - 1,
                    &[
                        ("Total read", memory(&r["read"])),
                        ("Written", memory(&r["write"])),
                        ("Read", f(num(&r["read_ms"]), 2, " ms")),
                        ("Write", f(num(&r["write_ms"]), 2, " ms")),
                    ],
                );
            }
        } else {
            let values = [
                ("Received", size(num(&r["received"]))),
                ("Sent", size(num(&r["sent"]))),
                ("Errors", number(num(&r["errors"]))),
                ("Dropped", number(num(&r["drops"]))),
            ];
            fields(c, a, a.h - 1, if apple { &values[..3] } else { &values });
        }
    }
}
fn device_heading(c: &mut Canvas, a: Area, r: &V, label: &str, suffix: &str) {
    if let Some(t) = r["temp"].as_f64() {
        heading(
            c,
            a,
            label,
            &format!("{t:.0}{}   {suffix}", if c.ascii { "C" } else { "°C" }),
            &[t],
        );
    } else {
        heading(c, a, label, suffix, &[])
    }
}
fn stats_block(c: &mut Canvas, a: Area, s: &V) {
    let mem = &s["mem"];
    let ms = |k: &str| memory(&mem[k]);
    let p = list(&s["processes"]);
    let disks = list(&s["disks"]);
    let mut tasks = [
        ("Processes", number(p.len() as f64)),
        ("Threads", number(sum(p, "threads"))),
        ("Handles", number(num(&s["handles"]))),
    ];
    let up = s["uptime"]
        .as_f64()
        .map(|v| {
            let v = v as u64;
            format!(
                "{}:{:02}:{:02}:{:02}",
                v / 86400,
                v / 3600 % 24,
                v / 60 % 60,
                v % 60
            )
        })
        .unwrap_or_else(|| "-".into());
    if portable(s) && s["handles"].is_null() {
        tasks[2] = ("Windows", list(&s["windows"]).len().to_string());
    }
    let commit = ms("Committed_AS");
    let limit = ms("CommitLimit");
    if a.h < 5 {
        let mut first = tasks.to_vec();
        first.push(("Up", up));
        fields(c, a, 0, &first);
        if portable(s) {
            fields(
                c,
                a,
                1,
                &[
                    ("Available", ms("MemAvailable")),
                    ("Used", ms("InUse")),
                    ("Swap", ms("SwapUsed")),
                ],
            );
            return;
        }
        fields(
            c,
            a,
            1,
            &[
                ("Commit", format!("{commit} / {limit}")),
                ("Available", ms("MemAvailable")),
                ("Swap", ms("SwapUsed")),
            ],
        );
        return;
    }
    let mut blocks = [
        ("Totals", tasks),
        (
            "Physical Memory",
            [
                ("Total", ms("MemTotal")),
                ("Available", ms("MemAvailable")),
                ("Cache", ms("Cache")),
            ],
        ),
        (
            "Commit Charge",
            [
                ("Total", commit),
                ("Limit", limit),
                ("Swap", ms("SwapUsed")),
            ],
        ),
        (
            "System",
            [
                ("Up", up),
                ("CPUs", list(&s["cpu_ids"]).len().to_string()),
                ("I/O PSI", f(num(&s["io_pressure"]), 2, "%")),
            ],
        ),
        (
            "Kernel Memory",
            [
                ("Slab", ms("Slab")),
                ("Reclaim", ms("SReclaimable")),
                ("In use", ms("SUnreclaim")),
            ],
        ),
        (
            "Disk I/O",
            [
                ("Read", rate(sum(disks, "read_rate"))),
                ("Write", rate(sum(disks, "write_rate"))),
                ("Drives", disks.len().to_string()),
            ],
        ),
    ];
    if portable(s) {
        if mem["Cache"].is_null() {
            blocks[1].1[2] = ("In use", ms("InUse"));
        }
        if mem["CommitLimit"].is_null() {
            blocks[2] = (
                "Swap",
                [
                    ("Total", ms("SwapTotal")),
                    ("In use", ms("SwapUsed")),
                    ("Free", ms("SwapFree")),
                ],
            );
        }
        if s["io_pressure"].is_null() {
            blocks[3].1[2] = ("Services", list(&s["services"]).len().to_string());
        }
        if mem["Slab"].is_null() {
            let net = list(&s["net"]);
            blocks[4] = (
                "Networking",
                [
                    ("Receive", rate(sum(net, "rx"))),
                    ("Send", rate(sum(net, "tx"))),
                    ("Adapters", net.len().to_string()),
                ],
            );
        }
    }
    for (i, (title, pairs)) in blocks.iter().enumerate() {
        let (x, w) = partition(a.w, 3, i as i32 % 3);
        let panel = a.at(x, i as i32 / 3 * 5, w, 5);
        if panel.h <= 0 {
            break;
        }
        let inner = c.frame(panel, title);
        for (j, (key, val)) in pairs.iter().enumerate() {
            let y = inner.y + j as i32;
            let space = inner.w - val.width() as i32 - 2;
            c.put(inner.x + 1, y, fit(key, space, c.ascii, false), Face);
            c.put(inner.x + (space + 1).max(0), y, val, Blue)
        }
    }
}
