use crate::{linuxproc, sensors, services, system};
use serde_json::{json, Value as V};
#[derive(Default)]
pub struct Platform {
    windows: crate::x11::Windows,
    system: system::System,
    procs: linuxproc::Processes,
    services: services::Services,
    sensors: sensors::Sensors,
}
impl Platform {
    pub fn invalidate(&mut self) {
        self.services.invalidate();
    }
    pub fn sample(&mut self) -> (V, Vec<V>) {
        let mut data = self.system.sample();
        let (tasks, sockets, warn) = self.procs.sample();
        data["processes"] = V::Array(tasks);
        data["net_warning"] = V::String(warn);
        self.services.fill(&mut data);
        data["temperatures"] = V::Array(self.sensors.sample(data["disks"].as_array_mut().unwrap()));
        let (windows, error) = match self.windows.sample() {
            Ok(w) => (w, String::new()),
            Err(e) => (vec![], e.to_string()),
        };
        data["windows"] = V::Array(windows);
        data["window_error"] = json!(error);
        (data, sockets)
    }
}
pub fn action(r: &V) -> Result<V, String> {
    match r["op"].as_str().unwrap_or_default() {
        "files" | "details" | "connections" | "volumes" => {
            crate::details::query(r).map_err(|e| e.to_string())
        }
        "window" | "arrange" => crate::x11::action(r).map_err(|e| e.to_string()),
        "session" | "service" => services::control(r).map_err(|e| e.to_string()),
        _ => linuxproc::action(r),
    }
}
