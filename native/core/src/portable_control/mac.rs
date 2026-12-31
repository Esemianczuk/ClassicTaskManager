//! Darwin's libproc gives us the process's creation time in microseconds.
//! macOS signals take a numeric PID. Recheck immediately before each call,
//! including rollback. There is no Linux-style atomic pidfd signal here.
use super::common::{Key, Row};
use anyhow::{bail, ensure, Context, Result};
use std::io;
use std::mem;
use std::time::{Duration, Instant};

fn info(pid: u32) -> Result<libc::proc_bsdinfo> {
    ensure!(pid > 0 && pid <= i32::MAX as u32, "Invalid PID");
    let mut data = mem::MaybeUninit::<libc::proc_bsdinfo>::uninit();
    let size = mem::size_of::<libc::proc_bsdinfo>() as i32;
    // SAFETY: the output pointer has the exact size and alignment of
    // proc_bsdinfo and is consumed only when the kernel wrote a full record.
    let n = unsafe {
        libc::proc_pidinfo(
            pid as i32,
            libc::PROC_PIDTBSDINFO,
            0,
            data.as_mut_ptr().cast(),
            size,
        )
    };
    if n != size {
        return Err(io::Error::last_os_error()).context("Cannot inspect this process");
    }
    let data = unsafe { data.assume_init() };
    ensure!(
        data.pbi_pid == pid && data.pbi_status != libc::SZOMB,
        "The selected process has exited."
    );
    Ok(data)
}
fn since(info: &libc::proc_bsdinfo) -> u64 {
    info.pbi_start_tvsec * 1_000_000 + info.pbi_start_tvusec
}
pub(super) fn start(pid: u32) -> Result<u64> {
    Ok(since(&info(pid)?))
}

pub(super) struct Census;
impl Census {
    pub fn new() -> Result<Self> {
        Ok(Self)
    }
    pub fn row(&self, pid: u32) -> Result<Row> {
        let data = info(pid)?;
        let label: &[libc::c_char] = if data.pbi_name[0] != 0 {
            &data.pbi_name
        } else {
            &data.pbi_comm
        };
        let bytes = label
            .iter()
            .take_while(|c| **c != 0)
            .map(|c| *c as u8)
            .collect::<Vec<_>>();
        Ok(Row {
            key: Key {
                pid,
                start: since(&data),
            },
            parent: data.pbi_ppid,
            name: String::from_utf8_lossy(&bytes).into_owned(),
        })
    }
    pub fn parent(&self, pid: u32) -> Result<Option<u32>> {
        // Full BSD records can be restricted for ancestors outside the
        // invoking user (for example sshd). This public, reduced query
        // supplies the parent chain without requiring access to that task.
        let mut data = mem::MaybeUninit::<libc::proc_bsdshortinfo>::uninit();
        let size = mem::size_of::<libc::proc_bsdshortinfo>() as i32;
        let n = unsafe {
            libc::proc_pidinfo(
                pid as i32,
                libc::PROC_PIDT_SHORTBSDINFO,
                0,
                data.as_mut_ptr().cast(),
                size,
            )
        };
        if n != size {
            return Err(io::Error::last_os_error()).context("Cannot verify process ancestry");
        }
        let data = unsafe { data.assume_init() };
        ensure!(data.pbsi_pid == pid, "Ancestor process changed.");
        Ok(Some(data.pbsi_ppid))
    }
    pub fn children(&self, pid: u32) -> Result<Vec<u32>> {
        let mut pids = vec![0u32; 64];
        loop {
            ensure!(pids.len() <= 1_048_576, "Too many child processes.");
            let size = mem::size_of_val(pids.as_slice()) as i32;
            // proc_listchildpids returns the entry count, but takes a byte
            // count for its output buffer. The wrapper returns 0 on errors.
            let count = unsafe {
                *libc::__error() = 0;
                libc::proc_listchildpids(pid as i32, pids.as_mut_ptr().cast(), size)
            };
            let error = io::Error::last_os_error();
            if count < 0 || (count == 0 && error.raw_os_error() != Some(0)) {
                return Err(error).context("Unable to verify the process tree");
            }
            if (count as usize) < pids.len() {
                pids.truncate(count as usize);
                return Ok(pids);
            }
            pids.resize(pids.len() * 2, 0);
        }
    }
}

fn checked(key: Key) -> Result<libc::proc_bsdinfo> {
    let data = info(key.pid)?;
    ensure!(since(&data) == key.start, "The selected PID was replaced.");
    // XNU sys/proc_info.h PROC_FLAG_SYSTEM
    ensure!(data.pbi_flags & 1 == 0, "Cannot modify a system process.");
    Ok(data)
}
pub(super) struct Target {
    key: Key,
    paused_by_us: bool,
}
impl Target {
    pub fn open(key: Key, _: &str) -> Result<Self> {
        checked(key)?;
        Ok(Self {
            key,
            paused_by_us: false,
        })
    }
    fn signal(&self, signal: i32) -> Result<()> {
        checked(self.key)?;
        if unsafe { libc::kill(self.key.pid as i32, signal) } != 0 {
            return Err(io::Error::last_os_error().into());
        }
        Ok(())
    }
    pub fn stable(&self) -> Result<bool> {
        Ok(checked(self.key)?.pbi_status == libc::SSTOP)
    }
    pub fn suspend(&mut self) -> Result<()> {
        if self.stable()? {
            return Ok(());
        }
        self.signal(libc::SIGSTOP)?;
        self.paused_by_us = true;
        let until = Instant::now() + Duration::from_millis(1500);
        while !self.stable()? {
            ensure!(Instant::now() < until, "The process has not stopped.");
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }
    pub fn keep_stop(&mut self) {
        self.paused_by_us = false;
    }
    pub fn resume(&mut self) -> Result<()> {
        self.signal(libc::SIGCONT)?;
        self.keep_stop();
        Ok(())
    }
    pub fn kill(&mut self) -> Result<()> {
        self.signal(libc::SIGKILL)?;
        self.keep_stop();
        Ok(())
    }
    pub fn terminate(&mut self) -> Result<()> {
        self.signal(libc::SIGTERM)
    }
    pub fn priority(&self, level: i32) -> Result<()> {
        checked(self.key)?;
        if unsafe { libc::setpriority(libc::PRIO_PROCESS, self.key.pid, level) } != 0 {
            return Err(io::Error::last_os_error().into());
        }
        Ok(())
    }
    pub fn affinity(&self) -> Result<Vec<u32>> {
        bail!("macOS does not expose a per-process logical CPU mask.")
    }
    pub fn set_affinity(&self, _: &[u32]) -> Result<()> {
        bail!("macOS does not expose a per-process logical CPU mask.")
    }
}
impl Drop for Target {
    fn drop(&mut self) {
        if self.paused_by_us {
            let _ = self.resume();
        }
    }
}

pub(super) fn metrics(pid: u32) -> serde_json::Value {
    use serde_json::json;
    if pid == 0 || pid > i32::MAX as u32 {
        return json!({});
    }
    let mut data = mem::MaybeUninit::<libc::proc_taskallinfo>::uninit();
    let size = mem::size_of::<libc::proc_taskallinfo>() as i32;
    let n = unsafe {
        libc::proc_pidinfo(
            pid as i32,
            libc::PROC_PIDTASKALLINFO,
            0,
            data.as_mut_ptr().cast(),
            size,
        )
    };
    if n != size {
        return json!({"start":start(pid).ok()});
    }
    let data = unsafe { data.assume_init() };
    let p = data.pbsd;
    if p.pbi_pid != pid || p.pbi_status == libc::SZOMB {
        return json!({});
    }
    let t = data.ptinfo;
    let mut fields = json!({"start":since(&p),"nice":p.pbi_nice,"priority":t.pti_priority,
        "faults":u32::try_from(t.pti_faults).ok(),"threads":u32::try_from(t.pti_threadnum).ok()});
    // pbi_nfiles is the capacity of a descriptor table, not the number of
    // open descriptors. Count only entries actually returned by libproc.
    let cap = (p.pbi_nfiles as usize + 1).clamp(32, 8192);
    let mut fds = Vec::<libc::proc_fdinfo>::with_capacity(cap);
    let stride = mem::size_of::<libc::proc_fdinfo>() as i32;
    let bytes = stride * cap as i32;
    let n = unsafe {
        libc::proc_pidinfo(
            pid as i32,
            libc::PROC_PIDLISTFDS,
            0,
            fds.as_mut_ptr().cast(),
            bytes,
        )
    };
    if n > 0 && n < bytes && n % stride == 0 && start(pid).ok() == Some(since(&p)) {
        fields["fds"] = json!(n / stride);
    }
    fields
}
