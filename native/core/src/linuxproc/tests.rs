//! Mutation tests target only direct, disposable child processes. No elevated
//! permissions, desktop applications or external network endpoints are used.
use super::*;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream, UdpSocket};
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::fs::MetadataExt;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

#[test]
fn odd_process_names_and_fields() {
    let s = parse_stat(
        b"99 (ab) (\nc)) S 88 66 44 0 0 2097152 6 0 4 0 33 55 0 0 21 1 4 0 1111111 131072 1024",
    )
    .unwrap();
    assert_eq!(s.name, "ab) ( c)");
    assert_eq!((s.ppid, s.session, s.kernel, s.faults), (88, 44, true, 10));
    assert_eq!(
        (s.ticks, s.threads, s.start, s.vms),
        (88, 4, 1111111, 131072)
    );
    assert!(parse_stat(b"99 (invalid)").is_none());
    assert_eq!(rate(Some(2), Some(3), 1.), None);
    assert_eq!(rate(Some(3), Some(3), 1.), Some(0.));
    assert_eq!(rate(Some(6), Some(3), 2.), Some(1.5));
}

#[test]
fn command_is_redacted_before_snapshot() {
    for raw in [
        &b"demo\0--password=private\0"[..],
        b"demo\0--api-key\0private\0",
        b"/usr/bin/bash\0-lc\0echo private\0",
        b"python3\0-c\0print('private')\0",
        b"fetch\0https://user:private@example.org\0",
        b"fetch\0https://example.org/?id=private\0",
        b"demo\0sk-private01234567890\0",
        b"demo\0Authorization: Bearer private\0",
    ] {
        assert!(!safe_command(raw).contains("private"))
    }
    assert_eq!(
        safe_command(b"demo\0--token\0abc\0--size\x0012\0"),
        "demo --token '[hidden]' --size 12"
    );
    assert!(!safe_command(b"demo\0\x1b[2J\0").contains('\x1b'));
}

#[test]
fn actual_processes_have_stable_samples() {
    let mut sampler = Processes::new();
    let p = std::process::id();
    let find = |rows: Vec<Value>| rows.into_iter().find(|r| r["pid"] == p).unwrap();
    let first = find(sampler.sample().0);
    let second = find(sampler.sample().0);
    assert!(first["cpu"].is_null() && first["read_rate"].is_null());
    assert_eq!(first["start"], current(p).unwrap().start);
    assert_eq!(first["start"], second["start"]);
    assert!(second["cpu"]
        .as_f64()
        .is_some_and(|c| (0.0..=100.).contains(&c)));
    assert_eq!(second["uid"], unsafe { libc::geteuid() });
    assert_eq!(second["ppid"], unsafe { libc::getppid() });
    assert_eq!(second["protected"], true);
    assert_eq!(second["kernel"], false);
    assert!(second["threads"].as_u64().unwrap() >= 1 && second["fds"].as_u64().unwrap() >= 1);
    assert!(second["rss"].as_u64().unwrap() > 0);
}

pub(super) struct Disposable {
    child: Child,
    pub key: (u32, u64),
}
impl Drop for Disposable {
    fn drop(&mut self) {
        if self.child.try_wait().ok().flatten().is_none() {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}
impl Disposable {
    fn request(&self, op: &str, value: Value) -> Result<Value, String> {
        action(&json!({"op":op,"pid":self.key.0,"start":self.key.1,"value":value}))
    }
    pub fn spawn(mut cmd: Command) -> Self {
        let child = cmd
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        let pid = child.id();
        Self {
            child,
            key: (pid, current(pid).unwrap().start),
        }
    }
    pub fn wait_for(&self, test: impl Fn(&Stat) -> bool) {
        let end = Instant::now() + Duration::from_secs(3);
        while Instant::now() < end {
            if current(self.key.0).as_ref().is_ok_and(&test) {
                return;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        panic!("Expected child state was not reached")
    }
    pub fn sleep() -> Self {
        let mut cmd = Command::new("sleep");
        cmd.arg("15");
        Self::spawn(cmd)
    }
}

#[test]
fn rejects_invalid_and_reused_identities() {
    let p = Disposable::sleep();
    assert!(action(&json!({"op":"suspend","pid":0,"start":0})).is_err());
    for op in ["get_affinity", "tree", "kill_tree", "suspend"] {
        assert!(action(&json!({"op":op,"pid":p.key.0,"start":p.key.1+1})).is_err());
    }
    assert!(check(p.key.0, p.key.1).is_ok());
    assert!(p.request("nice", json!(20)).is_err());
    assert!(p.request("affinity", json!([])).is_err());
    assert!(!current(p.key.0).unwrap().stopped());
    for id in [1, std::process::id(), unsafe { libc::getppid() as u32 }] {
        assert!(control::protected().contains(&id));
    }
}

#[test]
fn signal_disposable_process() {
    let mut p = Disposable::sleep();
    p.request("suspend", Value::Null).unwrap();
    p.wait_for(Stat::stopped);
    p.request("resume", Value::Null).unwrap();
    p.wait_for(|s| !s.stopped());
    p.request("terminate", Value::Null).unwrap();
    assert_eq!(p.child.wait().unwrap().signal(), Some(libc::SIGTERM));
    assert!(check(p.key.0, p.key.1).is_err());
}

#[test]
fn thread_fixture() {
    if std::env::var_os("CTM_NATIVE_TEST_WORKER").is_some() {
        std::thread::sleep(Duration::from_secs(15));
    }
}

#[test]
fn updates_priority_and_affinity_on_every_thread() {
    let mut cmd = Command::new(std::env::current_exe().unwrap());
    cmd.args(["--exact", "linuxproc::tests::thread_fixture"])
        .env("CTM_NATIVE_TEST_WORKER", "yes");
    let p = Disposable::spawn(cmd);
    p.wait_for(|s| s.threads > 1 && s.state == b'S');
    let cpus = p.request("get_affinity", Value::Null).unwrap();
    let one = json!([cpus[0]]);
    let nice = (current(p.key.0).unwrap().nice + 1).min(19);
    p.request("nice", json!(nice)).unwrap();
    p.request("affinity", one.clone()).unwrap();
    let mut threads = 0;
    for entry in std::fs::read_dir(format!("/proc/{}/task", p.key.0)).unwrap() {
        let e = entry.unwrap();
        let stat = stat_at(e.path().join("stat")).unwrap();
        let tid = e.file_name().to_string_lossy().parse::<u32>().unwrap();
        assert_eq!(stat.nice, nice);
        assert_eq!(
            action(&json!({"op":"get_affinity","pid":tid,"start":stat.start})).unwrap(),
            one
        );
        threads += 1;
    }
    assert!(threads >= 2);
}

pub(super) fn family() -> (Disposable, u32) {
    let mut cmd = Command::new("sh");
    cmd.args(["-c", "sleep 15 & wait"]);
    let leader = Disposable::spawn(cmd);
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        let tree = leader.request("tree", Value::Null).unwrap();
        if let Some(child) = tree.get(1) {
            assert_eq!(tree[0]["pid"], leader.key.0);
            return (leader, child["pid"].as_u64().unwrap() as u32);
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    panic!("Expected child was not created")
}

#[test]
fn tree_kill_confirms_both_identities() {
    let (mut leader, child) = family();
    let start = current(child).unwrap().start;
    let result = leader.request("kill_tree", Value::Null).unwrap();
    assert_eq!(result["count"], 2);
    assert_eq!(leader.child.wait().unwrap().signal(), Some(libc::SIGKILL));
    let deadline = Instant::now() + Duration::from_secs(2);
    while check(child, start).is_ok() {
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn inode(fd: RawFd) -> u64 {
    std::fs::metadata(format!("/proc/self/fd/{fd}"))
        .unwrap()
        .ino()
}
fn socket(rows: &[Value], fd: RawFd) -> &Value {
    let ino = inode(fd);
    rows.iter()
        .find(|r| r["key"][2] == ino)
        .expect("owned socket missing from Linux diagnostics")
}
fn transfer(host: &str) {
    let listener = match TcpListener::bind((host, 0)) {
        Err(_) if host == "::1" => return,
        result => result.unwrap(),
    };
    let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    let (mut server, _) = listener.accept().unwrap();
    let udp = UdpSocket::bind((host, 0)).unwrap();
    let mut s = Processes::new();
    let (_, rows, _) = s.sample();
    let r = socket(&rows, client.as_raw_fd());
    assert_eq!(r["local"], true);
    assert!(r["tx"].is_null());
    assert_eq!(socket(&rows, listener.as_raw_fd())["listening"], true);
    let sent = r["sent"].as_u64().unwrap();
    let received = socket(&rows, server.as_raw_fd())["received"]
        .as_u64()
        .unwrap();
    let data = [5; 32768];
    client.write_all(&data).unwrap();
    let mut read = [0; 32768];
    server.read_exact(&mut read).unwrap();
    assert_eq!(read, data);
    let (_, rows, _) = s.sample();
    let tx = socket(&rows, client.as_raw_fd());
    let rx = socket(&rows, server.as_raw_fd());
    assert_eq!(tx["sent"].as_u64().unwrap() - sent, 32768);
    assert_eq!(rx["received"].as_u64().unwrap() - received, 32768);
    assert!(tx["tx"].as_f64().unwrap() > 0. && rx["rx"].as_f64().unwrap() > 0.);
    assert_eq!(tx["owners"][0][0], std::process::id());
    assert!(tx.get("address").is_none() && tx.get("port").is_none());
    let row = socket(&rows, udp.as_raw_fd());
    assert_eq!(row["protocol"], "UDP");
    assert!(row["tx"].is_null() && row["rx"].is_null());
}
#[test]
fn ipv4_loopback() {
    transfer("127.0.0.1")
}
#[test]
fn ipv6_loopback() {
    transfer("::1")
}

#[test]
fn shared_descriptor_is_counted_once_per_process() {
    let udp = UdpSocket::bind("127.0.0.1:0").unwrap();
    let fd = udp.as_raw_fd();
    let _duplicate = udp.try_clone().unwrap();
    let mut cmd = Command::new("sleep");
    cmd.arg("15");
    // Pass only this socket to the test's own child, after fork.
    unsafe {
        cmd.pre_exec(move || {
            if libc::fcntl(fd, libc::F_SETFD, 0) < 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let mut monitor = Processes::new();
    assert_eq!(
        socket(&monitor.sample().1, fd)["owners"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let child = Disposable::spawn(cmd);
    let (_, rows, _) = monitor.sample();
    let owners = socket(&rows, fd)["owners"].as_array().unwrap();
    assert_eq!(owners.len(), 2);
    assert!(owners
        .iter()
        .any(|o| o[0] == child.key.0 && o[1] == child.key.1));
    drop(child);
    assert_eq!(
        socket(&monitor.sample().1, fd)["owners"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}
