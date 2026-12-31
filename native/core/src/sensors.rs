//! Hardware readings only. Match disk paths, never model strings.
use crate::system::{files, read};
use dbus::blocking::{stdintf::org_freedesktop_dbus::ObjectManager, Connection};
use serde_json::{json, Value as V};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
#[derive(Default)]
pub struct Sensors {
    last: Option<Instant>,
    smart: Vec<(String, String, f64, u64)>,
}
fn valid(v: f64) -> bool {
    v != 0. && (-50.0..=150.0).contains(&v)
}
fn input(p: &Path) -> Option<f64> {
    read(p)
        .parse::<i64>()
        .ok()
        .map(|n| n as f64 / 1000.)
        .filter(|&v| valid(v))
}
fn kind(name: &str, label: &str) -> &'static str {
    let text = format!("{name} {label}").to_lowercase();
    let any = |items: &[&str]| items.iter().any(|v| text.contains(v));
    if matches!(name, "drivetemp" | "nvme") {
        "drive"
    } else if any(&["gpu", "nouveau", "nvidia", "i915"]) || name == "xe" {
        "gpu"
    } else if any(&["spd5118", "jc42", "dimm", "ddr", "dram"]) || label.eq_ignore_ascii_case("RAM")
    {
        "memory"
    } else if any(&[
        "northbridge",
        "southbridge",
        "chipset",
        "pch",
        "motherboard",
        "vrm",
    ]) || label.eq_ignore_ascii_case("NB")
    {
        "board"
    } else if any(&[
        "cpu",
        "package id",
        "k10temp",
        "k8temp",
        "zenpower",
        "tctl",
        "tccd",
        "coretemp",
        "tdie",
    ]) {
        "cpu"
    } else if name.starts_with("en")
        || name.starts_with("eth")
        || any(&[" phy", " mac", "wlan", "ixgbe"])
    {
        "network"
    } else {
        "other"
    }
}
fn identity(name: &str) -> String {
    let p = Path::new("/sys/block").join(name);
    format!(
        "{}:{}:{}",
        p.canonicalize().unwrap_or_default().display(),
        read(p.join("dev")),
        read(p.join("diskseq"))
    )
}
fn smart(disks: &[V]) -> Result<Vec<(String, String, f64, u64)>, dbus::Error> {
    let service = "org.freedesktop.UDisks2";
    let conn = Connection::new_system()?;
    let t = Duration::from_millis(1500);
    let (owner,): (String,) = conn
        .with_proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", t)
        .method_call("org.freedesktop.DBus", "GetNameOwner", (service,))?;
    let objects = conn
        .with_proxy(owner, "/org/freedesktop/UDisks2", t)
        .get_managed_objects()?;
    let mut found = vec![];
    for d in disks {
        let Some(name) = d["name"].as_str() else {
            continue;
        };
        let Some(block) = objects
            .iter()
            .find(|(p, _)| {
                p.as_ref() as &str == format!("/org/freedesktop/UDisks2/block_devices/{name}")
            })
            .and_then(|(_, ifaces)| ifaces.get("org.freedesktop.UDisks2.Block"))
        else {
            continue;
        };
        let Some(drive) = block.get("Drive").and_then(|v| v.0.as_str()) else {
            continue;
        };
        let Some(ata) = objects
            .iter()
            .find(|(k, _)| &***k == drive)
            .and_then(|(_, ifaces)| ifaces.get("org.freedesktop.UDisks2.Drive.Ata"))
        else {
            continue;
        };
        if ata.get("SmartEnabled").and_then(|v| v.0.as_i64()) != Some(1) {
            continue;
        }
        if let (Some(temp), Some(time)) = (
            ata.get("SmartTemperature").and_then(|v| v.0.as_f64()),
            ata.get("SmartUpdated").and_then(|v| v.0.as_u64()),
        ) {
            let c = ((temp - 273.15) * 100.).round() / 100.;
            if valid(c) {
                found.push((name.to_string(), identity(name), c, time, drive.to_string()))
            }
        }
    }
    Ok(found
        .iter()
        .filter(|t| found.iter().filter(|x| x.4 == t.4).count() == 1)
        .map(|(n, id, c, t, _)| (n.clone(), id.clone(), *c, *t))
        .collect())
}
impl Sensors {
    pub fn sample(&mut self, disks: &mut [V]) -> Vec<V> {
        let mut rows = Vec::new();
        let mut sources = HashSet::new();
        let devices: Vec<(String, PathBuf)> = disks
            .iter()
            .filter_map(|r| {
                let name = r["name"].as_str()?;
                Some((
                    name.into(),
                    Path::new("/sys/block")
                        .join(name)
                        .join("device")
                        .canonicalize()
                        .ok()?,
                ))
            })
            .collect();
        for chip in files("/sys/class/hwmon") {
            let source = read(chip.join("name"));
            if source.is_empty() {
                continue;
            }
            sources.insert(source.clone());
            let dev = chip
                .join("device")
                .canonicalize()
                .unwrap_or_else(|_| chip.canonicalize().unwrap_or_else(|_| chip.clone()));
            let address = dev.file_name().unwrap_or_default().to_string_lossy();
            let matches: Vec<_> = devices.iter().filter(|d| d.1 == dev).collect();
            let disk = (matches.len() == 1).then(|| matches[0].0.as_str());
            if matches!(source.as_str(), "drivetemp" | "nvme") {
                if !["", "active", "unsupported"]
                    .contains(&read(dev.join("power/runtime_status")).as_str())
                    || matches!(
                        read(dev.join("state")).as_str(),
                        "offline" | "blocked" | "suspended" | "quiesce" | "dead"
                    )
                {
                    continue;
                }
                if source == "drivetemp"
                    && !disks.iter().any(|d| {
                        d["name"].as_str() == disk && d["inflight"].as_u64().unwrap_or(0) > 0
                    })
                {
                    continue;
                }
            }
            for p in files(&chip) {
                let filename = p.file_name().unwrap().to_string_lossy();
                let Some(channel) = filename
                    .strip_suffix("_input")
                    .filter(|c| c.starts_with("temp") && c[4..].parse::<u32>().is_ok())
                else {
                    continue;
                };
                let attr = |suffix: &str| read(chip.join(format!("{channel}_{suffix}")));
                if !matches!(attr("fault").as_str(), "" | "0")
                    || !matches!(attr("enable").as_str(), "" | "1")
                    || attr("type") == "0"
                {
                    continue;
                }
                let raw = attr("label");
                if matches!(
                    raw.to_lowercase().as_str(),
                    "disabled" | "disconnected" | "unused" | "not connected"
                ) {
                    continue;
                }
                let Some(c) = input(&p) else { continue };
                let kind = kind(&source, &raw);
                let label = if raw.is_empty() {
                    channel
                } else {
                    raw.strip_suffix(" Temperature").unwrap_or(&raw)
                };
                let prefix = match kind {
                    "cpu" => "CPU",
                    "network" => &source,
                    "drive" => disk.unwrap_or(&address),
                    _ if raw.is_empty() => &source,
                    _ => "",
                };
                let name = if prefix.is_empty()
                    || label
                        .to_lowercase()
                        .starts_with(&format!("{} ", prefix.to_lowercase()))
                {
                    label.into()
                } else if kind == "memory" && raw.is_empty() {
                    format!("{source} {address}")
                } else {
                    format!("{prefix} {label}")
                };
                let mut r = json!({"id":format!("hwmon:{source}:{address}:{channel}"),"name":name,"kind":kind,"source":source,"celsius":c});
                if kind == "drive" && disk.is_some() {
                    r["disk"] = json!(disk);
                    r["primary"] = json!(
                        raw.eq_ignore_ascii_case("Composite")
                            || (channel == "temp1" && (raw.is_empty() || source == "drivetemp"))
                    );
                }
                rows.push(r);
            }
        }
        let has_cpu = rows.iter().any(|r| r["kind"] == "cpu");
        for zone in files("/sys/class/thermal") {
            let z = zone.file_name().unwrap().to_string_lossy();
            if !z.starts_with("thermal_zone") {
                continue;
            }
            let name = read(zone.join("type"));
            let k = kind(&name, "");
            if name.is_empty()
                || sources.contains(&name)
                || k == "drive"
                || (k == "cpu" && has_cpu)
                || read(zone.join("mode")) == "disabled"
            {
                continue;
            }
            if let Some(c) = input(&zone.join("temp")) {
                rows.push(json!({"id":format!("zone:{name}:{z}"),"source":z,"name":name,"kind":k,"celsius":c}))
            }
        }
        if self
            .last
            .is_none_or(|t| t.elapsed() >= Duration::from_secs(30))
        {
            self.last = Some(Instant::now());
            self.smart = smart(disks).unwrap_or_default()
        }
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        for d in disks {
            let Some(name) = d["name"].as_str() else {
                continue;
            };
            let direct: Vec<_> = rows
                .iter()
                .filter(|r| r["disk"] == name && r["primary"] == true)
                .collect();
            if direct.len() == 1 {
                d["temp"] = direct[0]["celsius"].clone();
                continue;
            }
            if !direct.is_empty() {
                continue;
            }
            if let Some((_, _, c, time)) = self.smart.iter().find(|(n, id, _, time)| {
                n == name && now.checked_sub(*time).is_some_and(|a| a <= 900) && *id == identity(n)
            }) {
                rows.push(json!({"id":format!("smart:{name}"),"name":format!("{name} SMART"),"disk":name,"source":"UDisks2 SMART","celsius":c,"updated":time,"age":now-time,"kind":"drive"}));
                d["temp"] = json!(c);
            }
        }
        rows
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sensor_identity() {
        assert_eq!(kind("jc42", ""), "memory");
        assert_eq!(kind("nct", "Northbridge"), "board");
        assert_eq!(kind("other", "unknown"), "other");
        assert!(!valid(0.0) && !valid(f64::NAN) && !valid(254.));
    }
}
