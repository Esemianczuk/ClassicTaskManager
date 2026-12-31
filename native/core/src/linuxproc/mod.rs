//! Linux process and socket sampling plus one-shot, identity-checked controls.
//! The sampler never opens a process's data files. Everything is obtained
//! from procfs metadata and the kernel's socket diagnostics interface.
mod control;
mod net;
mod procfs;

use procfs::*;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

pub use control::{action, check};
pub use procfs::safe_command;

struct Point {
    sampled: Instant,
    ticks: u64,
    read: Option<u64>,
    written: Option<u64>,
}

fn rate(current: Option<u64>, previous: Option<u64>, elapsed: f64) -> Option<f64> {
    let inc = current?.checked_sub(previous?)?;
    (elapsed > 0.).then(|| inc as f64 / elapsed)
}

pub struct Processes {
    ticks_sec: f64,
    boot: Option<u64>,
    previous: HashMap<(u32, u64), Point>,
    sockets: net::Sockets,
    workers: Vec<Worker>,
}

impl Default for Processes {
    fn default() -> Self {
        Self::new()
    }
}

impl Processes {
    pub fn new() -> Self {
        // SAFETY: these sysconf keys have no pointer arguments.
        let ticks_sec = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
        assert!(ticks_sec > 0, "Cannot determine kernel clock tick rate");
        let boot = std::fs::read_to_string("/proc/stat").ok().and_then(|s| {
            s.lines()
                .find_map(|l| l.strip_prefix("btime ")?.parse().ok())
        });
        Self {
            ticks_sec: ticks_sec as f64,
            boot,
            previous: HashMap::new(),
            sockets: net::Sockets::default(),
            workers: (0..worker_count()).map(|_| Worker::new()).collect(),
        }
    }

    /// Canonical process records, individual sockets and coverage warnings.
    /// An unavailable measurement is different from a measured zero.
    pub fn sample(&mut self) -> (Vec<Value>, Vec<Value>, String) {
        let mut sockets = self.sockets.capture();
        let mut rows = Vec::with_capacity(self.previous.len() + 32);
        let mut points = HashMap::with_capacity(rows.capacity());
        let protected = control::protected();
        let entries = match std::fs::read_dir("/proc") {
            Ok(entries) => entries,
            Err(_) => {
                self.previous.clear();
                let (unattributed, _) = sockets.finish();
                return (rows, unattributed, "Cannot read the process table.".into());
            }
        };
        // CPU percentages use all online CPUs, independent of our own CPU mask.
        let capacity = unsafe { libc::sysconf(libc::_SC_NPROCESSORS_ONLN) } as f64;
        let paths: Vec<_> = entries
            .flatten()
            .filter_map(|entry| {
                let pid = entry.file_name().to_string_lossy().parse::<u32>().ok()?;
                Some((pid, entry.path()))
            })
            .collect();
        // A shared budget applies to all workers. Tasks with a large number
        // of descriptors need not block smaller ones queued after them.
        let scan = Scan {
            paths: &paths,
            next: AtomicUsize::new(0),
            sockets: &sockets,
            protected: &protected,
            previous: &self.previous,
            capacity,
            boot: self.boot,
            ticks_sec: self.ticks_sec,
        };
        let count = self.workers.len().min((paths.len() / 128).max(1));
        let workers = &mut self.workers[..count];
        std::thread::scope(|scope| {
            let (caller, others) = workers.split_first_mut().unwrap();
            for worker in others {
                // If the host has hit its thread limit, the caller will
                // drain the remaining queue on its own.
                let _ = std::thread::Builder::new()
                    .name("ctm-proc".to_owned())
                    .spawn_scoped(scope, || worker.collect(&scan));
            }
            caller.collect(&scan);
        });
        let mut merged = Vec::with_capacity(paths.len());
        for worker in workers {
            merged.append(&mut worker.records);
            sockets.merge(std::mem::take(&mut worker.owners));
        }
        merged.sort_unstable_by_key(|record| record.0);
        for (_, key, point, row) in merged {
            points.insert(key, point);
            rows.push(row);
        }
        self.previous = points;
        let (sockets, coverage) = sockets.finish();
        (rows, sockets, coverage)
    }
}

fn worker_count() -> usize {
    // Beyond six workers, extra scheduler and allocator work bought little
    // additional latency reduction. Keep small machines mostly serial.
    match std::thread::available_parallelism().map_or(1, usize::from) {
        0..=3 => 1,
        4..=7 => 2,
        8..=23 => 4,
        _ => 6,
    }
}

struct Scan<'a> {
    paths: &'a [(u32, std::path::PathBuf)],
    next: AtomicUsize,
    sockets: &'a net::Capture,
    protected: &'a HashSet<u32>,
    previous: &'a HashMap<(u32, u64), Point>,
    capacity: f64,
    ticks_sec: f64,
    boot: Option<u64>,
}
struct Worker {
    scratch: Scratch,
    users: HashMap<u32, String>,
    records: Vec<(usize, (u32, u64), Point, Value)>,
    owners: net::Owners,
}

impl Worker {
    fn new() -> Self {
        Self {
            scratch: Scratch::new(),
            users: HashMap::new(),
            records: vec![],
            owners: net::Owners::default(),
        }
    }
    fn collect(&mut self, scan: &Scan<'_>) {
        loop {
            let index = scan.next.fetch_add(1, Ordering::Relaxed);
            let Some((pid, path)) = scan.paths.get(index) else {
                break;
            };
            let pid = *pid;
            let Ok(dir) = TaskDir::open(path.as_path()) else {
                continue;
            };
            let Ok(stat) = dir.stat(&mut self.scratch.buf) else {
                continue;
            };
            let sampled = Instant::now();
            let info = dir.details(&mut self.scratch, stat.kernel || stat.dead());
            let mut fds = None;
            if !stat.kernel && !stat.dead() {
                fds = self
                    .owners
                    .observe(scan.sockets, &dir, pid, stat.start, &mut self.scratch);
            } else if !stat.kernel {
                fds = dir.fd_count();
            }
            let key = (pid, stat.start);
            let old = scan.previous.get(&key);
            let elapsed = old.map_or(0., |p| sampled.duration_since(p.sampled).as_secs_f64());
            let cpu = rate(Some(stat.ticks), old.map(|p| p.ticks), elapsed)
                .filter(|_| scan.capacity > 0.)
                .map(|t| (100. * t / scan.ticks_sec / scan.capacity).min(100.));
            let read_rate = rate(info.read, old.and_then(|p| p.read), elapsed);
            let write_rate = rate(info.write, old.and_then(|p| p.written), elapsed);
            let point = Point {
                sampled,
                ticks: stat.ticks,
                read: info.read,
                written: info.write,
            };
            let user = info.uid.map(|uid| {
                self.users
                    .entry(uid)
                    .or_insert_with(|| username(uid))
                    .as_str()
            });
            let name = display_name(&stat.name, info.exe.as_deref());
            self.records.push((index,key,point,json!({
                "pid":pid, "ppid":stat.ppid, "start":stat.start, "name":name,
                "user":user, "uid":info.uid, "state":(stat.state as char).to_string(),
                "status":stat.status(), "kernel":stat.kernel, "protected":stat.kernel||scan.protected.contains(&pid), "cpu":cpu,
                "time":stat.ticks as f64 / scan.ticks_sec, "rss":info.rss, "vms":stat.vms,
                "shared":info.shared, "peak":info.peak, "threads":stat.threads,
                "nice":stat.nice, "priority":stat.priority,
                "read":info.read, "write":info.write, "read_rate":read_rate, "write_rate":write_rate,
                "command":info.command, "exe":info.exe, "fds":fds, "faults":stat.faults,
                "started":scan.boot.map(|b| b as f64 + stat.start as f64 / scan.ticks_sec),
                "session":stat.session,
            })));
        }
        if self.users.len() > 4096 {
            self.users.clear();
        }
    }
}

#[cfg(test)]
mod tests;
