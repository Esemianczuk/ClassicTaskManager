//! Optional, administrator-installed one-shot process helper. This binary has
//! no session, window, service, arbitrary command, shell or library loader API.
#[cfg(target_os = "linux")]
fn run() -> Result<(), String> {
    let raw = std::env::args_os().nth(1).ok_or("Expected one request")?;
    if std::env::args_os().len() != 2 || raw.len() > 65536 {
        return Err("Invalid request length".into());
    }
    let r: serde_json::Value =
        serde_json::from_str(raw.to_str().ok_or("Invalid encoding")?).map_err(|e| e.to_string())?;
    match r["op"].as_str() {
        Some("kill" | "kill_tree" | "terminate" | "suspend" | "resume" | "nice" | "affinity") => {
            ctm_core::linuxproc::action(&r).map(|_| ())
        }
        _ => Err("Unsupported operation".into()),
    }
}
#[cfg(target_os = "linux")]
fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1)
    }
}
#[cfg(not(target_os = "linux"))]
fn main() {
    std::process::exit(1)
}
