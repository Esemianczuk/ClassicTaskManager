//! Win32 inventory, IP Helper owner tables, physical disk counters and window actions.
use crate::portable_control as ctl;
use serde_json::{json, Value as V};
use std::{
    collections::HashMap,
    mem::size_of,
    net::{IpAddr, SocketAddr},
    ptr::{null, null_mut},
    time::Instant,
};
use windows_sys::Win32::{
    Foundation::*,
    NetworkManagement::IpHelper::*,
    System::{Diagnostics::ToolHelp::*, Ioctl::DISK_PERFORMANCE, RemoteDesktop::*, Services::*},
    UI::WindowsAndMessaging::*,
};
pub fn uid(p: &sysinfo::Process) -> Option<String> {
    p.user_id().map(|id| id.to_string())
}
pub fn physical(name: &str) -> bool {
    !name.to_ascii_lowercase().contains("loopback")
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
fn text(s: &[u16]) -> String {
    String::from_utf16_lossy(&s[..s.iter().position(|&x| x == 0).unwrap_or(s.len())])
}
unsafe fn string(p: *const u16) -> String {
    if p.is_null() {
        return String::new();
    }
    let mut n = 0;
    while n < 32768 && *p.add(n) != 0 {
        n += 1
    }
    String::from_utf16_lossy(std::slice::from_raw_parts(p, n))
}
fn error() -> String {
    std::io::Error::last_os_error().to_string()
}
unsafe extern "system" fn window(h: HWND, context: LPARAM) -> i32 {
    if IsWindowVisible(h) == 0 || GetWindowLongW(h, GWL_EXSTYLE) as u32 & WS_EX_TOOLWINDOW != 0 {
        return 1;
    }
    let mut buf = [0u16; 4096];
    if GetWindowTextW(h, buf.as_mut_ptr(), buf.len() as i32) <= 0 {
        return 1;
    }
    let mut pid = 0;
    GetWindowThreadProcessId(h, &mut pid);
    let mut class = [0u16; 256];
    GetClassNameW(h, class.as_mut_ptr(), 256);
    let list = &mut *(context as *mut Vec<V>);
    list.push(json!({"xid":h as usize,"title":text(&buf),"app":text(&class),"pid":pid,"minimized":IsIconic(h)!=0,"status":if IsHungAppWindow(h)!=0{"Not Responding"}else{"Running"}}));
    1
}
fn window_handle(r: &V) -> Result<HWND, String> {
    let h = r["xid"].as_u64().ok_or("Missing window")? as HWND;
    let pid = r["pid"].as_u64().ok_or("Missing owner")? as u32;
    let mut actual = 0;
    unsafe {
        GetWindowThreadProcessId(h, &mut actual);
    }
    if actual == 0
        || pid != actual
        || !r["start"].is_number()
        || ctl::start(pid) != r["start"].as_u64()
    {
        return Err("Window owner changed".into());
    }
    Ok(h)
}
fn control_window(r: &V) -> Result<V, String> {
    let h = window_handle(r)?;
    unsafe {
        match r["action"].as_str().unwrap_or_default() {
            "validate" => {}
            "close" => {
                if PostMessageW(h, WM_CLOSE, 0, 0) == 0 {
                    return Err(error());
                }
            }
            "maximize" => {
                ShowWindowAsync(h, SW_MAXIMIZE);
            }
            "minimize" => {
                ShowWindowAsync(h, SW_MINIMIZE);
            }
            "restore" => {
                ShowWindowAsync(h, SW_RESTORE);
            }
            "switch" | "front" => {
                if IsIconic(h) != 0 {
                    ShowWindowAsync(h, SW_RESTORE);
                }
                if SetForegroundWindow(h) == 0 {
                    return Err("Windows refused foreground activation".into());
                }
            }
            _ => return Err("Unknown window command".into()),
        }
    }
    Ok(json!({}))
}
fn arrange(r: &V) -> Result<V, String> {
    let handles = r["windows"]
        .as_array()
        .ok_or("Missing windows")?
        .iter()
        .map(window_handle)
        .collect::<Result<Vec<_>, _>>()?;
    if handles.is_empty() {
        return Err("Select windows".into());
    }
    unsafe {
        let n = handles.len() as u32;
        let count = match r["action"].as_str() {
            Some("cascade") => CascadeWindows(null_mut(), 0, null(), n, handles.as_ptr()),
            Some("horizontal" | "vertical") => TileWindows(
                null_mut(),
                if r["action"] == "horizontal" {
                    MDITILE_HORIZONTAL
                } else {
                    MDITILE_VERTICAL
                },
                null(),
                n,
                handles.as_ptr(),
            ),
            _ => return Err("Unknown layout".into()),
        };
        if count == 0 {
            return Err(error());
        }
    }
    Ok(json!({}))
}
fn services() -> Result<Vec<V>, String> {
    unsafe {
        let scm = OpenSCManagerW(null(), null(), SC_MANAGER_ENUMERATE_SERVICE);
        if scm.is_null() {
            return Err(error());
        }
        let mut buf = vec![0u64; 32768];
        let (mut needed, mut count, mut resume) = (0, 0, 0);
        let mut out = vec![];
        loop {
            let ok = EnumServicesStatusExW(
                scm,
                SC_ENUM_PROCESS_INFO,
                SERVICE_WIN32,
                SERVICE_STATE_ALL,
                buf.as_mut_ptr().cast(),
                (buf.len() * 8) as u32,
                &mut needed,
                &mut count,
                &mut resume,
                null(),
            );
            if ok == 0 && (GetLastError() != ERROR_MORE_DATA || count == 0) {
                let e = error();
                CloseServiceHandle(scm);
                return Err(e);
            }
            for item in std::slice::from_raw_parts(
                buf.as_ptr().cast::<ENUM_SERVICE_STATUS_PROCESSW>(),
                count as usize,
            ) {
                let st = item.ServiceStatusProcess;
                let state = match st.dwCurrentState {
                    SERVICE_RUNNING => "Running",
                    SERVICE_STOPPED => "Stopped",
                    SERVICE_PAUSED => "Paused",
                    SERVICE_START_PENDING => "Starting",
                    SERVICE_STOP_PENDING => "Stopping",
                    _ => "Pending",
                };
                out.push(json!({"name":string(item.lpServiceName),"description":string(item.lpDisplayName),"pid":(st.dwProcessId>0).then_some(st.dwProcessId),"status":state,"active":if state=="Stopped"{"inactive"}else{"active"},"scope":"System"}));
            }
            if ok != 0 {
                break;
            }
        }
        CloseServiceHandle(scm);
        Ok(out)
    }
}
fn service_control(r: &V) -> Result<V, String> {
    let cmd = r["action"].as_str().unwrap_or("");
    let name = r["name"].as_str().ok_or("Missing service")?;
    if !matches!(cmd, "stop" | "start" | "restart") || name.contains('\0') || name.is_empty() {
        return Err("Invalid service request".into());
    }
    unsafe {
        if cmd != "start"
            && !services()?.iter().any(|u| {
                u["name"] == r["name"] && u["pid"] == r["pid"] && u["active"] == r["active"]
            })
        {
            return Err("Selected service changed".into());
        }
        let manager = OpenSCManagerW(null(), null(), SC_MANAGER_CONNECT);
        if manager.is_null() {
            return Err(error());
        }
        let access = match cmd {
            "start" => SERVICE_START,
            "stop" => SERVICE_STOP,
            _ => SERVICE_STOP | SERVICE_QUERY_STATUS | SERVICE_START,
        };
        let svc = OpenServiceW(manager, wide(name).as_ptr(), access);
        let err = error();
        CloseServiceHandle(manager);
        if svc.is_null() {
            return Err(err);
        }
        let result = (|| {
            if cmd != "start" {
                let mut status = SERVICE_STATUS::default();
                if ControlService(svc, SERVICE_CONTROL_STOP, &mut status) == 0 {
                    return Err(error());
                }
                if cmd == "restart" {
                    for _ in 0..100 {
                        if QueryServiceStatus(svc, &mut status) == 0 {
                            return Err(error());
                        }
                        if status.dwCurrentState == SERVICE_STOPPED {
                            break;
                        }
                        std::thread::sleep(std::time::Duration::from_millis(100))
                    }
                    if status.dwCurrentState != SERVICE_STOPPED {
                        return Err("Service still stopping".into());
                    }
                }
            }
            if cmd != "stop" && StartServiceW(svc, 0, null()) == 0 {
                return Err(error());
            }
            Ok(json!({}))
        })();
        CloseServiceHandle(svc);
        result
    }
}
fn sessions() -> Vec<V> {
    let mut out = vec![];
    unsafe {
        let mut ptr = null_mut();
        let mut count = 0;
        if WTSEnumerateSessionsW(null_mut(), 0, 1, &mut ptr, &mut count) == 0 || ptr.is_null() {
            return out;
        }
        for s in std::slice::from_raw_parts(ptr, count as usize) {
            let field = |key| {
                let mut value = null_mut();
                let mut n = 0;
                if WTSQuerySessionInformationW(null_mut(), s.SessionId, key, &mut value, &mut n)
                    == 0
                    || value.is_null()
                {
                    return String::new();
                }
                let text = string(value);
                WTSFreeMemory(value.cast());
                text
            };
            let name = field(WTSUserName);
            if name.is_empty() {
                continue;
            }
            out.push(json!({"name":name,"sid":s.SessionId.to_string(),"status":if s.State==WTSActive{"Active"}else{"Disconnected"},"seat":string(s.pWinStationName),"client":field(WTSClientName)}));
        }
        WTSFreeMemory(ptr.cast());
    }
    out
}
fn session(r: &V) -> Result<V, String> {
    let sid = r["sid"]
        .as_str()
        .and_then(|s| s.parse::<u32>().ok())
        .ok_or("Missing session")?;
    if !sessions()
        .iter()
        .any(|s| s["sid"] == r["sid"] && s["name"] == r["name"])
    {
        return Err("Verify session owner before continuing".into());
    }
    unsafe {
        let mut own = 0;
        let success = match r["action"].as_str() {
            Some("lock-session")
                if windows_sys::Win32::System::RemoteDesktop::ProcessIdToSessionId(
                    std::process::id(),
                    &mut own,
                ) != 0
                    && own == sid =>
            {
                windows_sys::Win32::System::Shutdown::LockWorkStation()
            }
            Some("terminate-session") => WTSLogoffSession(null_mut(), sid, 0),
            _ => return Err("Use Windows Switch User for this session".into()),
        };
        if success == 0 {
            return Err(error());
        }
    }
    Ok(json!({}))
}
fn tcp_counters(v: &MIB_TCPROW_OWNER_PID) -> Option<(u64, u64)> {
    if v.dwState != 5 {
        return None;
    }
    let row = MIB_TCPROW_LH {
        Anonymous: MIB_TCPROW_LH_0 { dwState: v.dwState },
        dwLocalAddr: v.dwLocalAddr,
        dwRemoteAddr: v.dwRemoteAddr,
        dwLocalPort: v.dwLocalPort,
        dwRemotePort: v.dwRemotePort,
    };
    let mut rw = TCP_ESTATS_DATA_RW_v0::default();
    let mut ro = TCP_ESTATS_DATA_ROD_v0::default();
    let code = unsafe {
        GetPerTcpConnectionEStats(
            &row,
            TcpConnectionEstatsData,
            (&mut rw as *mut TCP_ESTATS_DATA_RW_v0).cast(),
            0,
            size_of::<TCP_ESTATS_DATA_RW_v0>() as u32,
            null_mut(),
            0,
            0,
            (&mut ro as *mut TCP_ESTATS_DATA_ROD_v0).cast(),
            0,
            size_of::<TCP_ESTATS_DATA_ROD_v0>() as u32,
        )
    };
    (code == 0 && rw.EnableCollection).then_some((ro.DataBytesIn, ro.DataBytesOut))
}
type Link = (
    u32,
    SocketAddr,
    Option<SocketAddr>,
    Option<u32>,
    Option<(u64, u64)>,
);
fn links() -> Vec<Link> {
    let mut out = vec![];
    for (tcp, af) in [(true, 2u32), (true, 23), (false, 2), (false, 23)] {
        let mut bytes = 0;
        let get = |p, n: &mut u32| unsafe {
            if tcp {
                GetExtendedTcpTable(p, n, 0, af, TCP_TABLE_OWNER_PID_ALL, 0)
            } else {
                GetExtendedUdpTable(p, n, 0, af, UDP_TABLE_OWNER_PID, 0)
            }
        };
        get(null_mut(), &mut bytes);
        if !(4..=64 * 1024 * 1024).contains(&bytes) {
            continue;
        }
        let mut buf = vec![0u32; (bytes as usize).div_ceil(4)];
        if get(buf.as_mut_ptr().cast(), &mut bytes) != 0 {
            continue;
        }
        let addr = |a: IpAddr, p: u32| SocketAddr::new(a, u16::from_be(p as u16));
        let ipv4 = |v: u32| IpAddr::from(v.to_ne_bytes());
        macro_rules! rows {
            ($tp:ty) => {{
                let n = buf[0] as usize;
                if n * size_of::<$tp>() > (buf.len() - 1) * 4 {
                    continue;
                }
                unsafe { std::slice::from_raw_parts(buf.as_ptr().add(1).cast::<$tp>(), n) }
            }};
        }
        if tcp && af == 2 {
            for v in rows!(MIB_TCPROW_OWNER_PID) {
                out.push((
                    v.dwOwningPid,
                    addr(ipv4(v.dwLocalAddr), v.dwLocalPort),
                    (v.dwState != 2).then(|| addr(ipv4(v.dwRemoteAddr), v.dwRemotePort)),
                    Some(v.dwState),
                    tcp_counters(v),
                ))
            }
        } else if tcp {
            for v in rows!(MIB_TCP6ROW_OWNER_PID) {
                out.push((
                    v.dwOwningPid,
                    addr(v.ucLocalAddr.into(), v.dwLocalPort),
                    (v.dwState != 2).then(|| addr(v.ucRemoteAddr.into(), v.dwRemotePort)),
                    Some(v.dwState),
                    None,
                ))
            }
        } else if af == 2 {
            for v in rows!(MIB_UDPROW_OWNER_PID) {
                out.push((
                    v.dwOwningPid,
                    addr(ipv4(v.dwLocalAddr), v.dwLocalPort),
                    None,
                    None,
                    None,
                ))
            }
        } else {
            for v in rows!(MIB_UDP6ROW_OWNER_PID) {
                out.push((
                    v.dwOwningPid,
                    addr(v.ucLocalAddr.into(), v.dwLocalPort),
                    None,
                    None,
                    None,
                ))
            }
        }
    }
    out
}
fn adapters(d: &mut V) {
    unsafe {
        let mut t = null_mut();
        if GetIfTable2(&mut t) != 0 || t.is_null() {
            return;
        }
        for a in std::slice::from_raw_parts((*t).Table.as_ptr(), (*t).NumEntries as usize) {
            let name = text(&a.Alias);
            if let Some(row) = d["net"]
                .as_array_mut()
                .unwrap()
                .iter_mut()
                .find(|v| v["name"] == name)
            {
                row["physical"] = json!(a.InterfaceAndOperStatusFlags._bitfield & 1 != 0);
                row["status"] = json!(if a.OperStatus == 1 {
                    "Connected"
                } else {
                    "Disconnected"
                });
                row["drops"] = json!(a.InDiscards + a.OutDiscards);
                if a.TransmitLinkSpeed != u64::MAX && a.TransmitLinkSpeed > 0 {
                    row["speed"] = json!(a.TransmitLinkSpeed as f64 / 1e6);
                    if let (Some(x), Some(y)) = (row["rx"].as_f64(), row["tx"].as_f64()) {
                        row["usage"] = json!(x.max(y) * 800. / a.TransmitLinkSpeed as f64);
                    }
                }
            }
        }
        FreeMibTable(t.cast());
    }
}
fn thread_list(pid: u32) -> Vec<V> {
    let mut result = vec![];
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        if snap == INVALID_HANDLE_VALUE {
            return result;
        }
        let mut entry = THREADENTRY32 {
            dwSize: size_of::<THREADENTRY32>() as u32,
            ..Default::default()
        };
        let mut ok = Thread32First(snap, &mut entry);
        while ok != 0 {
            if entry.th32OwnerProcessID == pid {
                result.push(json!({"tid":entry.th32ThreadID,"priority":entry.tpBasePri}))
            }
            ok = Thread32Next(snap, &mut entry);
        }
        CloseHandle(snap);
    }
    result
}
pub fn details(pid: u32, info: &mut V) {
    info["threads"] = V::Array(thread_list(pid))
}
type SocketOwner = (u32, u64, SocketAddr, Option<SocketAddr>);
#[derive(Default)]
pub struct Native {
    previous: HashMap<SocketOwner, (u64, u64)>,
    last: Option<Instant>,
    units: Vec<V>,
    disks: HashMap<u32, DISK_PERFORMANCE>,
}
impl Native {
    pub fn invalidate(&mut self) {
        self.last = None;
    }
    pub fn fill(&mut self, d: &mut V, starts: &HashMap<u32, u64>, dt: Option<f64>) -> Vec<V> {
        performance(d);
        let mut windows: Vec<V> = vec![];
        unsafe {
            EnumWindows(Some(window), (&mut windows as *mut Vec<V>) as isize);
        }
        for w in &mut windows {
            let start = starts.get(&(w["pid"].as_u64().unwrap_or(0) as u32));
            w["start"] = json!(start);
            w["verified"] = json!(start.is_some())
        }
        d["windows"] = V::Array(windows);
        if self.last.is_none_or(|t| t.elapsed().as_secs() >= 5) {
            self.last = Some(Instant::now());
            match services() {
                Ok(u) => self.units = u,
                Err(e) => {
                    self.units.clear();
                    d["warnings"] = json!([e])
                }
            }
        }
        d["services"] = V::Array(self.units.clone());
        d["users"] = V::Array(sessions());
        adapters(d);
        let disks =
            crate::win_disks::disks(&mut self.disks, d["temperatures"].as_array_mut().unwrap());
        d["disks"] = V::Array(disks);
        let old = std::mem::take(&mut self.previous);
        let mut rows = vec![];
        let mut missing = false;
        for (pid, local, remote, state, counters) in links() {
            if state == Some(11) {
                continue;
            }
            let start = starts.get(&pid);
            let mut row = json!({"protocol":if state.is_some(){"TCP"}else{"UDP"},"local":local.ip().is_loopback()||remote.is_some_and(|r|r.ip().is_loopback()||r.ip()==local.ip()),"listening":state==Some(2),"owners":start.map(|s|vec![(pid,*s)])});
            if let (Some(&start), Some((rx, tx))) = (start, counters) {
                let key = (pid, start, local, remote);
                row["sent"] = json!(tx);
                row["received"] = json!(rx);
                if let Some(&(a, b)) = old.get(&key).filter(|(a, b)| *a <= rx && *b <= tx) {
                    row["rx"] = json!(super::rate(rx - a, dt));
                    row["tx"] = json!(super::rate(tx - b, dt))
                }
                self.previous.insert(key, (rx, tx));
            } else if state == Some(5) {
                missing = true
            }
            rows.push(row);
        }
        if missing {
            d["net_warning"] =
                json!("Some Windows TCP byte counters are unavailable. Socket counts are shown.")
        }
        rows
    }
}
pub fn action(r: &V) -> Result<V, String> {
    match r["op"].as_str(){
 Some("window")=>control_window(r),Some("arrange")=>arrange(r),Some("service")=>service_control(r),Some("session")=>session(r),
 Some("connections")=>Ok(V::Array(links().into_iter().map(|(pid,l,r,st,_)|json!({"protocol":if st.is_some(){"TCP"}else{"UDP"},"pid":pid,"local":l.to_string(),"remote":r.map(|s|s.to_string()),"status":st.map(|s|match s{2=>"Listen",5=>"Established",11=>"Time wait",_=>"TCP"})})).collect())),_=>Err("Unsupported command".into())
 }
}
fn performance(d: &mut V) {
    use windows_sys::Win32::System::ProcessStatus::{GetPerformanceInfo, PERFORMANCE_INFORMATION};
    let mut p = PERFORMANCE_INFORMATION::default();
    if unsafe { GetPerformanceInfo(&mut p, size_of::<PERFORMANCE_INFORMATION>() as u32) } == 0 {
        return;
    }
    for (k, count) in [
        ("Committed_AS", p.CommitTotal),
        ("CommitLimit", p.CommitLimit),
        ("Cache", p.SystemCache),
        ("KernelTotal", p.KernelTotal),
        ("KernelPaged", p.KernelPaged),
        ("KernelNonpaged", p.KernelNonpaged),
    ] {
        d["mem"][k] = json!(count * p.PageSize)
    }
    d["handles"] = json!(p.HandleCount);
    d["threads"] = json!(p.ThreadCount);
}
