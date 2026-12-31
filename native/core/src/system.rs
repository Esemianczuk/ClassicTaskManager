//! Linux system counters. Device identity and monotonic timestamps bound all deltas.
use serde_json::{json, Value as V};
use std::{collections::HashMap, fs, net::Ipv4Addr, path::Path, time::Instant};
pub fn read(path: impl AsRef<Path>) -> String {
    fs::read(path)
        .map(|v| String::from_utf8_lossy(&v).trim().to_owned())
        .unwrap_or_default()
}
pub fn files(p: impl AsRef<Path>) -> Vec<std::path::PathBuf> {
    let mut entries: Vec<_> = fs::read_dir(p)
        .into_iter()
        .flatten()
        .flatten()
        .map(|f| f.path())
        .collect();
    entries.sort();
    entries
}
fn numbers(s: &str) -> Vec<u64> {
    s.split_whitespace()
        .filter_map(|v| v.parse().ok())
        .collect()
}
#[derive(Default)]
pub struct System {
    times: HashMap<String, (u64, u64, u64)>,
    disks: HashMap<(String, String, u64), Vec<u64>>,
    net: HashMap<String, (u64, u64)>,
    last: Option<Instant>,
    model: String,
}
fn addresses() -> HashMap<String, String> {
    let mut result = HashMap::new();
    unsafe {
        let mut first = std::ptr::null_mut();
        if libc::getifaddrs(&mut first) != 0 {
            return result;
        }
        let mut next = first;
        while !next.is_null() {
            let item = &*next;
            next = item.ifa_next;
            if item.ifa_addr.is_null() || (*item.ifa_addr).sa_family as i32 != libc::AF_INET {
                continue;
            }
            let addr = &*item.ifa_addr.cast::<libc::sockaddr_in>();
            let ip = Ipv4Addr::from(addr.sin_addr.s_addr.to_ne_bytes()).to_string();
            let name = std::ffi::CStr::from_ptr(item.ifa_name)
                .to_string_lossy()
                .to_string();
            let s = result.entry(name).or_default();
            if !s.is_empty() {
                s.push_str(", ");
            }
            s.push_str(&ip)
        }
        libc::freeifaddrs(first);
    }
    result
}
fn cpu_pair(current: (u64, u64, u64), old: Option<(u64, u64, u64)>) -> [Option<f64>; 2] {
    let Some((total, idle, k)) = old.filter(|o| o.0 < current.0) else {
        return [None, None];
    };
    let f = 100. / (current.0 - total) as f64;
    [
        Some((100. - current.1.saturating_sub(idle) as f64 * f).max(0.)),
        Some((current.2.saturating_sub(k) as f64 * f).min(100.)),
    ]
}
fn model(p: &Path) -> String {
    let short = read(p.join("device/model"))
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let raw = read(format!("/run/udev/data/b{}", read(p.join("dev"))));
    if let Some(model) = raw.lines().find_map(|l| l.strip_prefix("E:ID_MODEL=")) {
        let full = if model.starts_with(&short) {
            model.into()
        } else {
            model.replace('_', " ")
        };
        if !short.is_empty()
            && full.starts_with(&short)
            && full.len() <= 120
            && full
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || " _+#().,-".contains(c))
        {
            return full;
        }
    }
    short
}
fn io(row: &mut V, cur: &[u64], prev: &[u64], sec: f64) {
    if sec <= 0. || [0, 2, 3, 4, 6, 7, 9, 10].iter().any(|&i| cur[i] < prev[i]) {
        return;
    }
    let d = |i: usize| (cur[i] - prev[i]) as f64;
    for (k, i, s) in [
        ("read_rate", 2, 512.),
        ("write_rate", 6, 512.),
        ("reads", 0, 1.),
        ("writes", 4, 1.),
        ("queue", 10, 0.001),
    ] {
        row[k] = json!(d(i) * s / sec)
    }
    let ios = d(0) + d(4);
    row["iops"] = json!(ios / sec);
    row["busy"] = json!((d(9) / (10. * sec)).min(100.));
    for (k, count, sum) in [
        ("read_ms", d(0), d(3)),
        ("write_ms", d(4), d(7)),
        ("latency", ios, d(3) + d(7)),
    ] {
        if count > 0. {
            row[k] = json!(sum / count)
        }
    }
}
impl System {
    fn disks(&mut self, sec: f64) -> Vec<V> {
        let previous = std::mem::take(&mut self.disks);
        let mut out = vec![];
        for p in files("/sys/block") {
            let name = p.file_name().unwrap().to_string_lossy().into_owned();
            if ["loop", "ram", "zram", "sr", "dm-", "md"]
                .iter()
                .any(|s| name.starts_with(s))
                || !p.join("device").is_dir()
            {
                continue;
            }
            let counts = numbers(&read(p.join("stat")));
            let capacity = read(p.join("size"))
                .parse::<u64>()
                .unwrap_or(0)
                .saturating_mul(512);
            if counts.len() < 11 || capacity == 0 {
                continue;
            }
            let key = (name.clone(), read(p.join("diskseq")), capacity);
            let kind = if name.starts_with("nvme") {
                "NVMe"
            } else {
                match read(p.join("queue/rotational")).as_str() {
                    "0" => "SSD",
                    "1" => "HDD",
                    _ => "Disk",
                }
            };
            let mut disk = json!({"name":name,"model":model(&p),"type":kind,"capacity":capacity,"read":counts[2]*512,"write":counts[6]*512,"inflight":counts[8]});
            if let Some(old) = previous.get(&key) {
                io(&mut disk, &counts, old, sec);
            }
            self.disks.insert(key, counts);
            out.push(disk);
        }
        out
    }
    fn network(&mut self, sec: f64) -> Vec<V> {
        let old = std::mem::take(&mut self.net);
        let addr = addresses();
        let mut out = Vec::new();
        for l in read("/proc/net/dev").lines().skip(2) {
            let Some((name, v)) = l.trim().split_once(':') else {
                continue;
            };
            let n = numbers(v);
            if n.len() < 16 {
                continue;
            }
            let p = Path::new("/sys/class/net").join(name);
            let speed = read(p.join("speed"))
                .parse::<u32>()
                .ok()
                .filter(|s| *s > 0 && *s < u32::MAX);
            let connected = read(p.join("operstate")) == "up"
                || (name == "lo" && read(p.join("carrier")) == "1");
            let mut row = json!({"name":name,"received":n[0],"sent":n[8],"errors":n[2]+n[10],"drops":n[3]+n[11],"ip":addr.get(name).cloned().unwrap_or_default(),"physical":p.join("device").exists(),"speed":speed,"status":if connected {"Connected"}else{"Disconnected"}});
            if let Some((rx, tx)) = old
                .get(name)
                .filter(|(rx, tx)| *rx <= n[0] && *tx <= n[8] && sec > 0.)
            {
                let (r, t) = ((n[0] - rx) as f64 / sec, (n[8] - tx) as f64 / sec);
                row["rx"] = json!(r);
                row["tx"] = json!(t);
                row["usage"] = json!(speed.map(|v| r.max(t) * 8. / 10000. / v as f64));
            }
            self.net.insert(name.into(), (n[0], n[8]));
            out.push(row)
        }
        out
    }
    pub fn sample(&mut self) -> V {
        let now = Instant::now();
        let dt = self
            .last
            .replace(now)
            .map(|t| now.duration_since(t).as_secs_f64())
            .unwrap_or(0.);
        let (mut ids, mut cpu, mut clocks) = (vec![], vec![], vec![]);
        let old = std::mem::take(&mut self.times);
        for l in read("/proc/stat")
            .lines()
            .take_while(|s| s.starts_with("cpu"))
        {
            let Some((id, fields)) = l.split_once(' ') else {
                continue;
            };
            let t = numbers(fields);
            if t.len() < 8 {
                continue;
            }
            let cur = (t[..8].iter().sum(), t[3] + t[4], t[2] + t[5] + t[6]);
            cpu.push(cpu_pair(cur, old.get(id).copied()));
            self.times.insert(id.into(), cur);
            if let Ok(i) = id[3..].parse::<u32>() {
                ids.push(i);
                clocks.push(
                    read(format!(
                        "/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq"
                    ))
                    .parse::<f64>()
                    .ok()
                    .filter(|v| *v > 0.)
                    .map(|n| n / 1e6),
                );
            }
        }
        if self.model.is_empty() || clocks.iter().any(Option::is_none) {
            let mut id = None;
            for l in read("/proc/cpuinfo").lines() {
                if let Some((k, s)) = l.split_once(':') {
                    let v = s.trim();
                    match k.trim() {
                        "model name" if self.model.is_empty() => self.model = v.into(),
                        "processor" => id = v.parse::<u32>().ok(),
                        "cpu MHz" => {
                            if let Some(i) = id.and_then(|i| ids.binary_search(&i).ok()) {
                                if clocks[i].is_none() {
                                    clocks[i] =
                                        v.parse::<f64>().ok().filter(|m| *m > 0.).map(|m| m / 1000.)
                                }
                            }
                        }
                        _ => (),
                    }
                }
            }
        }
        let mut mem = HashMap::new();
        for line in read("/proc/meminfo").lines() {
            if let Some((k, rest)) = line.split_once(':') {
                if let Some(n) = numbers(rest).first() {
                    mem.insert(k.to_owned(), n * 1024);
                }
            }
        }
        for (total, a, b, add) in [
            ("InUse", "MemTotal", "MemAvailable", false),
            ("Cache", "Cached", "SReclaimable", true),
            ("SwapUsed", "SwapTotal", "SwapFree", false),
        ] {
            if let (Some(&a), Some(&b)) = (mem.get(a), mem.get(b)) {
                mem.insert(
                    total.to_owned(),
                    if add { a + b } else { a.saturating_sub(b) },
                );
            }
        }
        let pressure = read("/proc/pressure/io")
            .lines()
            .find(|s| s.starts_with("some "))
            .and_then(|l| {
                l.split_whitespace()
                    .find_map(|x| x.strip_prefix("avg10=")?.parse::<f64>().ok())
            })
            .filter(|v| (0.0..=100.).contains(v));
        json!({"platform":"linux","uid":unsafe{libc::geteuid()},"cpu":cpu,"cpu_model":self.model,"cpu_ids":ids,"ghz":clocks,
 "mem":mem,"uptime":read("/proc/uptime").split_whitespace().next().and_then(|n|n.parse::<f64>().ok()),"handles":numbers(&read("/proc/sys/fs/file-nr")).first(),
 "net":self.network(dt),"disks":self.disks(dt),"io_pressure":pressure})
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn delta() {
        assert_eq!(
            cpu_pair((110, 20, 11), Some((100, 16, 10))),
            [Some(60.), Some(10.)]
        );
        assert_eq!(cpu_pair((1, 0, 0), None), [None, None]);
    }
    #[test]
    fn disk_reset() {
        let mut d = json!({});
        let mut new = [0u64; 11];
        new[4] = 1;
        new[6] = 2;
        new[9] = 35;
        io(&mut d, &new, &[0; 11], 1.);
        assert_eq!(d["write_rate"], 1024.);
        assert_eq!(d["busy"], 3.5);
        assert!(d["read_ms"].is_null());
        let mut r = json!({});
        io(&mut r, &[0; 11], &new, 1.);
        assert!(r["busy"].is_null());
    }
}
