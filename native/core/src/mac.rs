//! Apple Silicon inventory. Read only the properties the system exposes.

use plist::Value as P;
use serde_json::{json, Value as V};
use std::{collections::HashMap, process::Command, time::Instant};
pub fn uid(p: &sysinfo::Process) -> Option<u32> {
    p.user_id().map(|v| **v)
}
pub fn physical(name: &str) -> bool {
    name.starts_with("en") || name.starts_with("bridge")
}
fn output(cmd: &str, args: &[&str]) -> Vec<u8> {
    Command::new(cmd)
        .args(args)
        .env("LC_ALL", "C")
        .output()
        .ok()
        .filter(|r| r.status.success())
        .map(|r| r.stdout)
        .unwrap_or_default()
}
fn text(cmd: &str, args: &[&str]) -> String {
    String::from_utf8_lossy(&output(cmd, args))
        .trim()
        .to_string()
}
fn ioreg(class: &str, depth: &str) -> Vec<P> {
    let data = output(
        "/usr/sbin/ioreg",
        &["-a", "-l", "-r", "-d", depth, "-c", class],
    );
    P::from_reader_xml(data.as_slice())
        .ok()
        .and_then(|p| p.into_array())
        .unwrap_or_default()
}
#[derive(Default)]
pub struct Native {
    old: HashMap<String, [u64; 6]>,
    links: HashMap<(u64, String), (u64, u64)>,
    last: Option<Instant>,
    services: Vec<V>,
    users: Vec<V>,
    model: String,
}
impl Native {
    pub fn invalidate(&mut self) {
        self.last = None;
    }
    fn disks(&mut self, dt: Option<f64>) -> Vec<V> {
        let old = std::mem::take(&mut self.old);
        let mut disks = vec![];
        for dev in ioreg("IOBlockStorageDriver", "2") {
            let Some(node) = dev.as_dictionary() else {
                continue;
            };
            let Some(stats) = node.get("Statistics").and_then(P::as_dictionary) else {
                continue;
            };
            let Some(children) = node.get("IORegistryEntryChildren").and_then(P::as_array) else {
                continue;
            };
            for media in children.iter().filter_map(P::as_dictionary) {
                let Some(name) = media.get("BSD Name").and_then(P::as_string) else {
                    continue;
                };
                let model = media
                    .get("IORegistryEntryName")
                    .and_then(P::as_string)
                    .unwrap_or("")
                    .trim_end_matches(" Media");
                if model.to_lowercase().contains("disk image") {
                    continue;
                }
                let Some(v) = [
                    "Bytes (Read)",
                    "Bytes (Write)",
                    "Operations (Read)",
                    "Operations (Write)",
                    "Total Time (Read)",
                    "Total Time (Write)",
                ]
                .map(|k| stats.get(k).and_then(P::as_unsigned_integer))
                .into_iter()
                .collect::<Option<Vec<_>>>() else {
                    continue;
                };
                let n: [u64; 6] = v.try_into().unwrap();
                let mut row = json!({"name":name,"model":model,"capacity":media.get("Size").and_then(P::as_unsigned_integer),"type":if model.contains("SSD"){"SSD"}else{"Disk"},"read":n[0],"write":n[1]});
                let key = format!("{name}:{model}:{:?}", media.get("IORegistryEntryID"));
                if let Some((prior, t)) = old
                    .get(&key)
                    .filter(|a| {
                        a.iter()
                            .zip(n)
                            .all(|(previous, current)| *previous <= current)
                    })
                    .zip(dt)
                {
                    let diff = |i: usize| (n[i] - prior[i]) as f64;
                    for (k, i) in [
                        ("read_rate", 0),
                        ("write_rate", 1),
                        ("reads", 2),
                        ("writes", 3),
                    ] {
                        row[k] = json!(diff(i) / t)
                    }
                    let count = diff(2) + diff(3);
                    row["iops"] = json!(count / t);
                    if count > 0. {
                        row["latency"] = json!((diff(4) + diff(5)) / count / 1e6)
                    }
                    if diff(2) > 0. {
                        row["read_ms"] = json!(diff(4) / diff(2) / 1e6)
                    }
                    if diff(3) > 0. {
                        row["write_ms"] = json!(diff(5) / diff(3) / 1e6)
                    }
                }
                self.old.insert(key, n);
                disks.push(row);
            }
        }
        disks
    }
    fn apple_gpu(&mut self) -> Vec<V> {
        if self.model.is_empty() {
            self.model = text("/usr/sbin/sysctl", &["-n", "machdep.cpu.brand_string"])
        }
        let mut rows = vec![];
        for item in ioreg("IOAccelerator", "1") {
            let Some(stats) = item
                .as_dictionary()
                .and_then(|o| o.get("PerformanceStatistics"))
                .and_then(P::as_dictionary)
            else {
                continue;
            };
            let util = stats
                .get("Device Utilization %")
                .and_then(P::as_unsigned_integer)
                .filter(|v| *v <= 100);
            let used = stats
                .get("In use system memory")
                .and_then(P::as_unsigned_integer);
            if util.is_none() && used.is_none() {
                continue;
            }
            rows.push(json!({"index":rows.len(),"gpu":util,"used":used,"shared_memory":true,"name":format!("{} GPU (unified memory)",self.model),"processes":{}}));
        }
        rows
    }
    pub fn fill(&mut self, d: &mut V, starts: &HashMap<u32, u64>, dt: Option<f64>) -> Vec<V> {
        d["disks"] = V::Array(self.disks(dt));
        d["gpus"] = V::Array(self.apple_gpu());
        if self.last.is_none_or(|t| t.elapsed().as_secs() >= 5) {
            self.last = Some(Instant::now());
            self.services = services();
            self.users = users();
        }
        d["services"] = V::Array(self.services.clone());
        d["users"] = V::Array(self.users.clone());
        match crate::mac_windows::list(starts) {
            Ok(wins) => d["windows"] = V::Array(wins),
            Err(e) => d["window_error"] = json!(e),
        }
        self.network(starts, dt)
    }
}
fn services() -> Vec<V> {
    text("/bin/launchctl",&["list"]).lines().skip(1).filter_map(|l|{
  let mut it=l.split_whitespace();let pid=it.next()?.parse::<u32>().ok();let _status=it.next()?;let name=it.next()?;
  Some(json!({"name":name,"unit":name,"pid":pid,"status":if pid.is_some(){"Running"}else{"Stopped"},"active":if pid.is_some(){"active"}else{"inactive"},"scope":"User"}))
 }).collect()
}
fn users() -> Vec<V> {
    text("/usr/bin/who",&[]).lines().filter_map(|l|{
 let mut it=l.split_whitespace();let user=it.next()?;let sid=it.next()?;
 Some(json!({"sid":sid,"name":user,"client":sid,"kind":if sid=="console"{"Console"}else{"Terminal"},"status":"Logged in"}))
 }).collect()
}
fn endpoints(proto: &str) -> Vec<V> {
    let raw = text(
        "/usr/bin/nettop",
        &[
            "-m",
            proto,
            "-n",
            "-x",
            "-L",
            "1",
            "-J",
            "bytes_in,bytes_out,state",
        ],
    );
    let mut lines = raw.lines();
    let Some(header) = lines.next() else {
        return vec![];
    };
    let cols: Vec<_> = header.split(',').collect();
    let pos = |k: &str| cols.iter().position(|n| *n == k).unwrap_or(usize::MAX);
    let (state, rx, tx) = (pos("state"), pos("bytes_in"), pos("bytes_out"));
    let mut pid = None;
    let mut rows = vec![];
    for l in lines {
        let fields: Vec<_> = l.split(',').collect();
        let key = fields[0].trim();
        let Some((family, desc)) = key
            .split_once(' ')
            .filter(|(a, _)| matches!(*a, "tcp4" | "tcp6" | "udp4" | "udp6"))
        else {
            pid = key
                .rsplit_once('.')
                .and_then(|(_, s)| s.parse::<u32>().ok());
            continue;
        };
        let (left, right) = desc.split_once("<->").unwrap_or((desc, ""));
        let num = |i| fields.get(i).and_then(|s: &&str| s.parse::<u64>().ok());
        rows.push(json!({"pid":pid,"protocol":family.to_uppercase(),"local":left,"remote":right,"status":fields.get(state),"received":num(rx),"sent":num(tx)}));
    }
    rows
}
impl Native {
    fn network(&mut self, starts: &HashMap<u32, u64>, dt: Option<f64>) -> Vec<V> {
        let old = std::mem::take(&mut self.links);
        let mut sockets = vec![];
        for proto in ["tcp", "udp"] {
            for ep in endpoints(proto) {
                let id = ep["pid"]
                    .as_u64()
                    .and_then(|pid| starts.get(&(pid as u32)).map(|&start| (pid, start)));
                let local = ["local", "remote"].iter().any(|k| {
                    ep[*k].as_str().is_some_and(|s| {
                        s.starts_with("127.") || s.starts_with("::1.") || s.starts_with("[::1]")
                    })
                });
                let mut row = json!({"owners":id.map(|t|vec![t]),"local":local,"listening":ep["status"]=="Listen","protocol":proto.to_uppercase()});
                if proto == "tcp" {
                    if let (Some((_, start)), Some(rx), Some(tx)) =
                        (id, ep["received"].as_u64(), ep["sent"].as_u64())
                    {
                        let key = (
                            start,
                            format!("{}:{}:{}", ep["pid"], ep["local"], ep["remote"]),
                        );
                        if let Some(&(a, b)) = old.get(&key).filter(|(a, b)| *a <= rx && *b <= tx) {
                            row["rx"] = json!(super::rate(rx - a, dt));
                            row["tx"] = json!(super::rate(tx - b, dt));
                        }
                        self.links.insert(key, (rx, tx));
                        row["received"] = json!(rx);
                        row["sent"] = json!(tx);
                    }
                }
                sockets.push(row)
            }
        }
        sockets
    }
}
pub fn details(pid: u32, d: &mut V) {
    let mut list = vec![];
    let (mut fd, mut kind) = ("", "");
    let output = text(
        "/usr/sbin/lsof",
        &["-n", "-P", "-p", &pid.to_string(), "-Fftn"],
    );
    for line in output.lines() {
        if let Some(s) = line.strip_prefix('f') {
            fd = s;
            kind = ""
        }
        if let Some(s) = line.strip_prefix('t') {
            kind = s
        }
        if let Some(s) = line.strip_prefix('n') {
            list.push(json!({"fd":fd,"type":kind,"target":s}))
        }
    }
    d["files"] = V::Array(list);
}
pub fn action(r: &V) -> Result<V, String> {
    match r["op"].as_str() {
        Some("window" | "arrange") => crate::mac_windows::action(r),
        Some("connections") => Ok(V::Array(
            endpoints("tcp")
                .into_iter()
                .chain(endpoints("udp"))
                .collect(),
        )),
        Some("service") => {
            let name = r["name"].as_str().ok_or("Missing service")?;
            if !services()
                .iter()
                .any(|u| u["name"] == name && u["pid"] == r["pid"])
                || name.starts_with('-')
                || name.contains('/')
            {
                return Err("The selected service has changed".into());
            }
            let cmd = r["action"].as_str().unwrap_or_default();
            let mut task = Command::new("/bin/launchctl");
            match cmd {
                "start" | "stop" => task.args([cmd, name]),
                "restart" => task.args([
                    "kickstart",
                    "-k",
                    &format!("gui/{}/{name}", unsafe { libc::geteuid() }),
                ]),
                _ => return Err("Unsupported service control".into()),
            };
            let result = task.output().map_err(|e| e.to_string())?;
            if result.status.success() {
                Ok(json!({}))
            } else {
                Err(String::from_utf8_lossy(&result.stderr).into_owned())
            }
        }
        _ => Err("Use macOS login controls for this session".into()),
    }
}
