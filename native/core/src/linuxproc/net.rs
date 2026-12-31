//! Linux SOCK_DIAG and procfs descriptor ownership.
//!
//! Endpoints stay within a single diagnostic message. Never sample packet
//! payloads, execute network requests, or infer UDP rates from adapter bytes.
use super::procfs::{Scratch, TaskDir};
use super::rate;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

const MAX_ROWS: usize = 65_536;
const MAX_DESCRIPTORS: usize = 131_072;
const TIME_BUDGET: Duration = Duration::from_millis(250);
const INET_DIAG_INFO: u16 = 2;
const SOCK_DIAG_BY_FAMILY: u16 = 20;
const TCP_LISTEN: u8 = 10;
const TCP_TIME_WAIT: u8 = 6;
const IPV4: u8 = libc::AF_INET as u8;
const IPV6: u8 = libc::AF_INET6 as u8;
const TCP: u8 = libc::IPPROTO_TCP as u8;
const UDP: u8 = libc::IPPROTO_UDP as u8;

fn word(buf: &[u8]) -> u16 {
    u16::from_ne_bytes([buf[0], buf[1]])
}
fn dword(buf: &[u8]) -> u32 {
    u32::from_ne_bytes(buf[..4].try_into().unwrap())
}
fn counter(buf: &[u8], i: usize) -> Option<u64> {
    Some(u64::from_ne_bytes(buf.get(i..i + 8)?.try_into().ok()?))
}
fn bad_data() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "Invalid or interrupted kernel dump",
    )
}

fn dump(
    protocol: i32,
    op: u16,
    reply: u16,
    args: &[u8],
    buf: &mut [u8],
    mut accept: impl FnMut(&[u8]) -> bool,
) -> io::Result<()> {
    // A new, private socket per dump isolates interrupted multipart messages.
    let raw = unsafe {
        libc::socket(
            libc::AF_NETLINK,
            libc::SOCK_RAW | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK,
            protocol,
        )
    };
    if raw < 0 {
        return Err(io::Error::last_os_error());
    }
    let fd = unsafe { OwnedFd::from_raw_fd(raw) };
    let mut endpoint: libc::sockaddr_nl = unsafe { std::mem::zeroed() };
    endpoint.nl_family = libc::AF_NETLINK as _;
    let size = std::mem::size_of_val(&endpoint) as libc::socklen_t;
    let mut req = Vec::with_capacity(16 + args.len());
    req.extend_from_slice(&((16 + args.len()) as u32).to_ne_bytes());
    req.extend_from_slice(&op.to_ne_bytes());
    req.extend_from_slice(&((libc::NLM_F_REQUEST | libc::NLM_F_DUMP) as u16).to_ne_bytes());
    req.extend_from_slice(&1u32.to_ne_bytes());
    req.extend_from_slice(&0u32.to_ne_bytes());
    req.extend_from_slice(args);
    let deadline = Instant::now() + TIME_BUDGET;
    // SAFETY: all socket pointers are backed by initialized, sized storage.
    let rc = unsafe {
        libc::sendto(
            fd.as_raw_fd(),
            req.as_ptr().cast(),
            req.len(),
            0,
            (&endpoint as *const libc::sockaddr_nl).cast(),
            size,
        )
    };
    if rc < 0 {
        return Err(io::Error::last_os_error());
    }
    loop {
        if Instant::now() >= deadline {
            return Err(io::ErrorKind::TimedOut.into());
        }
        let mut len = size;
        let n = unsafe {
            libc::recvfrom(
                fd.as_raw_fd(),
                buf.as_mut_ptr().cast(),
                buf.len(),
                libc::MSG_TRUNC,
                (&mut endpoint as *mut libc::sockaddr_nl).cast(),
                &mut len,
            )
        };
        if n < 0 {
            let e = io::Error::last_os_error();
            match e.kind() {
                io::ErrorKind::Interrupted => continue,
                io::ErrorKind::WouldBlock => {
                    let mut watch = libc::pollfd {
                        fd: fd.as_raw_fd(),
                        events: libc::POLLIN,
                        revents: 0,
                    };
                    unsafe {
                        libc::poll(&mut watch, 1, 20);
                    }
                    continue;
                }
                _ => return Err(e),
            }
        }
        if len != size || n == 0 || n as usize > buf.len() {
            return Err(bad_data());
        }
        if endpoint.nl_pid != 0 {
            continue;
        }
        let mut parts = &buf[..n as usize];
        while parts.len() >= 16 {
            let bytes = dword(parts) as usize;
            let kind = word(&parts[4..]);
            let flags = word(&parts[6..]);
            let seq = dword(&parts[8..]);
            let payload = parts.get(16..bytes).ok_or_else(bad_data)?;
            parts = parts.get((bytes + 3) & !3..).unwrap_or_default();
            if seq != 1 {
                continue;
            }
            if flags & libc::NLM_F_DUMP_INTR as u16 != 0 || kind == libc::NLMSG_OVERRUN as u16 {
                return Err(bad_data());
            }
            if kind == libc::NLMSG_DONE as u16 || kind == libc::NLMSG_ERROR as u16 {
                if payload.len() >= 4 && dword(payload) != 0 {
                    return Err(bad_data());
                }
                if kind == libc::NLMSG_DONE as u16 {
                    return Ok(());
                }
            } else if kind == reply && !accept(payload) {
                return Ok(());
            }
        }
        if !parts.is_empty() {
            return Err(bad_data());
        }
    }
}

fn attributes(mut buf: &[u8]) -> impl Iterator<Item = (u16, &[u8])> {
    std::iter::from_fn(move || {
        if buf.len() < 4 {
            return None;
        }
        let len = word(buf) as usize;
        let kind = word(&buf[2..]);
        let value = buf.get(4..len)?;
        buf = buf.get((len + 3) & !3..).unwrap_or_default();
        Some((kind, value))
    })
}
fn address(bytes: &[u8]) -> Option<IpAddr> {
    match bytes.len() {
        4 => Some(IpAddr::V4(Ipv4Addr::from(<[u8; 4]>::try_from(bytes).ok()?))),
        16 => {
            let v6 = Ipv6Addr::from(<[u8; 16]>::try_from(bytes).ok()?);
            Some(
                v6.to_ipv4_mapped()
                    .map(IpAddr::V4)
                    .unwrap_or(IpAddr::V6(v6)),
            )
        }
        _ => None,
    }
}
fn locals(buf: &mut [u8]) -> io::Result<HashSet<IpAddr>> {
    let mut result = HashSet::new();
    dump(
        libc::NETLINK_ROUTE,
        libc::RTM_GETADDR,
        libc::RTM_NEWADDR,
        &[0; 8],
        buf,
        |msg| {
            if msg.len() >= 8 && matches!(msg[0], IPV4 | IPV6) {
                let mut selected = None;
                for (kind, value) in attributes(&msg[8..]) {
                    if kind == libc::IFA_LOCAL {
                        selected = address(value);
                        break;
                    }
                    if kind == libc::IFA_ADDRESS {
                        selected = address(value)
                    }
                }
                if let Some(ip) = selected.filter(|ip| !ip.is_unspecified()) {
                    result.insert(ip);
                }
            }
            true
        },
    )?;
    Ok(result)
}

#[derive(Copy, Clone, Eq, PartialEq, Hash)]
struct Key {
    family: u8,
    protocol: u8,
    inode: u32,
    cookie: u64,
}
struct Counters {
    sampled: Instant,
    received: Option<u64>,
    sent: Option<u64>,
}
struct Socket {
    key: Key,
    listening: bool,
    local: bool,
    sent: Option<u64>,
    received: Option<u64>,
    tx: Option<f64>,
    rx: Option<f64>,
    owners: Vec<(u32, u64)>,
}

impl Socket {
    fn decode(msg: &[u8], protocol: u8, locals: &HashSet<IpAddr>) -> Option<Self> {
        // UAPI: inet_diag_msg is 72 bytes. The socket ID's two cookie
        // words are native-endian; IP addresses are in network order.
        if msg.len() < 72 {
            return None;
        }
        let family = msg[0];
        let width = match family {
            IPV4 => 4,
            IPV6 => 16,
            _ => return None,
        };
        let inode = dword(&msg[68..]);
        if inode == 0 || (protocol == TCP && msg[1] == TCP_TIME_WAIT) {
            return None;
        }
        let cookie = (u64::from(dword(&msg[48..])) << 32) | u64::from(dword(&msg[44..]));
        let src = address(&msg[8..8 + width])?;
        let dst = address(&msg[24..24 + width])?;
        let local = src.is_loopback()
            || dst.is_loopback()
            || locals.contains(&dst)
            || (src == dst && !src.is_unspecified());
        let listening = protocol == TCP && msg[1] == TCP_LISTEN;
        // UAPI tcp_info grew over time. A shorter result leaves individual
        // counters unavailable instead of treating missing fields as zeros.
        let info = if protocol == TCP && !listening {
            attributes(&msg[72..])
                .find(|x| x.0 == INET_DIAG_INFO)
                .map(|x| x.1)
        } else {
            None
        };
        Some(Self {
            key: Key {
                family,
                protocol,
                inode,
                cookie,
            },
            listening,
            local,
            received: info.and_then(|v| counter(v, 128)), // tcpi_bytes_received
            sent: info.and_then(|v| counter(v, 200)),     // tcpi_bytes_sent
            tx: None,
            rx: None,
            owners: Vec::new(),
        })
    }

    fn measure(
        &mut self,
        now: Instant,
        previous: &HashMap<Key, Counters>,
        current: &mut HashMap<Key, Counters>,
    ) {
        if self.listening || self.key.protocol != TCP || matches!(self.key.cookie, 0 | u64::MAX) {
            return;
        }
        if let Some(old) = previous.get(&self.key) {
            let dt = now.duration_since(old.sampled).as_secs_f64();
            self.rx = rate(self.received, old.received, dt);
            self.tx = rate(self.sent, old.sent, dt);
        }
        current.insert(
            self.key,
            Counters {
                sampled: now,
                received: self.received,
                sent: self.sent,
            },
        );
    }

    fn json(mut self) -> Value {
        self.owners.sort_unstable();
        self.owners.dedup();
        let protocol = if self.key.protocol == TCP {
            "TCP"
        } else {
            "UDP"
        };
        json!({
            "key":[self.key.family,protocol,self.key.inode,self.key.cookie],
            "protocol":protocol, "listening":self.listening, "local":self.local,
            "received":self.received,"sent":self.sent,"tx":self.tx,"rx":self.rx,
            "owners":self.owners,
        })
    }
}

#[derive(Default)]
pub(super) struct Sockets {
    previous: HashMap<Key, Counters>,
    buffer: Vec<u8>,
}

impl Sockets {
    pub fn capture(&mut self) -> Capture {
        let mut notes = vec![];
        self.buffer.resize(262144, 0);
        let ips = locals(&mut self.buffer).unwrap_or_else(|_| {
            notes.push("Local address detection is limited.");
            HashSet::new()
        });
        let mut rows: Vec<Socket> = vec![];
        let mut identities = HashSet::new();
        let mut current = HashMap::new();
        let mut unavailable = false;
        let mut by_inode = HashMap::new();
        for protocol in [TCP, UDP] {
            for family in [IPV4, IPV6] {
                // struct inet_diag_req_v2, all states except detached time wait.
                let mut req = [0_u8; 56];
                req[0] = family;
                req[1] = protocol;
                let mut states = u32::MAX;
                if protocol == TCP {
                    req[2] = 1 << (INET_DIAG_INFO - 1);
                    states &= !(1 << TCP_TIME_WAIT);
                }
                req[4..8].copy_from_slice(&states.to_ne_bytes());
                req[48..56].fill(255);
                let now = Instant::now();
                let result = dump(
                    libc::NETLINK_SOCK_DIAG,
                    SOCK_DIAG_BY_FAMILY,
                    SOCK_DIAG_BY_FAMILY,
                    &req,
                    &mut self.buffer,
                    |data| {
                        if rows.len() >= MAX_ROWS {
                            return false;
                        }
                        if let Some(mut row) = Socket::decode(data, protocol, &ips) {
                            if identities.insert(row.key) {
                                row.measure(now, &self.previous, &mut current);
                                // An inode collision cannot be safely resolved using
                                // only the descriptor symlink. Keep both unattributed.
                                by_inode
                                    .entry(row.key.inode)
                                    .and_modify(|i| *i = usize::MAX)
                                    .or_insert(rows.len());
                                rows.push(row);
                            }
                        }
                        true
                    },
                );
                if result.is_err() {
                    unavailable = true
                }
            }
        }
        self.previous = current;
        if unavailable {
            notes.push(if rows.is_empty() {
                "Linux socket diagnostics unavailable."
            } else {
                "Some socket counters unavailable."
            });
        }
        if rows.len() >= MAX_ROWS {
            notes.push("Socket list reached its limit.")
        }
        Capture {
            rows,
            by_inode,
            deadline: Instant::now() + TIME_BUDGET,
            notes,
            visited: AtomicUsize::new(0),
            restricted: false,
        }
    }
}

pub(super) struct Capture {
    rows: Vec<Socket>,
    by_inode: HashMap<u32, usize>,
    deadline: Instant,
    notes: Vec<&'static str>,
    visited: AtomicUsize,
    restricted: bool,
}

#[derive(Default)]
pub(super) struct Owners {
    restricted: bool,
    matches: Vec<usize>,
    verified: Vec<(usize, u32, u64)>,
}

impl Owners {
    pub fn observe(
        &mut self,
        scan: &Capture,
        dir: &TaskDir,
        pid: u32,
        start: u64,
        tmp: &mut Scratch,
    ) -> Option<u64> {
        let fd = match dir.fd_dir() {
            Ok(fd) => fd,
            Err(e) => {
                self.restricted |= e.kind() == io::ErrorKind::PermissionDenied;
                return dir.fd_count();
            }
        };
        self.matches.clear();
        let count = match self.descriptors(scan, &fd, &mut tmp.fd_buf) {
            Ok(n) => Some(n),
            Err(e) => {
                self.restricted |= e.kind() == io::ErrorKind::PermissionDenied;
                dir.fd_count()
            }
        };
        if !self.matches.is_empty()
            && dir
                .stat(&mut tmp.buf)
                .is_ok_and(|s| s.start == start && !s.dead())
        {
            for &index in &self.matches {
                self.verified.push((index, pid, start));
            }
        }
        count
    }

    fn descriptors(&mut self, scan: &Capture, fd: &File, buf: &mut [u8]) -> io::Result<u64> {
        let mut count = 0;
        let mut link = [0u8; 40];
        // Bulk directory reads avoid allocating a Path for every open file.
        // Linux getdents64: reclen:u16 at byte 16, type:u8 at 18, name at 19.
        // readlinkat never opens or dereferences the files held by the task.
        loop {
            if scan.visited.load(Ordering::Relaxed) >= MAX_DESCRIPTORS
                || Instant::now() >= scan.deadline
            {
                scan.visited.store(MAX_DESCRIPTORS, Ordering::Relaxed);
                return Err(io::ErrorKind::TimedOut.into());
            }
            let n = unsafe {
                libc::syscall(
                    libc::SYS_getdents64,
                    fd.as_raw_fd(),
                    buf.as_mut_ptr(),
                    buf.len(),
                )
            };
            if n < 0 {
                return Err(io::Error::last_os_error());
            }
            if n == 0 {
                return Ok(count);
            }
            let mut entries = &buf[..n as usize];
            while entries.len() >= 20 {
                let len = word(&entries[16..]) as usize;
                let name = entries.get(19..len).ok_or_else(bad_data)?;
                entries = &entries[len..];
                if !name.first().is_some_and(u8::is_ascii_digit) || !name.contains(&0) {
                    continue;
                }
                if scan.visited.fetch_add(1, Ordering::Relaxed) >= MAX_DESCRIPTORS
                    || (count % 256 == 0 && Instant::now() >= scan.deadline)
                {
                    scan.visited.store(MAX_DESCRIPTORS, Ordering::Relaxed);
                    return Err(io::ErrorKind::TimedOut.into());
                }
                count += 1;
                if scan.by_inode.is_empty() {
                    continue;
                }
                let n = unsafe {
                    libc::readlinkat(
                        fd.as_raw_fd(),
                        name.as_ptr().cast(),
                        link.as_mut_ptr().cast(),
                        link.len(),
                    )
                };
                if n < 0 {
                    self.restricted |=
                        io::Error::last_os_error().kind() == io::ErrorKind::PermissionDenied;
                    continue;
                }
                let bytes = &link[..n as usize];
                if let Some(v) = bytes
                    .strip_prefix(b"socket:[")
                    .and_then(|s| s.strip_suffix(b"]"))
                {
                    if let Some(inode) = std::str::from_utf8(v)
                        .ok()
                        .and_then(|s| s.parse::<u32>().ok())
                    {
                        if let Some(&index) =
                            scan.by_inode.get(&inode).filter(|&&i| i != usize::MAX)
                        {
                            self.matches.push(index)
                        }
                    }
                }
            }
            if !entries.is_empty() {
                return Err(bad_data());
            }
        }
    }
}
impl Capture {
    pub fn merge(&mut self, owners: Owners) {
        self.restricted |= owners.restricted;
        for (idx, pid, start) in owners.verified {
            self.rows[idx].owners.push((pid, start));
        }
    }
    pub fn finish(mut self) -> (Vec<Value>, String) {
        if self.visited.load(Ordering::Relaxed) >= MAX_DESCRIPTORS {
            self.notes.push("Socket owner scan reached its limit.")
        }
        if self.restricted && self.rows.iter().any(|r| r.owners.is_empty()) {
            self.notes.push("Linux hides some socket owners.")
        }
        (
            self.rows.into_iter().map(Socket::json).collect(),
            self.notes.join(" "),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn packet(bytes: usize) -> Vec<u8> {
        let mut data = vec![0u8; 76 + bytes];
        data[0] = IPV4;
        data[1] = 1;
        data[24..28].copy_from_slice(&[192, 0, 2, 2]);
        data[44..48].copy_from_slice(&77u32.to_ne_bytes());
        data[68..72].copy_from_slice(&123u32.to_ne_bytes());
        data[72..74].copy_from_slice(&(bytes as u16 + 4).to_ne_bytes());
        data[74..76].copy_from_slice(&INET_DIAG_INFO.to_ne_bytes());
        if bytes >= 136 {
            data[204..212].copy_from_slice(&400u64.to_ne_bytes());
        }
        if bytes >= 208 {
            data[276..284].copy_from_slice(&500u64.to_ne_bytes());
        }
        data
    }

    #[test]
    fn older_kernels_and_bad_attributes() {
        let mut short = packet(136);
        let row = Socket::decode(&short, TCP, &HashSet::new()).unwrap();
        assert_eq!((row.received, row.sent), (Some(400), None));
        assert!(!row.local);
        short[72..74].copy_from_slice(&2u16.to_ne_bytes());
        let row = Socket::decode(&short, TCP, &HashSet::new()).unwrap();
        assert_eq!((row.received, row.sent), (None, None));
        assert!(Socket::decode(&short[..71], TCP, &HashSet::new()).is_none());
        let ip = IpAddr::from([192, 0, 2, 2]);
        assert!(
            Socket::decode(&short, TCP, &HashSet::from([ip]))
                .unwrap()
                .local
        );
        short[1] = TCP_TIME_WAIT;
        assert!(Socket::decode(&short, TCP, &HashSet::new()).is_none());
    }

    #[test]
    fn socket_cookie_reset_prevents_reused_inode_rates() {
        let mut prev = HashMap::new();
        let mut data = packet(208);
        let now = Instant::now();
        let mut socket = Socket::decode(&data, TCP, &HashSet::new()).unwrap();
        socket.measure(now, &HashMap::new(), &mut prev);
        let next = now + Duration::from_secs(2);
        data[276..284].copy_from_slice(&700u64.to_ne_bytes());
        let mut row = Socket::decode(&data, TCP, &HashSet::new()).unwrap();
        row.measure(next, &prev, &mut HashMap::new());
        assert_eq!((row.rx, row.tx), (Some(0.), Some(100.)));
        for cookie in [0, 78, u32::MAX] {
            data[44..48].copy_from_slice(&cookie.to_ne_bytes());
            let mut row = Socket::decode(&data, TCP, &HashSet::new()).unwrap();
            row.measure(next, &prev, &mut HashMap::new());
            assert_eq!((row.rx, row.tx), (None, None));
        }
    }
}
