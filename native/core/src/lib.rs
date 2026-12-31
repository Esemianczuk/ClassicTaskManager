#[cfg(windows)]
mod win_disks;
use serde_json::{json, Value};
#[cfg(target_os = "linux")]
mod details;
mod ffi;
#[cfg(any(target_os = "linux", windows))]
mod gpu;
mod groups;
#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub mod linuxproc;
mod redact;
#[cfg(target_os = "linux")]
mod sensors;
#[cfg(target_os = "linux")]
mod services;
#[cfg(target_os = "linux")]
mod system;
#[cfg(target_os = "linux")]
mod x11;
#[cfg(target_os = "linux")]
use linux as platform;
#[cfg(target_os = "macos")]
mod mac_windows;
#[cfg(not(target_os = "linux"))]
mod platform;
#[cfg(not(target_os = "linux"))]
mod platform_cpu;
#[cfg(not(target_os = "linux"))]
mod portable_control;
#[derive(Default)]
pub struct Monitor {
    inner: platform::Platform,
    #[cfg(any(target_os = "linux", windows))]
    gpu: gpu::Gpu,
}
impl Monitor {
    pub fn new() -> Self {
        Self::default()
    }
    /// Request an immediate snapshot, including the slower service and session inventories.
    pub fn sample_force(&mut self) -> Value {
        self.inner.invalidate();
        self.sample()
    }
    pub fn sample(&mut self) -> Value {
        let (mut data, sockets) = self.inner.sample();
        #[cfg(any(target_os = "linux", windows))]
        let (mut devices, error) = self.gpu.sample();
        #[cfg(not(any(target_os = "linux", windows)))]
        let (mut devices, error) = (
            data["gpus"].take().as_array().cloned().unwrap_or_default(),
            String::new(),
        );
        let temps = data["temperatures"].as_array_mut().unwrap();
        for device in &devices {
            if let Some(c) = device["temp"].as_f64() {
                temps.push(json!({"kind":"gpu","id":format!("nvml:{}",device["index"]),"name":format!("GPU {}",device["index"]),"source":device["name"],"celsius":c}));
            }
        }
        temps.sort_by_key(|r| {
            (
                ["cpu", "gpu", "memory", "drive", "network", "board"]
                    .iter()
                    .position(|k| r["kind"] == *k)
                    .unwrap_or(6),
                r["id"].to_string(),
            )
        });
        groups::merge(&mut data, &mut devices, sockets);
        data["gpus"] = Value::Array(devices);
        data["gpu_error"] = json!(error);
        data
    }
}
pub fn action(req: &Value) -> Result<Value, String> {
    platform::action(req)
}
