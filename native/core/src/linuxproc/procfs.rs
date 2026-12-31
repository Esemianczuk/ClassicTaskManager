//! Keep one proc directory open for each task while reading it. A PID
//! replacement cannot redirect later openat() calls to a different task.
use std::ffi::{CStr, OsStr};
use std::fs::File;
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::str;

pub(super) struct Scratch {
    pub buf: Vec<u8>,
    pub fd_buf: Vec<u8>,
    command: Vec<u8>,
}
impl Scratch {
    pub fn new() -> Self {
        Self {
            buf: vec![0; 8192],
            fd_buf: vec![0; 32768],
            command: Vec::with_capacity(4096),
        }
    }
}

pub(super) fn username(uid: u32) -> String {
    let mut buf = vec![0u8; 16384];
    loop {
        let mut entry = std::mem::MaybeUninit::uninit();
        let mut result = std::ptr::null_mut();
        // SAFETY: the name is copied while the reentrant lookup buffer lives.
        let ret = unsafe {
            libc::getpwuid_r(
                uid,
                entry.as_mut_ptr(),
                buf.as_mut_ptr().cast(),
                buf.len(),
                &mut result,
            )
        };
        if ret == libc::ERANGE && buf.len() < 262144 {
            buf.resize(buf.len() * 2, 0);
            continue;
        }
        if ret != 0 || result.is_null() || unsafe { (*result).pw_name.is_null() } {
            return uid.to_string();
        }
        return unsafe { CStr::from_ptr((*result).pw_name) }
            .to_string_lossy()
            .into_owned();
    }
}

fn clean(bytes: &[u8]) -> String {
    let mut s = String::from_utf8_lossy(bytes).into_owned();
    if s.as_bytes().iter().any(|x| *x < 32) {
        s = s.chars().map(|c| if c < ' ' { ' ' } else { c }).collect();
    }
    s
}

pub(super) fn display_name<'a>(name: &'a str, exe: Option<&'a str>) -> &'a str {
    if name.len() == 15 {
        if let Some(base) = exe
            .and_then(|x| x.rsplit('/').next())
            .filter(|x| x.starts_with(name))
        {
            return base;
        }
    }
    name
}

pub use crate::redact::safe_command;

pub(super) struct Stat {
    pub name: String,
    pub state: u8,
    pub ppid: u32,
    pub session: u32,
    pub kernel: bool,
    pub faults: u64,
    pub ticks: u64,
    pub priority: i64,
    pub nice: i32,
    pub threads: usize,
    pub start: u64,
    pub vms: u64,
}

pub(super) fn parse_stat(raw: &[u8]) -> Option<Stat> {
    // comm can include spaces, newlines, or a trailing ')'.
    let begin = raw.iter().position(|c| *c == b'(')? + 1;
    let end = raw.iter().rposition(|c| *c == b')')?;
    let name = clean(raw.get(begin..end)?);
    let mut fields = str::from_utf8(raw.get(end + 1..)?)
        .ok()?
        .split_ascii_whitespace();
    let state = *fields.next()?.as_bytes().first()?;
    let ppid = fields.next()?.parse().ok()?;
    let session = fields.nth(1)?.parse().ok()?;
    let kernel = fields.nth(2)?.parse::<u64>().ok()? & 0x00200000 != 0;
    let minor = fields.next()?.parse::<u64>().ok()?;
    let major = fields.nth(1)?.parse::<u64>().ok()?;
    let user = fields.nth(1)?.parse::<u64>().ok()?;
    let system = fields.next()?.parse::<u64>().ok()?;
    Some(Stat {
        name,
        state,
        ppid,
        session,
        kernel,
        faults: minor.saturating_add(major),
        ticks: user.saturating_add(system),
        priority: fields.nth(2)?.parse().ok()?,
        nice: fields.next()?.parse().ok()?,
        threads: fields.next()?.parse().ok()?,
        start: fields.nth(1)?.parse().ok()?,
        vms: fields.next()?.parse().ok()?,
    })
}

impl Stat {
    pub fn dead(&self) -> bool {
        matches!(self.state, b'Z' | b'X' | b'x')
    }
    pub fn stopped(&self) -> bool {
        matches!(self.state, b'T' | b't')
    }
    pub fn status(&self) -> &'static str {
        match self.state {
            b'R' => "Running",
            b'S' => "Sleeping",
            b'D' => "Disk wait",
            b'Z' => "Zombie",
            b'T' => "Suspended",
            b't' => "Tracing stop",
            b'I' => "Idle",
            b'X' | b'x' => "Dead",
            b'W' => "Paging",
            b'K' => "Wakekill",
            b'P' => "Parked",
            _ => "Unknown",
        }
    }
}

pub(super) fn stat_at(path: impl AsRef<Path>) -> io::Result<Stat> {
    let mut buf = [0; 8192];
    let n = File::open(path)?.read(&mut buf)?;
    parse_stat(&buf[..n])
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Malformed process metadata"))
}

pub(super) fn current(pid: u32) -> io::Result<Stat> {
    stat_at(format!("/proc/{pid}/stat"))
}

pub(super) struct TaskDir(File);
impl TaskDir {
    pub fn open(path: &Path) -> io::Result<Self> {
        Ok(Self(File::open(path)?))
    }
    fn open_at(&self, name: &CStr, flags: i32) -> io::Result<File> {
        // SAFETY: names are fixed, nul-terminated procfs metadata entries.
        let fd = unsafe {
            libc::openat(
                self.0.as_raw_fd(),
                name.as_ptr(),
                libc::O_RDONLY | libc::O_CLOEXEC | libc::O_NOFOLLOW | flags,
            )
        };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(unsafe { File::from_raw_fd(fd) })
    }
    pub fn stat(&self, buf: &mut [u8]) -> io::Result<Stat> {
        let n = self.open_at(c"stat", 0)?.read(buf)?;
        parse_stat(&buf[..n])
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Malformed process metadata"))
    }
    pub fn fd_dir(&self) -> io::Result<File> {
        self.open_at(c"fd", libc::O_DIRECTORY)
    }
    /// Newer kernels expose a descriptor count in the directory's metadata
    /// even when its entries cannot be enumerated. A directory size of zero
    /// on older kernels does not establish that the process has no files.
    pub fn fd_count(&self) -> Option<u64> {
        static SUPPORTED: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
            std::fs::metadata("/proc/self/fd").is_ok_and(|m| m.len() > 0)
        });
        if !*SUPPORTED {
            return None;
        }
        let mut metadata = std::mem::MaybeUninit::<libc::stat>::uninit();
        // SAFETY: query one fixed metadata path inside the pinned task directory.
        let rc = unsafe {
            libc::fstatat(
                self.0.as_raw_fd(),
                c"fd".as_ptr(),
                metadata.as_mut_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        };
        if rc != 0 {
            return None;
        }
        u64::try_from(unsafe { metadata.assume_init() }.st_size).ok()
    }
    fn metadata<'a>(&self, name: &CStr, buf: &'a mut [u8]) -> &'a [u8] {
        let n = self
            .open_at(name, 0)
            .and_then(|mut file| file.read(buf))
            .unwrap_or_default();
        &buf[..n]
    }
    pub fn details(&self, tmp: &mut Scratch, inactive: bool) -> Details {
        let mut info = Details::default();
        let mut file_pages = None;
        let mut shmem = None;
        for field in self
            .metadata(c"status", &mut tmp.buf)
            .split(|b| *b == b'\n')
        {
            if let Some(uid) = field.strip_prefix(b"Uid:") {
                info.uid = str::from_utf8(uid)
                    .ok()
                    .and_then(|s| s.split_ascii_whitespace().nth(1)?.parse().ok());
                if inactive {
                    break;
                }
            } else if let Some(n) = field.strip_prefix(b"VmHWM:") {
                info.peak = kb(n)
            } else if let Some(n) = field.strip_prefix(b"VmRSS:") {
                info.rss = kb(n)
            } else if let Some(n) = field.strip_prefix(b"RssFile:") {
                file_pages = kb(n)
            } else if let Some(n) = field.strip_prefix(b"RssShmem:") {
                shmem = kb(n);
                break;
            }
        }
        if inactive {
            info.rss = Some(0);
            info.peak = Some(0);
            info.shared = Some(0);
            return info;
        }
        info.shared = file_pages.zip(shmem).map(|(a, b)| a.saturating_add(b));
        for field in self.metadata(c"io", &mut tmp.buf).split(|b| *b == b'\n') {
            if let Some(n) = field.strip_prefix(b"read_bytes:") {
                info.read = number(n)
            } else if let Some(n) = field.strip_prefix(b"write_bytes:") {
                info.write = number(n)
            }
        }
        if let Ok(cmd) = self.open_at(c"cmdline", 0) {
            tmp.command.clear();
            if matches!(cmd.take(131073).read_to_end(&mut tmp.command),Ok(n) if n>0) {
                info.command = Some(safe_command(&tmp.command));
                tmp.command.fill(0);
            }
        }
        let exe = unsafe {
            libc::readlinkat(
                self.0.as_raw_fd(),
                c"exe".as_ptr(),
                tmp.buf.as_mut_ptr().cast(),
                tmp.buf.len(),
            )
        };
        if exe > 0 && (exe as usize) < tmp.buf.len() {
            info.exe = Some(
                OsStr::from_bytes(&tmp.buf[..exe as usize])
                    .to_string_lossy()
                    .into_owned(),
            );
        }
        info
    }
}

fn number(s: &[u8]) -> Option<u64> {
    str::from_utf8(s)
        .ok()?
        .split_ascii_whitespace()
        .next()?
        .parse()
        .ok()
}
fn kb(s: &[u8]) -> Option<u64> {
    number(s)?.checked_mul(1024)
}

#[derive(Default)]
pub(super) struct Details {
    pub uid: Option<u32>,
    pub peak: Option<u64>,
    pub rss: Option<u64>,
    pub shared: Option<u64>,
    pub read: Option<u64>,
    pub write: Option<u64>,
    pub command: Option<String>,
    pub exe: Option<String>,
}
