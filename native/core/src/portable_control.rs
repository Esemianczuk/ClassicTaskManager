//! Native control on macOS and Windows. The identity timestamp is Unix
//! microseconds (exact through both Qt and JSON), never whole seconds.
//! Requests contain data only. No shell parsing and no elevation.
use serde_json::Value;
use std::collections::HashSet;

#[cfg(target_os = "macos")]
mod mac;
#[cfg(windows)]
mod win;
#[cfg(target_os = "macos")]
use mac as api;
#[cfg(windows)]
use win as api;

#[cfg(any(windows, target_os = "macos"))]
mod common {
    use super::{api, HashSet, Value};
    use anyhow::{bail, ensure, Context, Result};
    use serde_json::json;
    use std::collections::HashMap;
    use std::time::{Duration, Instant};

    #[derive(Clone, Copy, Hash, PartialEq, Eq, Debug)]
    pub(super) struct Key {
        pub pid: u32,
        pub start: u64,
    }
    pub(super) struct Row {
        pub key: Key,
        pub parent: u32,
        pub name: String,
    }

    pub fn start(pid: u32) -> Option<u64> {
        api::start(pid).ok()
    }

    fn ancestors() -> Result<HashSet<u32>> {
        let mut excluded = HashSet::from([0, 1]);
        #[cfg(windows)]
        excluded.insert(4);
        let census = api::Census::new()?;
        let mut pid = std::process::id();
        while excluded.insert(pid) {
            let Some(parent) = census.parent(pid)? else {
                break;
            };
            pid = parent;
        }
        Ok(excluded)
    }

    pub fn protected() -> HashSet<u32> {
        ancestors().unwrap_or_else(|_| HashSet::from([0, 1, std::process::id()]))
    }

    fn family(root: Key) -> Result<Vec<Row>> {
        let census = api::Census::new()?;
        let leader = census.row(root.pid)?;
        ensure!(
            leader.key == root,
            "The selected process exited or was replaced."
        );
        let mut members = vec![leader];
        let mut seen = HashSet::from([root.pid]);
        let mut i = 0;
        while i < members.len() {
            let parent = members[i].key;
            for pid in census.children(parent.pid)? {
                if !seen.insert(pid) {
                    continue;
                }
                let row = census
                    .row(pid)
                    .with_context(|| format!("Could not verify child PID {pid}"))?;
                ensure!(
                    row.parent == parent.pid,
                    "The selected process family changed. Try again."
                );
                // A stale Windows parent ID can refer to an unrelated replacement.
                if row.key.start >= parent.start {
                    members.push(row);
                }
            }
            i += 1;
        }
        ensure!(
            api::start(root.pid)? == root.start,
            "The selected process changed during enumeration."
        );
        Ok(members)
    }

    fn kill_tree(root: Key, excluded: &HashSet<u32>) -> Result<usize> {
        let deadline = Instant::now() + Duration::from_secs(3);
        let mut held = HashMap::<Key, api::Target>::new();
        let mut order = vec![root];
        // Dropping a guard at any failed preflight restores only stops made
        // by this operation. Already stopped tasks keep their prior state.
        loop {
            ensure!(
                Instant::now() < deadline,
                "Tree did not stabilize. No kill signals sent."
            );
            for key in &order {
                ensure!(
                    !excluded.contains(&key.pid),
                    "A protected process is in the selected tree."
                );
                if held.contains_key(key) {
                    continue;
                }
                let mut target = api::Target::open(*key, "kill_tree")?;
                target
                    .suspend()
                    .with_context(|| format!("Could not pause PID {}", key.pid))?;
                held.insert(*key, target);
            }
            order = family(root)?.into_iter().map(|r| r.key).collect();
            if !order.iter().all(|k| held.contains_key(k)) {
                continue;
            }
            let mut ready = true;
            for key in &order {
                ready &= held.get(key).unwrap().stable()?;
            }
            if ready {
                break;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        let mut ended = 0;
        for key in order.iter().rev() {
            held.get_mut(key).unwrap().kill().with_context(|| {
                format!("Could not end PID {} after ending {ended} tasks", key.pid)
            })?;
            ended += 1;
        }
        Ok(ended)
    }
    fn run(req: &Value) -> Result<Value> {
        let pid = req["pid"]
            .as_u64()
            .and_then(|p| u32::try_from(p).ok())
            .filter(|p| *p > 0)
            .context("Invalid PID")?;
        let key = Key {
            pid,
            start: req["start"]
                .as_u64()
                .filter(|t| *t > 0)
                .context("No verified process start time.")?,
        };
        let op = req["op"].as_str().context("Missing process action")?;
        if op == "tree" {
            return Ok(Value::Array(
                family(key)?
                    .into_iter()
                    .map(|r| json!({"pid":r.key.pid,"start":r.key.start,"name":r.name}))
                    .collect(),
            ));
        }
        if op == "get_affinity" {
            return Ok(json!(api::Target::open(key, op)?.affinity()?));
        }
        let excluded = ancestors()?;
        ensure!(
            !excluded.contains(&pid),
            "Cannot modify the system, Task Manager or its ancestors."
        );
        if op == "kill_tree" {
            return Ok(json!({"count":kill_tree(key,&excluded)?}));
        }
        let mut target = api::Target::open(key, op)?;
        match op {
            "suspend" => {
                target.suspend()?;
                target.keep_stop();
            }
            "resume" => target.resume()?,
            "terminate" => target.terminate()?,
            "kill" => target.kill()?,
            "affinity" => {
                let cpus = req["value"]
                    .as_array()
                    .filter(|a| !a.is_empty())
                    .context("Select at least one logical CPU.")?;
                let ids = cpus
                    .iter()
                    .map(|v| {
                        v.as_u64()
                            .and_then(|x| u32::try_from(x).ok())
                            .context("Invalid CPU number")
                    })
                    .collect::<Result<Vec<_>>>()?;
                target.set_affinity(&ids)?;
            }
            "nice" => {
                let level = req["value"]
                    .as_i64()
                    .filter(|n| (-20..=19).contains(n))
                    .context("Choose a priority between -20 and 19.")?;
                target.priority(level as i32)?;
            }
            _ => bail!("Unknown process action."),
        }
        Ok(json!({"count":1}))
    }
    pub fn action(req: &Value) -> Result<Value, String> {
        run(req).map_err(|e| format!("{e:#}"))
    }
}
#[cfg(any(windows, target_os = "macos"))]
pub use common::{action, protected, start};
#[cfg(not(any(windows, target_os = "macos")))]
pub fn start(_: u32) -> Option<u64> {
    None
}
#[cfg(not(any(windows, target_os = "macos")))]
pub fn protected() -> HashSet<u32> {
    HashSet::from([0, 1, std::process::id()])
}
#[cfg(not(any(windows, target_os = "macos")))]
pub fn action(_: &Value) -> Result<Value, String> {
    Err("Process control is unavailable on this platform.".into())
}

#[cfg(all(test, any(windows, target_os = "macos")))]
mod tests {
    use super::*;
    use serde_json::json;
    use std::{
        process::{Child, Command, Stdio},
        time::Duration,
    };
    struct ChildGuard(Child);
    impl Drop for ChildGuard {
        fn drop(&mut self) {
            if self.0.try_wait().ok().flatten().is_none() {
                let _ = self.0.kill();
                let _ = self.0.wait();
            }
        }
    }

    #[test]
    fn worker() {
        if std::env::var_os("CTM_CONTROL_TEST_CHILD").is_some() {
            std::thread::sleep(Duration::from_secs(15));
        }
    }

    #[test]
    fn can_only_control_a_live_verified_child() {
        assert!(protected().contains(&std::process::id()));
        assert!(protected().contains(&1));
        let mut command = Command::new(std::env::current_exe().unwrap());
        command
            .args(["--exact", "portable_control::tests::worker"])
            .env("CTM_CONTROL_TEST_CHILD", "yes");
        let mut child = ChildGuard(
            command
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .spawn()
                .unwrap(),
        );
        std::thread::sleep(Duration::from_millis(250));
        assert!(child.0.try_wait().unwrap().is_none());
        let pid = child.0.id();
        let tick = start(pid).expect("Expected high-resolution child identity");
        let req = |op: &str| json!({"op":op,"pid":pid,"start":tick});
        let stale = json!({"op":"suspend","pid":pid,"start":tick+1});
        assert!(action(&stale).is_err());
        let preview = action(&req("tree")).unwrap();
        assert_eq!(preview[0]["pid"], pid);
        assert_eq!(preview[0]["start"], tick);
        action(&req("suspend")).unwrap();
        action(&req("resume")).unwrap();
        let mut priority = req("nice");
        priority["value"] = json!(5);
        action(&priority).unwrap();
        #[cfg(target_os = "macos")]
        assert!(action(&req("get_affinity")).is_err());
        #[cfg(windows)]
        if unsafe { windows_sys::Win32::System::Threading::GetActiveProcessorGroupCount() } == 1 {
            let mask = action(&req("get_affinity")).unwrap();
            assert!(!mask.as_array().unwrap().is_empty());
            let mut change = req("affinity");
            change["value"] = mask;
            action(&change).unwrap();
        }
        action(&req("kill_tree")).unwrap();
        child.0.wait().unwrap();
        assert!(action(&req("tree")).is_err());
    }
}

pub fn metrics(pid: u32) -> Value {
    #[cfg(any(windows, target_os = "macos"))]
    {
        api::metrics(pid)
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        let _ = pid;
        serde_json::json!({})
    }
}
