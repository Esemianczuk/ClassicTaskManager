//! Read cached systemd and logind properties. Revalidate before session actions.
use dbus::{
    blocking::{stdintf::org_freedesktop_dbus::Properties, Connection},
    Path,
};
use serde_json::{json, Value as V};
use std::time::{Duration, Instant};
const TIMEOUT: Duration = Duration::from_secs(2);
const SYSTEMD: &str = "org.freedesktop.systemd1";
const LOGIND: &str = "org.freedesktop.login1";
fn bus(scope: &str) -> Result<Connection, dbus::Error> {
    if scope == "User" {
        Connection::new_session()
    } else {
        Connection::new_system()
    }
}
fn title(s: &str) -> String {
    s.chars()
        .next()
        .map(|c| c.to_uppercase().to_string() + &s[c.len_utf8()..])
        .unwrap_or_default()
}
type Unit = (
    String,
    String,
    String,
    String,
    String,
    String,
    Path<'static>,
    u32,
    String,
    Path<'static>,
);
fn units(scope: &str) -> Result<Vec<V>, dbus::Error> {
    let conn = bus(scope)?;
    let proxy = conn.with_proxy(SYSTEMD, "/org/freedesktop/systemd1", TIMEOUT);
    let (units,): (Vec<Unit>,) =
        proxy.method_call("org.freedesktop.systemd1.Manager", "ListUnits", ())?;
    let mut rows = vec![];
    for (unit, description, _, active, sub, _, path, _, _, _) in units {
        let Some(name) = unit.strip_suffix(".service") else {
            continue;
        };
        let pid = if active == "inactive" {
            None
        } else {
            conn.with_proxy(SYSTEMD, path, TIMEOUT)
                .get::<u32>("org.freedesktop.systemd1.Service", "MainPID")
                .ok()
                .filter(|i| *i > 0)
        };
        rows.push(json!({"name":name,"unit":unit,"description":description,"scope":scope,"active":active,"status":if sub=="dead"{"Stopped".to_string()}else{title(&sub)},"pid":pid}));
    }
    Ok(rows)
}
type Session = (String, u32, String, String, Path<'static>);
fn sessions() -> Result<Vec<V>, dbus::Error> {
    let conn = Connection::new_system()?;
    let proxy = conn.with_proxy(LOGIND, "/org/freedesktop/login1", TIMEOUT);
    let (list,): (Vec<Session>,) =
        proxy.method_call("org.freedesktop.login1.Manager", "ListSessions", ())?;
    let mut rows = vec![];
    for (sid, uid, user, seat, path) in list {
        let Ok(props) = conn
            .with_proxy(LOGIND, path, TIMEOUT)
            .get_all("org.freedesktop.login1.Session")
        else {
            continue;
        };
        let text = |k: &str| props.get(k).and_then(|v| v.0.as_str()).unwrap_or("");
        let number = |k: &str| props.get(k).and_then(|v| v.0.as_u64());
        let client = ["RemoteHost", "Display", "TTY"]
            .into_iter()
            .map(text)
            .find(|v| !v.is_empty())
            .unwrap_or("Local");
        rows.push(json!({"sid":sid,"uid":uid,"name":user,"seat":seat,"client":client,"leader":number("Leader"),
   "kind":text("Type"),"status":title(text("State")),"started":number("Timestamp").map(|v|v as f64/1e6)}))
    }
    Ok(rows)
}
#[derive(Default)]
pub struct Services {
    last: Option<Instant>,
    units: Vec<V>,
    users: Vec<V>,
    warnings: Vec<String>,
}
impl Services {
    pub fn invalidate(&mut self) {
        self.last = None;
    }
    pub fn fill(&mut self, d: &mut V) {
        if self
            .last
            .is_none_or(|i| i.elapsed() >= Duration::from_secs(5))
        {
            self.last = Some(Instant::now());
            self.warnings.clear();
            self.units.clear();
            self.users.clear();
            for scope in ["System", "User"] {
                match units(scope) {
                    Ok(list) => self.units.extend(list),
                    Err(e) => self.warnings.push(format!("{scope} services: {e}")),
                }
            }
            match sessions() {
                Ok(list) => self.users = list,
                Err(e) => self.warnings.push(e.to_string()),
            }
        }
        d["services"] = V::Array(self.units.clone());
        d["users"] = V::Array(self.users.clone());
        d["warnings"] = json!(self.warnings)
    }
}
pub fn control(r: &V) -> anyhow::Result<V> {
    let cmd = r["action"].as_str().unwrap_or_default();
    if r["op"] == "session" {
        let sid = &r["sid"];
        anyhow::ensure!(
            sessions()?.iter().any(|s| s["sid"] == *sid
                && s["leader"].is_number()
                && s["leader"] == r["leader"]
                && s["started"]
                    .as_f64()
                    .zip(r["started"].as_f64())
                    .is_some_and(|(a, b)| (a - b).abs() < 0.000001)),
            "Session changed. Refresh and select again."
        );
        let method = match cmd {
            "activate" => "ActivateSession",
            "lock-session" => "LockSession",
            "terminate-session" => "TerminateSession",
            _ => anyhow::bail!("Invalid session command"),
        };
        let conn = Connection::new_system()?;
        let _: () = conn
            .with_proxy(LOGIND, "/org/freedesktop/login1", TIMEOUT)
            .method_call(
                "org.freedesktop.login1.Manager",
                method,
                (sid.as_str().unwrap_or(""),),
            )?;
    } else {
        let method = match cmd {
            "start" => "StartUnit",
            "stop" => "StopUnit",
            "restart" => "RestartUnit",
            _ => anyhow::bail!("Invalid service command"),
        };
        let scope = r["scope"].as_str().unwrap_or_default();
        anyhow::ensure!(matches!(scope, "User" | "System"), "Unknown service scope");
        let name = r["name"].as_str().unwrap_or_default();
        anyhow::ensure!(
            !name.is_empty() && !name.contains(['\0', '/']),
            "Invalid service"
        );
        let conn = bus(scope)?;
        if cmd != "start" {
            let manager = conn.with_proxy(SYSTEMD, "/org/freedesktop/systemd1", TIMEOUT);
            let (path,): (Path<'static>,) = manager.method_call(
                "org.freedesktop.systemd1.Manager",
                "GetUnit",
                (format!("{name}.service"),),
            )?;
            let unit = conn.with_proxy(SYSTEMD, path, TIMEOUT);
            let active: String = unit.get("org.freedesktop.systemd1.Unit", "ActiveState")?;
            let pid = unit.get::<u32>("org.freedesktop.systemd1.Service", "MainPID")?;
            anyhow::ensure!(
                r["active"] == active && r["pid"].as_u64().unwrap_or(0) == pid as u64,
                "Service identity changed. Refresh and select again."
            );
        }
        let _: (Path<'static>,) = conn
            .with_proxy(SYSTEMD, "/org/freedesktop/systemd1", TIMEOUT)
            .method_call(
                "org.freedesktop.systemd1.Manager",
                method,
                (format!("{name}.service"), "replace"),
            )?;
    }
    Ok(json!({}))
}
