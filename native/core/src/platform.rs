//! Shared Windows and macOS inventory. Every OS action still requires a pinned identity.
use crate::portable_control as ctl;
use serde_json::{json, Value as V};
use std::{collections::HashMap, time::Instant};
use sysinfo::{Components, Disks, Networks, Pid, System, Users};
#[cfg(windows)]
#[path = "win32.rs"]
mod os;
#[cfg(target_os = "macos")]
#[path = "mac.rs"]
mod os;
#[derive(Default)]
pub struct Platform {
    cpu: crate::platform_cpu::History,
    system: System,
    users: Users,
    net: Networks,
    components: Components,
    last: Option<Instant>,
    os: os::Native,
    sequence: u32,
}
fn rate(n: u64, t: Option<f64>) -> Option<f64> {
    t.filter(|&v| v > 0.).map(|s| n as f64 / s)
}
fn command(p: &sysinfo::Process) -> String {
    let bytes = p
        .cmd()
        .iter()
        .map(|a| a.to_string_lossy())
        .collect::<Vec<_>>()
        .join("\0");
    crate::redact::safe_command(bytes.as_bytes())
}
fn volumes(d: &Disks) -> Vec<V> {
    d.iter().map(|v|{
 let total=v.total_space();let free=v.available_space();let used=total.saturating_sub(free);
 json!({"device":v.name().to_string_lossy(),"mount":v.mount_point().to_string_lossy(),"fs":v.file_system().to_string_lossy(),"total":total,"free":free,"used":used,"percent":(total>0).then(||used as f64*100./total as f64)})
}).collect()
}
impl Platform {
    pub fn invalidate(&mut self) {
        self.os.invalidate();
        self.sequence = 0;
    }
    pub fn sample(&mut self) -> (V, Vec<V>) {
        let now = Instant::now();
        let dt = self
            .last
            .replace(now)
            .map(|old| now.duration_since(old).as_secs_f64());
        self.system.refresh_all();
        self.net.refresh(true);
        self.components.refresh(true);

        if self.sequence.is_multiple_of(30) {
            self.users.refresh()
        }
        self.sequence = self.sequence.wrapping_add(1);
        let s = &self.system;
        let cpus = s.cpus();
        let count = cpus.len().max(1);
        let mut cpu = vec![json!([dt.map(|_| s.global_cpu_usage()), null])];
        cpu.extend(
            cpus.iter()
                .map(|c| json!([dt.map(|_| c.cpu_usage()), null])),
        );
        self.cpu.overlay(&mut cpu);
        let ghz: Vec<_> = cpus
            .iter()
            .map(|c| c.frequency())
            .map(|f| (f > 0).then_some(f as f64 / 1000.))
            .collect();
        let protected = ctl::protected();
        let mut tasks = vec![];
        let mut starts = HashMap::new();
        for (pid, p) in s.processes() {
            let id = pid.as_u32();
            let usage = p.disk_usage();
            let mut extra = ctl::metrics(id);
            let start = extra
                .as_object_mut()
                .and_then(|m| m.remove("start"))
                .and_then(|v| v.as_u64())
                .filter(|us| us / 1_000_000 == p.start_time());
            if let Some(t) = start {
                starts.insert(id, t);
            }
            let user = p.user_id().and_then(|u| self.users.get_user_by_id(u));
            let mut row = json!({"pid":id,"ppid":p.parent().map(|v|v.as_u32()),"name":p.name().to_string_lossy(),"start":start,"started":p.start_time(),
    "cpu":dt.map(|_|p.cpu_usage()/count as f32),"rss":p.memory(),"vms":p.virtual_memory(),"status":p.status().to_string(),
    "time":p.accumulated_cpu_time()as f64/1000.,"exe":p.exe().map(|v|v.to_string_lossy()),"command":command(p),"user":user.map(|v|v.name()),"uid":os::uid(p),
    "kernel":id==0,"protected":protected.contains(&id)||start.is_none(),"session":p.session_id().map(|s|s.as_u32()),
    "read":usage.total_read_bytes,"write":usage.total_written_bytes,"read_rate":rate(usage.read_bytes,dt),"write_rate":rate(usage.written_bytes,dt)});
            if let V::Object(attrs) = extra {
                row.as_object_mut().unwrap().extend(attrs);
            }
            tasks.push(row);
        }
        let net=self.net.iter().map(|(name,v)|{
  let ips=v.ip_networks().iter().map(|a|a.addr.to_string()).collect::<Vec<_>>().join(", ");
  json!({"name":name,"received":v.total_received(),"sent":v.total_transmitted(),"tx":rate(v.transmitted(),dt),"rx":rate(v.received(),dt),
  "ip":ips,"physical":os::physical(name),"errors":v.total_errors_on_received()+v.total_errors_on_transmitted()})
 }).collect::<Vec<_>>();
        let temps=self.components.iter().filter_map(|t|{
    let c=t.temperature().filter(|n|*n>0.&&*n<=150.0)?;
    let label=t.label();let lower=label.to_lowercase();
    let kind=if lower.contains("cpu"){"cpu"}else if lower.contains("gpu"){"gpu"}else if lower.contains("dimm"){"memory"}else{"other"};
    if cfg!(target_os="macos")&&lower.ends_with(" tcal"){return None}
    Some(json!({"kind":kind,"name":label,"source":std::env::consts::OS,"celsius":c,"id":label}))
 }).collect::<Vec<_>>();
        let my_uid = s
            .process(Pid::from_u32(std::process::id()))
            .and_then(os::uid);
        let mut data = json!({"platform":std::env::consts::OS,"uid":my_uid,"uptime":System::uptime(),"cpu":cpu,"cpu_ids":(0..cpus.len()).collect::<Vec<_>>(),
 "cpu_model":cpus.first().map(|c|c.brand()),"ghz":ghz,"net":net,
 "mem":{"MemTotal":s.total_memory(),"MemFree":s.free_memory(),"MemAvailable":s.available_memory(),"InUse":s.used_memory(),"SwapTotal":s.total_swap(),"SwapUsed":s.used_swap(),"SwapFree":s.free_swap()},
 "services":[],"users":[],"warnings":[],"temperatures":temps,"windows":[],"window_error":"","net_warning":"","disks":[]});
        data["processes"] = V::Array(tasks);
        let sockets = self.os.fill(&mut data, &starts, dt);
        (data, sockets)
    }
}
pub fn action(r: &V) -> Result<V, String> {
    match r["op"].as_str().unwrap_or_default() {
        "connections" | "window" | "arrange" | "service" | "session" => os::action(r),
        "volumes" => Ok(V::Array(volumes(&Disks::new_with_refreshed_list()))),
        "files" | "details" => {
            let pid = r["pid"]
                .as_u64()
                .and_then(|i| i.try_into().ok())
                .ok_or("Missing process")?;
            let start = r["start"]
                .as_u64()
                .ok_or("No verified process start time")?;
            if ctl::start(pid) != Some(start) {
                return Err("Selected process changed".into());
            }
            let mut s = System::new();
            s.refresh_processes(
                sysinfo::ProcessesToUpdate::Some(&[Pid::from_u32(pid)]),
                true,
            );
            let p = s.process(Pid::from_u32(pid)).ok_or("Process exited")?;
            let mut info = json!({"cwd":p.cwd().map(|p|p.to_string_lossy()),"exe":p.exe().map(|p|p.to_string_lossy()),"command":command(p),"memory":{"VmRSS":p.memory(),"VmSize":p.virtual_memory()}});
            let section = r["section"].as_str();
            let want = if cfg!(windows) { "threads" } else { "files" };
            if r["op"] == "files" || section.is_none_or(|s| s == want) {
                os::details(pid, &mut info);
            }
            if ctl::start(pid) != Some(start) {
                return Err("Selected process changed".into());
            }
            if r["op"] == "files" {
                if info["files"].is_null() {
                    return Err("File list unavailable".into());
                }
                return Ok(info["files"].take());
            }
            Ok(info)
        }
        _ => ctl::action(r),
    }
}
