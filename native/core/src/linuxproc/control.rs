//! Linux control paths. Signals use pidfds exclusively. Linux applies nice
//! and affinity to individual threads, so revalidate group membership before
//! each thread syscall. No implicitly privileged operations occur here.
use super::procfs::{current, stat_at, Stat};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::time::{Duration, Instant};

type Key = (u32, u64);
fn stale() -> io::Error {
    io::Error::new(
        io::ErrorKind::NotFound,
        "Selected process exited or was replaced",
    )
}
fn invalid(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, msg.to_string())
}
fn missing(err: &io::Error) -> bool {
    err.kind() == io::ErrorKind::NotFound || err.raw_os_error() == Some(libc::ESRCH)
}

fn checked((pid, start): Key) -> io::Result<Stat> {
    if pid == 0 || pid > i32::MAX as u32 {
        return Err(invalid("Invalid PID"));
    }
    let stat = current(pid)?;
    if stat.start != start || stat.dead() {
        return Err(stale());
    }
    Ok(stat)
}
pub fn check(pid: u32, start: u64) -> Result<(), String> {
    checked((pid, start))
        .map(|_| ())
        .map_err(|err| format!("PID {pid}: {err}"))
}

pub(super) fn protected() -> HashSet<u32> {
    let mut pids = HashSet::from([1]);
    let mut pid = std::process::id();
    while pid > 1 && pids.insert(pid) {
        let Ok(s) = current(pid) else { break };
        pid = s.ppid;
    }
    pids
}

struct Target {
    fd: OwnedFd,
    paused_by_us: bool,
}
impl Target {
    fn open(key: Key, protected: &HashSet<u32>) -> io::Result<(Self, Stat)> {
        if protected.contains(&key.0) {
            return Err(invalid("Cannot modify init, Task Manager or its ancestors"));
        }
        // Acquire a stable signal destination before rechecking the sampled
        // start tick. A replacement task cannot inherit this descriptor.
        let raw = unsafe { libc::syscall(libc::SYS_pidfd_open, key.0, 0u32) };
        if raw < 0 {
            return Err(io::Error::last_os_error());
        }
        let fd = unsafe { OwnedFd::from_raw_fd(raw as i32) };
        let status = checked(key)?;
        if status.kernel {
            return Err(invalid("Cannot modify a kernel thread"));
        }
        Ok((
            Self {
                fd,
                paused_by_us: false,
            },
            status,
        ))
    }
    fn signal(&self, signal: i32) -> io::Result<()> {
        let r = unsafe {
            libc::syscall(
                libc::SYS_pidfd_send_signal,
                self.fd.as_raw_fd(),
                signal,
                std::ptr::null::<libc::siginfo_t>(),
                0u32,
            )
        };
        if r < 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(())
        }
    }
    fn resume(&mut self) -> io::Result<()> {
        if self.paused_by_us {
            match self.signal(libc::SIGCONT) {
                Err(e) if !missing(&e) => return Err(e),
                _ => self.paused_by_us = false,
            }
        }
        Ok(())
    }
}
impl Drop for Target {
    fn drop(&mut self) {
        let _ = self.resume();
    }
}

fn tree(root: Key) -> io::Result<Vec<(Key, String)>> {
    checked(root)?;
    let mut children = HashMap::<u32, Vec<(Key, String)>>::new();
    let mut leader = None;
    for entry in std::fs::read_dir("/proc")? {
        let entry = entry?;
        let Ok(pid) = entry.file_name().to_string_lossy().parse::<u32>() else {
            continue;
        };
        let info = match stat_at(entry.path().join("stat")) {
            Err(e) if missing(&e) => continue,
            other => other?,
        };
        if info.dead() {
            continue;
        }
        let key = (pid, info.start);
        if key == root {
            leader = Some((key, info.name));
        } else {
            children
                .entry(info.ppid)
                .or_default()
                .push((key, info.name));
        }
    }
    checked(root)?;
    let mut result = vec![leader.ok_or_else(stale)?];
    let mut seen = HashSet::from([root.0]);
    let mut i = 0;
    while i < result.len() {
        let (pid, start) = result[i].0;
        if let Some(mut next) = children.remove(&pid) {
            next.sort_unstable_by_key(|row| row.0);
            result.extend(
                next.into_iter()
                    .filter(|((child, tick), _)| *tick >= start && seen.insert(*child)),
            );
        }
        i += 1;
    }
    Ok(result)
}

fn threads(pid: u32) -> io::Result<HashSet<u32>> {
    let mut result = HashSet::new();
    for entry in std::fs::read_dir(format!("/proc/{pid}/task"))? {
        let entry = entry?;
        if let Ok(tid) = entry.file_name().to_string_lossy().parse() {
            result.insert(tid);
        }
    }
    Ok(result)
}

fn thread(pid: u32, tid: u32) -> io::Result<Stat> {
    stat_at(format!("/proc/{pid}/task/{tid}/stat"))
}

fn all_stopped(targets: &HashMap<Key, Target>) -> io::Result<bool> {
    for &key in targets.keys() {
        let pid = key.0;
        let leader = match checked(key) {
            Err(e) if missing(&e) => continue,
            result => result?,
        };
        if !leader.stopped() {
            return Ok(false);
        }
        if leader.threads == 1 {
            continue;
        }
        let tids = match threads(pid) {
            Err(e) if missing(&e) => return Ok(false),
            result => result?,
        };
        if tids.len() != leader.threads {
            return Ok(false);
        }
        for &tid in &tids {
            if tid == pid {
                continue;
            }
            let status = match thread(pid, tid) {
                Err(e) if missing(&e) => return Ok(false),
                result => result?,
            };
            if !status.stopped() && !status.dead() {
                return Ok(false);
            }
        }
        match threads(pid) {
            Err(e) if missing(&e) => return Ok(false),
            result => {
                if result? != tids {
                    return Ok(false);
                }
            }
        }
    }
    Ok(true)
}

fn still_child(status: &Stat, targets: &HashMap<Key, Target>) -> io::Result<bool> {
    let Some(&parent) = targets.keys().find(|p| p.0 == status.ppid) else {
        return Ok(false);
    };
    match checked(parent) {
        Ok(_) => Ok(true),
        Err(e) if missing(&e) => Ok(false),
        Err(e) => Err(e),
    }
}

fn stop_tree(
    root: Key,
    protected: &HashSet<u32>,
    pending: &mut HashMap<Key, Target>,
    timeout: Duration,
) -> io::Result<Vec<(Key, String)>> {
    let deadline = Instant::now() + timeout;
    let timeout = || {
        io::Error::new(
            io::ErrorKind::TimedOut,
            "Could not pause the entire tree. No kill signals sent.",
        )
    };
    let mut targets = vec![(root, String::new())];
    loop {
        for &(key, _) in &targets {
            if pending.contains_key(&key) {
                continue;
            }
            if Instant::now() >= deadline {
                return Err(timeout());
            }
            let (mut handle, status) = match Target::open(key, protected) {
                Err(e) if key != root && missing(&e) => continue,
                result => result?,
            };
            if key != root && !still_child(&status, pending)? {
                continue;
            }
            if !status.stopped() {
                match handle.signal(libc::SIGSTOP) {
                    Err(e) if key != root && missing(&e) => continue,
                    result => result?,
                }
                handle.paused_by_us = true;
            }
            pending.insert(key, handle);
        }
        // A stopped leader does not establish that every worker has stopped.
        // Wait for the thread-group barrier before discovering late forks.
        while !all_stopped(pending)? {
            if Instant::now() >= deadline {
                return Err(timeout());
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        targets = tree(root)?;
        if Instant::now() >= deadline {
            return Err(timeout());
        }
        if targets.iter().all(|(key, _)| pending.contains_key(key)) && all_stopped(pending)? {
            return Ok(targets);
        }
    }
}

fn kill_tree(root: Key, protected: &HashSet<u32>) -> io::Result<usize> {
    let mut pending = HashMap::new();
    let mut errors = vec![];
    let mut count = 0;
    match stop_tree(root, protected, &mut pending, Duration::from_millis(1500)) {
        Err(e) => errors.push(e.to_string()),
        Ok(targets) => {
            // Only the final confirmed descendants are killed. Any other
            // paused process is resumed below. A pre-existing stop is kept.
            for (key, _) in targets.into_iter().rev() {
                let target = pending
                    .get_mut(&key)
                    .expect("barrier established all targets");
                match target.signal(libc::SIGKILL) {
                    Ok(()) => {
                        target.paused_by_us = false;
                        count += 1;
                    }
                    Err(e) if missing(&e) => target.paused_by_us = false,
                    Err(e) => errors.push(format!("PID {}: {e}", key.0)),
                }
            }
        }
    }
    for (key, handle) in &mut pending {
        if let Err(e) = handle.resume() {
            errors.push(format!("Could not resume PID {}: {e}", key.0));
        }
    }
    if !errors.is_empty() {
        return Err(io::Error::other(errors.join("\n")));
    }
    Ok(count)
}

// A dynamically sized mask works on systems with CPU IDs above CPU_SETSIZE.
// The Linux kernel returns EINVAL if the buffer cannot hold its CPU bitmap.
fn affinity(tid: u32) -> io::Result<Vec<usize>> {
    let mut words = vec![0usize; 16];
    loop {
        let n = std::mem::size_of_val(words.as_slice());
        let result = unsafe { libc::sched_getaffinity(tid as i32, n, words.as_mut_ptr().cast()) };
        if result == 0 {
            return Ok(words);
        }
        let e = io::Error::last_os_error();
        if e.raw_os_error() != Some(libc::EINVAL) || words.len() >= 16384 {
            return Err(e);
        }
        words.resize(words.len() * 2, 0);
    }
}
fn affinity_ids(words: &[usize]) -> Vec<usize> {
    let mut ids = vec![];
    for (i, &word) in words.iter().enumerate() {
        for bit in 0..usize::BITS as usize {
            if word & (1usize << bit) != 0 {
                ids.push(i * usize::BITS as usize + bit);
            }
        }
    }
    ids
}
fn mask(pid: u32, value: &Value) -> io::Result<Vec<usize>> {
    let cpus = value
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or_else(|| invalid("Select at least one processor"))?;
    let mut words = affinity(pid)?;
    words.fill(0);
    let online = std::fs::read_to_string("/sys/devices/system/cpu/online")?;
    let ranges: Vec<_> = online
        .trim()
        .split(',')
        .filter_map(|s| {
            let (lo, hi) = s.split_once('-').unwrap_or((s, s));
            Some(lo.parse::<usize>().ok()?..=hi.parse::<usize>().ok()?)
        })
        .collect();
    for value in cpus {
        let cpu = value
            .as_u64()
            .and_then(|v| usize::try_from(v).ok())
            .ok_or_else(|| invalid("Invalid processor ID"))?;
        if !ranges.iter().any(|r| r.contains(&cpu)) {
            return Err(invalid("Processor is offline or invalid"));
        }
        let bits = usize::BITS as usize;
        *words
            .get_mut(cpu / bits)
            .ok_or_else(|| invalid("Invalid processor ID"))? |= 1usize << (cpu % bits);
    }
    Ok(words)
}

enum Change {
    Nice(i32),
    Affinity(Vec<usize>),
}
impl Change {
    fn apply(&self, tid: u32) -> io::Result<()> {
        let result = match self {
            Self::Nice(level) => unsafe { libc::setpriority(libc::PRIO_PROCESS, tid, *level) },
            Self::Affinity(words) => unsafe {
                libc::sched_setaffinity(
                    tid as i32,
                    std::mem::size_of_val(words.as_slice()),
                    words.as_ptr().cast(),
                )
            },
        };
        if result < 0 {
            return Err(io::Error::last_os_error());
        }
        if let Self::Affinity(words) = self {
            if affinity(tid)? != *words {
                return Err(io::Error::other("CPU set limited by the operating system"));
            }
        }
        Ok(())
    }
}

fn adjust_threads(key: Key, change: Change) -> io::Result<usize> {
    let pid = key.0;
    let mut seen = HashSet::new();
    let mut errors = vec![];
    for _ in 0..5 {
        checked(key)?;
        let tasks = threads(pid)?;
        if tasks.is_subset(&seen) {
            break;
        }
        for tid in tasks {
            if seen.contains(&tid) {
                continue;
            }
            checked(key)?;
            // Confirm this TID still belongs to the selected task immediately
            // before changing it. Linux has no pidfd variant of these calls.
            match thread(pid, tid).and_then(|_| change.apply(tid)) {
                Err(e) if missing(&e) => continue,
                Err(e) => errors.push(format!("Thread {tid}: {e}")),
                Ok(()) => (),
            }
            seen.insert(tid);
        }
    }
    checked(key)?;
    if !threads(pid)?.is_subset(&seen) {
        errors.push("New threads appeared. Refresh and try again.".into())
    }
    if !errors.is_empty() {
        return Err(io::Error::other(errors.join("\n")));
    }
    Ok(seen.len())
}

fn run(key: Key, op: &str, value: &Value) -> io::Result<Value> {
    match op {
        "tree" => {
            return Ok(Value::Array(
                tree(key)?
                    .into_iter()
                    .map(|((pid, start), name)| json!({"pid":pid,"start":start,"name":name}))
                    .collect(),
            ))
        }
        "get_affinity" => {
            checked(key)?;
            let ids = affinity_ids(&affinity(key.0)?);
            checked(key)?;
            return Ok(json!(ids));
        }
        "kill_tree" => return kill_tree(key, &protected()).map(|count| json!({"count":count})),
        _ => (),
    }
    let (handle, _) = Target::open(key, &protected())?;
    let count = match op {
        "nice" => {
            let level = value
                .as_i64()
                .filter(|n| (-20..=19).contains(n))
                .ok_or_else(|| invalid("Nice level must be between -20 and 19"))?;
            adjust_threads(key, Change::Nice(level as i32))?
        }
        "affinity" => adjust_threads(key, Change::Affinity(mask(key.0, value)?))?,
        command => {
            let signal = match command {
                "terminate" => libc::SIGTERM,
                "kill" => libc::SIGKILL,
                "suspend" => libc::SIGSTOP,
                "resume" => libc::SIGCONT,
                _ => return Err(invalid("Unknown process action.")),
            };
            handle.signal(signal)?;
            1
        }
    };
    Ok(json!({"count":count}))
}

pub fn action(req: &Value) -> Result<Value, String> {
    let pid = req["pid"]
        .as_u64()
        .and_then(|p| u32::try_from(p).ok())
        .filter(|p| *p > 0 && *p <= i32::MAX as u32)
        .ok_or("Invalid PID")?;
    let start = req["start"].as_u64().ok_or("Missing process start tick")?;
    let op = req["op"].as_str().ok_or("Missing operation")?;
    run((pid, start), op, &req["value"]).map_err(|e| format!("PID {pid}: {e}"))
}

#[cfg(test)]
mod tests {
    use super::super::tests::family;
    use super::*;

    #[test]
    fn failed_tree_preflight_only_resumes_its_own_stops() {
        let (leader, child) = family();
        let mut exclude = protected();
        exclude.insert(child);
        assert!(kill_tree(leader.key, &exclude).is_err());
        leader.wait_for(|s| !s.stopped());
        let req = |op: &str| json!({"pid":leader.key.0,"start":leader.key.1,"op":op});
        action(&req("suspend")).unwrap();
        leader.wait_for(Stat::stopped);
        assert!(kill_tree(leader.key, &exclude).is_err());
        assert!(current(leader.key.0).unwrap().stopped());
        action(&req("resume")).unwrap();
        action(&req("kill_tree")).unwrap();
    }
}
