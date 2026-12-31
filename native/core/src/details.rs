//! Slow detail queries run only on request. Never read remote mounts or raw disks.
use super::{
    linuxproc,
    system::{files, read},
};
use anyhow::{Context, Result};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet},
    fs,
    net::IpAddr,
    os::unix::ffi::OsStrExt,
    path::Path,
};
fn link(p: impl AsRef<Path>) -> Option<String> {
    Some(fs::read_link(p).ok()?.to_string_lossy().into_owned())
}
fn descriptors(root: &Path) -> std::io::Result<Vec<V>> {
    let mut rows = vec![];
    for entry in fs::read_dir(root.join("fd"))? {
        let p = entry?.path();
        let Ok(fd) = p.file_name().unwrap().to_string_lossy().parse::<u32>() else {
            continue;
        };
        let target = match fs::read_link(p) {
            Ok(v) => v.to_string_lossy().into_owned(),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        let kind = if target.starts_with("socket:") {
            "Socket"
        } else if target.starts_with("pipe:") {
            "Pipe"
        } else if target.starts_with("anon_inode:") {
            "Anonymous"
        } else {
            "File"
        };
        rows.push(json!({"fd":fd,"type":kind,"target":target}));
    }
    rows.sort_by_key(|x| x["fd"].as_u64());
    Ok(rows)
}
fn thread(p: &Path) -> Option<V> {
    let raw = read(p.join("stat"));
    let (prefix, fields) = raw.rsplit_once(") ")?;
    let (tid, name) = prefix.split_once(" (")?;
    let fields: Vec<_> = fields.split_whitespace().collect();
    let number = |i: usize| fields.get(i).and_then(|v| v.parse::<u64>().ok());
    let hz = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
    Some(
        json!({"tid":tid.parse::<u32>().ok()?,"name":name,"state":fields.first()?,"cpu_time":(number(11)?+number(12)?)as f64/hz as f64,"nice":fields.get(16).and_then(|v|v.parse::<i64>().ok()),"priority":fields.get(15).and_then(|v|v.parse::<i64>().ok()),"cpu":number(36),"start":number(19)}),
    )
}
fn endpoint(s: &str) -> Option<String> {
    let (host, port) = s.split_once(':')?;
    let port = u16::from_str_radix(port, 16).ok()?;
    let mut bytes = vec![];
    for chunk in host.as_bytes().chunks_exact(8) {
        bytes.extend(
            u32::from_str_radix(std::str::from_utf8(chunk).ok()?, 16)
                .ok()?
                .to_ne_bytes(),
        );
    }
    let ip = match bytes.len() {
        4 => IpAddr::from(<[u8; 4]>::try_from(bytes).ok()?),
        16 => IpAddr::from(<[u8; 16]>::try_from(bytes).ok()?),
        _ => return None,
    };
    if ip.is_unspecified() && port == 0 {
        return None;
    }
    Some(std::net::SocketAddr::new(ip, port).to_string())
}
fn connections() -> Vec<V> {
    let mut rows = vec![];
    let mut owners = HashMap::new();
    for p in files("/proc") {
        let Ok(pid) = p.file_name().unwrap().to_string_lossy().parse::<u32>() else {
            continue;
        };
        let Some(start) = read(p.join("stat"))
            .rsplit_once(") ")
            .and_then(|(_, s)| s.split_whitespace().nth(19)?.parse::<u64>().ok())
        else {
            continue;
        };
        for fd in files(p.join("fd")) {
            if let Some(inode) = link(fd).and_then(|s| {
                s.strip_prefix("socket:[")?
                    .strip_suffix(']')?
                    .parse::<u64>()
                    .ok()
            }) {
                owners
                    .entry(inode)
                    .or_insert_with(HashSet::new)
                    .insert((pid, start));
            }
        }
    }
    for (file, proto) in [
        ("tcp", "TCP"),
        ("udp", "UDP"),
        ("tcp6", "TCPv6"),
        ("udp6", "UDPv6"),
    ] {
        for line in read(format!("/proc/net/{file}")).lines().skip(1) {
            let cols: Vec<_> = line.split_whitespace().collect();
            if cols.len() < 10 {
                continue;
            }
            let local = endpoint(cols[1]);
            let remote = endpoint(cols[2]);
            let Some(inode) = cols[9].parse::<u64>().ok() else {
                continue;
            };
            let owner = owners
                .get(&inode)
                .filter(|s| s.len() == 1)
                .and_then(|s| s.iter().next())
                .filter(|(pid, start)| linuxproc::check(*pid, *start).is_ok());
            let pid = owner.map(|t| t.0);
            let state = if proto.starts_with("UDP") {
                None
            } else {
                [
                    "Unknown",
                    "Established",
                    "Syn Sent",
                    "Syn Received",
                    "Fin Wait 1",
                    "Fin Wait 2",
                    "Time Wait",
                    "Closed",
                    "Close Wait",
                    "Last Ack",
                    "Listen",
                    "Closing",
                    "New Syn Received",
                ]
                .get(usize::from_str_radix(cols[3], 16).unwrap_or(0))
                .copied()
            };
            let name = pid.map(|id| read(format!("/proc/{id}/comm")));
            rows.push(json!({"protocol":proto,"pid":pid,"start":owner.map(|t|t.1),"name":name,"local":local,"remote":remote,"status":state}));
        }
    }
    rows
}
fn volumes() -> Vec<V> {
    let mut out = Vec::new();
    for line in read("/proc/self/mountinfo").lines() {
        let Some((mount, info)) = line.split_once(" - ") else {
            continue;
        };
        let fields: Vec<_> = mount.split_whitespace().collect();
        let fields2: Vec<_> = info.split_whitespace().collect();
        if fields.len() < 5
            || fields[3] != "/"
            || fields2.len() < 2
            || !fields2[1].starts_with("/dev/")
            || !matches!(
                fields2[0],
                "ext2" | "ext3" | "ext4" | "xfs" | "vfat" | "exfat" | "ntfs3" | "f2fs" | "btrfs"
            )
        {
            continue;
        }
        let path = fields[4]
            .replace("\\040", " ")
            .replace("\\011", "\t")
            .replace("\\012", "\n")
            .replace("\\134", "\\");
        let mut row = json!({"mount":path,"device":fields2[1],"fs":fields2[0]});
        let Some(dev) = Path::new("/sys/dev/block")
            .join(fields[2])
            .canonicalize()
            .ok()
        else {
            out.push(row);
            continue;
        };
        let block = if dev.join("partition").exists() {
            dev.parent().unwrap_or(&dev)
        } else {
            &dev
        };
        if read(block.join("device/power/runtime_status")) != "suspended"
            && matches!(
                read(block.join("device/state")).as_str(),
                "live" | "running"
            )
        {
            if let Ok(p) = std::ffi::CString::new(Path::new(&path).as_os_str().as_bytes()) {
                let mut st = std::mem::MaybeUninit::<libc::statvfs>::uninit();
                if unsafe { libc::statvfs(p.as_ptr(), st.as_mut_ptr()) } == 0 {
                    let s = unsafe { st.assume_init() };
                    let u = s.f_frsize;
                    let used = s.f_blocks.saturating_sub(s.f_bfree) * u;
                    let free = s.f_bavail * u;
                    row["total"] = json!(s.f_blocks * u);
                    row["used"] = json!(used);
                    row["free"] = json!(free);
                    if used + free > 0 {
                        row["percent"] = json!(used as f64 * 100. / (used + free) as f64)
                    }
                }
            }
        }
        out.push(row)
    }
    out
}
pub fn query(r: &V) -> Result<V> {
    match r["op"].as_str() {
        Some("volumes") => return Ok(V::Array(volumes())),
        Some("connections") => return Ok(V::Array(connections())),
        _ => (),
    }
    let pid = r["pid"]
        .as_u64()
        .and_then(|n| u32::try_from(n).ok())
        .context("Missing PID")?;
    let start = r["start"].as_u64().context("Missing process start time")?;
    let verify = || linuxproc::check(pid, start).map_err(anyhow::Error::msg);
    verify()?;
    let root = Path::new("/proc").join(pid.to_string());
    if r["op"] == "files" {
        let data = descriptors(&root).context("Cannot inspect this process")?;
        verify()?;
        return Ok(V::Array(data));
    }
    let section = r["section"].as_str();
    let want = |name| section.is_none_or(|s| s == name);
    let cmd = fs::read(root.join("cmdline"))
        .ok()
        .map(|bytes| linuxproc::safe_command(&bytes));
    let mut result =
        json!({"pid":pid,"cwd":link(root.join("cwd")),"exe":link(root.join("exe")),"command":cmd});
    if want("files") {
        match descriptors(&root) {
            Ok(rows) => result["files"] = V::Array(rows),
            Err(e) => result["files_error"] = json!(format!("Cannot inspect files: {e}")),
        }
    }
    if want("memory") {
        let mut memory = json!({});
        for file in ["status", "smaps_rollup"] {
            for l in read(root.join(file)).lines() {
                let Some((key, value)) = l.split_once(':') else {
                    continue;
                };
                if let Some(n) = value
                    .trim()
                    .strip_suffix(" kB")
                    .and_then(|v| v.trim().parse::<u64>().ok())
                {
                    memory[key] = json!(n * 1024);
                }
            }
        }
        for name in ["Private", "Shared"] {
            let (a, b) = (format!("{name}_Clean"), format!("{name}_Dirty"));
            if let (Some(x), Some(y)) = (memory[a].as_u64(), memory[b].as_u64()) {
                memory[name] = json!(x + y)
            }
        }
        result["memory"] = memory;
    }
    if want("threads") {
        let threads: Vec<_> = files(root.join("task"))
            .iter()
            .filter_map(|p| thread(p))
            .collect();
        result["threads"] = V::Array(threads);
    }
    verify()?;
    Ok(result)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn query_sections() {
        let pid = std::process::id();
        let stat = std::fs::read_to_string("/proc/self/stat").unwrap();
        let start = stat
            .rsplit_once(") ")
            .unwrap()
            .1
            .split_whitespace()
            .nth(19)
            .unwrap()
            .parse::<u64>()
            .unwrap();
        for section in ["general", "memory", "files", "threads"] {
            let data =
                query(&json!({"op":"details","pid":pid,"start":start,"section":section})).unwrap();
            for key in ["memory", "files", "threads"] {
                assert_eq!(!data[key].is_null(), section == key);
            }
        }
        assert!(descriptors(Path::new("/proc/self/stat")).is_err());
    }
    #[test]
    fn parse_address() {
        assert_eq!(endpoint("0100007F:0050").as_deref(), Some("127.0.0.1:80"));
        assert_eq!(
            endpoint("00000000000000000000000001000000:01BB").as_deref(),
            Some("[::1]:443")
        );
        assert!(endpoint("00000000:0000").is_none());
    }
}
