//! Win32 handles are kept open for the lifetime of an operation. Verify the
//! selected creation FILETIME against that same handle before any mutation.
use super::common::{Key, Row};
use anyhow::{bail, ensure, Context, Result};
use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};
use std::{io, mem};
use windows_sys::Win32::{
    Foundation::{
        CloseHandle, ERROR_NO_MORE_FILES, FILETIME, HANDLE, HWND, INVALID_HANDLE_VALUE, LPARAM,
        WAIT_TIMEOUT,
    },
    System::{Diagnostics::ToolHelp::*, Threading::*},
    UI::WindowsAndMessaging::{
        EnumWindows, GetWindowThreadProcessId, IsWindowVisible, PostMessageW, WM_CLOSE,
    },
};

struct Handle(HANDLE);
impl Drop for Handle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}
impl Handle {
    fn adopt(h: HANDLE) -> Result<Self> {
        if h.is_null() || h == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error().into());
        }
        Ok(Self(h))
    }
    fn process(pid: u32, flags: u32) -> Result<Self> {
        ensure!(pid != 0, "Invalid process ID");
        Self::adopt(unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE | flags,
                0,
                pid,
            )
        })
    }
    fn snapshot(flags: u32) -> Result<Self> {
        Self::adopt(unsafe { CreateToolhelp32Snapshot(flags, 0) })
    }
    fn active(&self) -> bool {
        unsafe { WaitForSingleObject(self.0, 0) == WAIT_TIMEOUT }
    }
    fn created(&self) -> Result<u64> {
        let mut time = FILETIME::default();
        let mut other = [FILETIME::default(); 3];
        ok(unsafe {
            GetProcessTimes(
                self.0,
                &mut time,
                &mut other[0],
                &mut other[1],
                &mut other[2],
            )
        })?;
        ensure!(self.active(), "The process has exited.");
        let ticks = (u64::from(time.dwHighDateTime) << 32) | u64::from(time.dwLowDateTime);
        Ok(ticks
            .checked_sub(116_444_736_000_000_000)
            .context("Invalid process creation time.")?
            / 10)
    }
}
fn ok(success: i32) -> Result<()> {
    if success == 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}
fn another(success: i32) -> Result<bool> {
    if success != 0 {
        return Ok(true);
    }
    let e = io::Error::last_os_error();
    if e.raw_os_error() == Some(ERROR_NO_MORE_FILES as i32) {
        return Ok(false);
    }
    Err(e.into())
}
pub(super) fn start(pid: u32) -> Result<u64> {
    Handle::process(pid, 0)?.created()
}

pub(super) struct Census {
    time: u64,
    rows: HashMap<u32, (u32, String)>,
    children: HashMap<u32, Vec<u32>>,
}
impl Census {
    pub fn new() -> Result<Self> {
        let time = SystemTime::now().duration_since(UNIX_EPOCH)?.as_micros() as u64;
        STATS.with(|c| c.borrow_mut().clear());
        let mut counts = HashMap::new();
        let snap = Handle::snapshot(TH32CS_SNAPPROCESS)?;
        let mut row = PROCESSENTRY32W {
            dwSize: mem::size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        let mut rows = HashMap::new();
        let mut children = HashMap::<u32, Vec<u32>>::new();
        let mut more = another(unsafe { Process32FirstW(snap.0, &mut row) })?;
        while more {
            let end = row
                .szExeFile
                .iter()
                .position(|x| *x == 0)
                .unwrap_or(row.szExeFile.len());
            let name = String::from_utf16_lossy(&row.szExeFile[..end]);
            counts.insert(row.th32ProcessID, (row.cntThreads, row.pcPriClassBase));
            rows.insert(row.th32ProcessID, (row.th32ParentProcessID, name));
            children
                .entry(row.th32ParentProcessID)
                .or_default()
                .push(row.th32ProcessID);
            more = another(unsafe { Process32NextW(snap.0, &mut row) })?;
        }
        STATS.with(|c| *c.borrow_mut() = counts);
        Ok(Self {
            time,
            rows,
            children,
        })
    }
    pub fn parent(&self, pid: u32) -> Result<Option<u32>> {
        Ok(self.rows.get(&pid).map(|entry| entry.0))
    }
    pub fn children(&self, pid: u32) -> Result<Vec<u32>> {
        Ok(self.children.get(&pid).cloned().unwrap_or_default())
    }
    pub fn row(&self, pid: u32) -> Result<Row> {
        let (parent, name) = self.rows.get(&pid).context("Process exited.")?;
        let birth = start(pid)?;
        ensure!(
            birth <= self.time,
            "Process changed during the snapshot. Refresh and try again."
        );
        Ok(Row {
            key: Key { pid, start: birth },
            parent: *parent,
            name: name.clone(),
        })
    }
}

fn thread_ids(pid: u32) -> Result<Vec<u32>> {
    let snap = Handle::snapshot(TH32CS_SNAPTHREAD)?;
    let mut thread = THREADENTRY32 {
        dwSize: mem::size_of::<THREADENTRY32>() as u32,
        ..Default::default()
    };
    let mut ids = Vec::new();
    let mut more = another(unsafe { Thread32First(snap.0, &mut thread) })?;
    while more {
        if thread.th32OwnerProcessID == pid {
            ids.push(thread.th32ThreadID)
        }
        more = another(unsafe { Thread32Next(snap.0, &mut thread) })?;
    }
    ensure!(!ids.is_empty(), "The target no longer has a live thread.");
    Ok(ids)
}
fn open_thread(pid: u32, tid: u32) -> Result<Handle> {
    let handle = Handle::adopt(unsafe {
        OpenThread(
            THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION | THREAD_SYNCHRONIZE,
            0,
            tid,
        )
    })?;
    ensure!(
        unsafe { GetProcessIdOfThread(handle.0) } == pid && handle.active(),
        "Thread owner changed."
    );
    Ok(handle)
}

pub(super) struct Target {
    key: Key,
    process: Handle,
    paused: HashMap<u32, Handle>,
}
impl Target {
    pub fn open(key: Key, op: &str) -> Result<Self> {
        let rights = match op {
            "kill" | "kill_tree" => PROCESS_TERMINATE,
            "nice" | "affinity" => PROCESS_SET_INFORMATION,
            _ => 0,
        };
        let process = Handle::process(key.pid, rights)?;
        ensure!(
            process.created()? == key.start,
            "The selected PID was replaced."
        );
        if op != "get_affinity" {
            let mut critical = 0;
            ok(unsafe { IsProcessCritical(process.0, &mut critical) })?;
            ensure!(critical == 0, "Critical system process.");
        }
        Ok(Self {
            key,
            process,
            paused: HashMap::new(),
        })
    }
    pub fn stable(&self) -> Result<bool> {
        ensure!(self.process.active(), "The selected process exited.");
        Ok(thread_ids(self.key.pid)?
            .iter()
            .all(|id| self.paused.get(id).is_some_and(Handle::active)))
    }
    pub fn suspend(&mut self) -> Result<()> {
        for _ in 0..5 {
            for id in thread_ids(self.key.pid)? {
                if self.paused.get(&id).is_some_and(Handle::active) {
                    continue;
                }
                let handle = open_thread(self.key.pid, id)?;
                ensure!(self.process.active(), "The selected process exited.");
                if unsafe { SuspendThread(handle.0) } == u32::MAX {
                    return Err(io::Error::last_os_error().into());
                }
                // Exactly one increment is ours. Cleanup must decrement once,
                // even when a different program had already suspended a thread.
                self.paused.insert(id, handle);
            }
            if self.stable()? {
                return Ok(());
            }
        }
        bail!("New threads appeared while suspending the process.")
    }
    pub fn keep_stop(&mut self) {
        self.paused.clear();
    }
    pub fn resume(&mut self) -> Result<()> {
        let handles = thread_ids(self.key.pid)?
            .into_iter()
            .map(|id| open_thread(self.key.pid, id))
            .collect::<Result<Vec<_>>>()?;
        ensure!(self.process.active(), "The selected process exited.");
        let mut failures = vec![];
        for h in handles {
            if unsafe { ResumeThread(h.0) } == u32::MAX && h.active() {
                failures.push(unsafe { GetThreadId(h.0) })
            }
        }
        ensure!(
            failures.is_empty(),
            "One or more threads could not be resumed: {failures:?}"
        );
        Ok(())
    }
    pub fn kill(&mut self) -> Result<()> {
        ok(unsafe { TerminateProcess(self.process.0, 1) })?;
        self.keep_stop();
        Ok(())
    }
    pub fn terminate(&self) -> Result<()> {
        // Win32 has no SIGTERM. Ask each visible top-level window to
        // close normally. Headless tasks require an explicit force-end.
        struct Windows {
            pid: u32,
            handles: Vec<HWND>,
        }
        unsafe extern "system" fn collect(hwnd: HWND, param: LPARAM) -> i32 {
            // EnumWindows calls this function synchronously.
            let windows = unsafe { &mut *(param as *mut Windows) };
            let mut pid = 0;
            unsafe {
                GetWindowThreadProcessId(hwnd, &mut pid);
            }
            if windows.pid == pid && unsafe { IsWindowVisible(hwnd) } != 0 {
                windows.handles.push(hwnd);
            }
            1
        }
        let mut windows = Windows {
            pid: self.key.pid,
            handles: vec![],
        };
        ok(unsafe { EnumWindows(Some(collect), (&mut windows as *mut Windows) as LPARAM) })?;
        let mut sent = false;
        for hwnd in windows.handles {
            if !self.process.active() {
                return Ok(());
            }
            let mut pid = 0;
            unsafe {
                GetWindowThreadProcessId(hwnd, &mut pid);
            }
            if pid != self.key.pid {
                continue;
            }
            ok(unsafe { PostMessageW(hwnd, WM_CLOSE, 0, 0) })?;
            sent = true;
        }
        ensure!(sent, "This process has no visible window to close.");
        Ok(())
    }
    pub fn priority(&self, level: i32) -> Result<()> {
        // Never promote a normal application to the real-time scheduling
        // class. The five levels mirror the classic priority choices.
        let class = match level {
            i32::MIN..=-10 => HIGH_PRIORITY_CLASS,
            -9..=-1 => ABOVE_NORMAL_PRIORITY_CLASS,
            0 => NORMAL_PRIORITY_CLASS,
            1..=9 => BELOW_NORMAL_PRIORITY_CLASS,
            _ => IDLE_PRIORITY_CLASS,
        };
        ok(unsafe { SetPriorityClass(self.process.0, class) })
    }
    fn masks(&self) -> Result<(u32, usize, usize)> {
        let count = unsafe { GetActiveProcessorGroupCount() };
        ensure!(count > 0, "No active processor groups.");
        let mut groups = vec![0u16; usize::from(count)];
        let mut n = count;
        ok(unsafe { GetProcessGroupAffinity(self.process.0, &mut n, groups.as_mut_ptr()) })?;
        ensure!(
            n == 1,
            "This process spans processor groups and cannot use a single CPU mask."
        );
        let mut offset = 0u32;
        for group in 0..groups[0] {
            let size = unsafe { GetActiveProcessorCount(group) };
            ensure!(size > 0, "Unable to map a processor group.");
            offset = offset
                .checked_add(size)
                .context("Invalid processor group")?;
        }
        let (mut process_mask, mut system_mask) = (0usize, 0usize);
        ok(unsafe { GetProcessAffinityMask(self.process.0, &mut process_mask, &mut system_mask) })?;
        ensure!(
            system_mask != 0,
            "No usable CPU affinity mask is available."
        );
        Ok((offset, process_mask, system_mask))
    }
    pub fn affinity(&self) -> Result<Vec<u32>> {
        let (offset, mask, _) = self.masks()?;
        Ok((0..usize::BITS)
            .filter(|i| mask & (1usize << i) != 0)
            .map(|i| i + offset)
            .collect())
    }
    pub fn set_affinity(&self, cpus: &[u32]) -> Result<()> {
        let (offset, _, allowed) = self.masks()?;
        let mut mask = 0usize;
        for &cpu in cpus {
            let bit = cpu
                .checked_sub(offset)
                .and_then(|i| 1usize.checked_shl(i))
                .context("CPU is outside this processor group.")?;
            ensure!(allowed & bit != 0, "The selected CPU is offline.");
            mask |= bit;
        }
        ensure!(mask != 0, "Select at least one CPU.");
        ok(unsafe { SetProcessAffinityMask(self.process.0, mask) })?;
        ensure!(
            self.masks()?.1 == mask,
            "Windows limited the requested processor mask."
        );
        Ok(())
    }
}
impl Drop for Target {
    fn drop(&mut self) {
        for t in self.paused.values() {
            unsafe {
                ResumeThread(t.0);
            }
        }
    }
}

// The ancestor check at the start of every refresh also gives us current
// thread counts and base priorities for tasks with no queryable handle.
thread_local! {
    static STATS:std::cell::RefCell<HashMap<u32,(u32,i32)>>=std::cell::RefCell::new(HashMap::new());
}
pub(super) fn metrics(pid: u32) -> serde_json::Value {
    use serde_json::json;
    use windows_sys::Win32::System::ProcessStatus::{
        K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS,
    };
    let mut fields = STATS
        .with(|cache| {
            cache
                .borrow()
                .get(&pid)
                .map(|(threads, priority)| json!({"threads":threads,"priority":priority}))
        })
        .unwrap_or_else(|| json!({}));
    let Ok(h) = Handle::process(pid, 0) else {
        return fields;
    };
    let Ok(birth) = h.created() else {
        return fields;
    };
    fields["start"] = json!(birth);
    let mut count = 0;
    if unsafe { GetProcessHandleCount(h.0, &mut count) } != 0 {
        fields["fds"] = json!(count);
    }
    let cb = mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    let mut mem = PROCESS_MEMORY_COUNTERS {
        cb,
        ..Default::default()
    };
    if unsafe { K32GetProcessMemoryInfo(h.0, &mut mem, cb) } != 0 {
        fields["peak"] = json!(mem.PeakWorkingSetSize);
        fields["faults"] = json!(mem.PageFaultCount);
    }
    fields
}
