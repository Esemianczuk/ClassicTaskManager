//! NVML is optional and dynamically loaded. No compute context is created.
use nvml_wrapper::{
    enum_wrappers::device::{Clock, TemperatureSensor},
    enums::device::UsedGpuMemory,
    Nvml,
};
use serde_json::{json, Value as V};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
#[derive(Default)]
pub struct Gpu {
    driver: Option<Nvml>,
    retry: Option<Instant>,
    error: String,
}
fn pct(x: u32) -> Option<u32> {
    (x <= 100).then_some(x)
}
impl Gpu {
    pub fn sample(&mut self) -> (Vec<V>, String) {
        if self.driver.is_none()
            && self
                .retry
                .is_none_or(|last| last.elapsed() > Duration::from_secs(10))
        {
            self.retry = Some(Instant::now());
            match Nvml::init() {
                Ok(n) => self.driver = Some(n),
                Err(e) => self.error = e.to_string(),
            }
        }
        let Some(n) = &self.driver else {
            return (vec![], self.error.clone());
        };
        let count = match n.device_count() {
            Ok(count) => count,
            Err(e) => {
                self.driver = None;
                self.error = e.to_string();
                return (vec![], self.error.clone());
            }
        };
        let mut warnings = vec![];
        let mut gpus = vec![];
        let driver = n.sys_driver_version().ok();
        for i in 0..count {
            let dev = match n.device_by_index(i) {
                Ok(d) => d,
                Err(e) => {
                    warnings.push(e.to_string());
                    continue;
                }
            };
            let mut contexts = json!({});
            for (kind, entries) in [
                ("C", dev.running_compute_processes()),
                ("G", dev.running_graphics_processes()),
            ] {
                let entries = match entries {
                    Ok(v) => v,
                    Err(e) => {
                        warnings.push(format!("GPU {i} {kind} clients: {e}"));
                        continue;
                    }
                };
                for p in entries.into_iter().filter(|p| p.pid > 0) {
                    let row = &mut contexts[p.pid.to_string()];
                    if row.is_null() {
                        *row = json!({"type":kind,"name":format!("PID {}",p.pid)})
                    } else if row["type"] != kind {
                        row["type"] = json!("C+G")
                    }
                    if let UsedGpuMemory::Used(bytes) = p.used_gpu_memory {
                        row["used"] = json!(bytes.max(row["used"].as_u64().unwrap_or(0)));
                    }
                }
            }
            let us = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_micros() as u64;
            if let Ok(mut readings) = dev.process_utilization_stats(us.saturating_sub(1_000_000)) {
                readings.sort_by_key(|v| v.timestamp);
                for s in readings {
                    if let Some(p) = contexts.get_mut(s.pid.to_string()) {
                        for (k, v) in [
                            ("gpu", s.sm_util),
                            ("memory", s.mem_util),
                            ("encoder", s.enc_util),
                            ("decoder", s.dec_util),
                        ] {
                            p[k] = json!(pct(v))
                        }
                    }
                }
            }
            let mem = dev.memory_info().ok();
            let util = dev.utilization_rates().ok();
            let limit = dev
                .enforced_power_limit()
                .or_else(|_| dev.power_management_limit())
                .ok();
            gpus.push(json!({"index":i,"name":dev.name().unwrap_or_else(|_|format!("NVIDIA GPU {i}")),"driver":driver,
   "uuid":dev.uuid().ok(),"bus":dev.pci_info().ok().map(|x|x.bus_id),
   "total":mem.as_ref().map(|x|x.total),"free":mem.as_ref().map(|x|x.free),"reserved":mem.as_ref().map(|x|x.reserved),"used":mem.as_ref().map(|x|x.used),
   "gpu":util.as_ref().and_then(|x|pct(x.gpu)),"memory":util.as_ref().and_then(|x|pct(x.memory)),
   "encoder":dev.encoder_utilization().ok().and_then(|x|pct(x.utilization)),
   "decoder":dev.decoder_utilization().ok().and_then(|x|pct(x.utilization)),
   "temp":dev.temperature(TemperatureSensor::Gpu).ok().filter(|x|*x>0&&*x<=150),"fan":dev.fan_speed(0).ok(),
   "watts":dev.power_usage().ok().map(|n|n as f64/1000.),"limit":limit.map(|n|n as f64/1000.),
   "pstate":dev.performance_state().ok().map(|p|p as u32).filter(|v|*v<16),
   "core_clock":dev.clock_info(Clock::Graphics).ok(),"mem_clock":dev.clock_info(Clock::Memory).ok(),
   "max_core_clock":dev.max_clock_info(Clock::Graphics).ok(),"max_mem_clock":dev.max_clock_info(Clock::Memory).ok(),
   "pcie_gen":dev.current_pcie_link_gen().ok(),"pcie_width":dev.current_pcie_link_width().ok(),"processes":contexts}));
        }
        (gpus, warnings.join(" "))
    }
}
