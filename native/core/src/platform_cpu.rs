//! Derive total and kernel CPU usage from the same interval on each platform.
use serde_json::{json, Value};
#[derive(Default)]
pub struct History(Vec<[u64; 3]>);
impl History {
    pub fn overlay(&mut self, out: &mut [Value]) {
        let Some(now) = times(out.len().saturating_sub(1)) else {
            self.0.clear();
            return;
        };
        let before = std::mem::replace(&mut self.0, now);
        if self.0.len() != before.len() || self.0.len() + 1 != out.len() {
            return;
        }
        let mut all = [0u64; 3];
        for (i, (new, old)) in self.0.iter().zip(before).enumerate() {
            if (0..3).any(|k| new[k] < old[k]) {
                return;
            }
            let mut delta = [0; 3];
            for j in 0..3 {
                delta[j] = new[j] - old[j];
                all[j] += delta[j];
            }
            if let Some(pair) = point(delta) {
                out[i + 1] = pair
            }
        }
        if let Some(pair) = point(all) {
            out[0] = pair
        }
    }
}
fn point([user, kernel, idle]: [u64; 3]) -> Option<Value> {
    let total = (user + kernel + idle) as f64;
    (total > 0.).then(|| {
        json!([
            (user + kernel) as f64 * 100. / total,
            kernel as f64 * 100. / total
        ])
    })
}
#[cfg(windows)]
fn times(n: usize) -> Option<Vec<[u64; 3]>> {
    use windows_sys::{
        Wdk::System::SystemInformation::{
            NtQuerySystemInformation, SystemProcessorPerformanceInformation,
        },
        Win32::System::WindowsProgramming::SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION as Info,
    };
    let mut counters = vec![Info::default(); n];
    let mut used = 0;
    let bytes = u32::try_from(std::mem::size_of_val(&counters[..])).ok()?;
    // NT's KernelTime includes idle ticks.
    if n == 0
        || unsafe {
            NtQuerySystemInformation(
                SystemProcessorPerformanceInformation,
                counters.as_mut_ptr().cast(),
                bytes,
                &mut used,
            )
        } < 0
        || used != bytes
    {
        return None;
    }
    counters
        .iter()
        .map(|c| {
            Some([
                c.UserTime.try_into().ok()?,
                (c.KernelTime - c.IdleTime).try_into().ok()?,
                c.IdleTime.try_into().ok()?,
            ])
        })
        .collect()
}
#[cfg(target_os = "macos")]
#[allow(deprecated)] // libc retains the Mach host and task APIs pending a stable replacement.
fn times(n: usize) -> Option<Vec<[u64; 3]>> {
    use libc::*;
    extern "C" {
        fn mach_port_deallocate(task: mach_port_t, name: mach_port_t) -> kern_return_t;
    }
    let (mut cores, mut count, mut ptr) = (0, 0, std::ptr::null_mut());
    // Mach returns one allocated, four-counter block per CPU. Release both
    // the temporary host send right and the returned VM region on every poll.
    unsafe {
        let host = mach_host_self();
        let task = mach_task_self();
        let result = host_processor_info(
            host,
            PROCESSOR_CPU_LOAD_INFO,
            &mut cores,
            &mut ptr,
            &mut count,
        );
        mach_port_deallocate(task, host);
        if result != 0 || ptr.is_null() {
            return None;
        }
        let values = std::slice::from_raw_parts(ptr.cast::<u32>(), count as usize);
        let out = (cores as usize == n && count as usize == n * 4).then(|| {
            values
                .chunks_exact(4)
                .map(|r| [r[0] as u64 + r[3] as u64, r[1] as u64, r[2] as u64])
                .collect()
        });
        vm_deallocate(
            task,
            ptr as vm_address_t,
            std::mem::size_of_val(values) as vm_size_t,
        );
        out
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn consistent_interval() {
        assert_eq!(point([2, 3, 5]), Some(json!([50.0, 30.0])));
        assert_eq!(point([0, 0, 0]), None);
    }
}
