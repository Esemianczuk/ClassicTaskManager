//! WindowServer metadata and opt-in macOS Accessibility actions. No screen
//! images are captured. Only the user's explicit action accesses AX.
//! CGDisplay bounds and AX positions/sizes use logical points on Retina.
use crate::portable_control;
use anyhow::{bail, ensure, Context, Result};
use core_foundation::{
    array::CFArray,
    base::{CFType, CFTypeID, CFTypeRef, TCFType},
    boolean::CFBoolean,
    dictionary::{CFDictionary, CFDictionaryGetValue},
    number::CFNumber,
    string::{CFString, CFStringRef},
};
use core_graphics::{
    display::CGDisplay,
    geometry::{CGPoint, CGRect, CGSize},
    window::*,
};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet},
    ffi::c_void,
    ptr,
    sync::{LazyLock, Mutex},
};

#[link(name = "ApplicationServices", kind = "framework")]
extern "C" {
    fn AXIsProcessTrusted() -> u8;
    fn AXUIElementCreateApplication(pid: i32) -> CFTypeRef;
    fn AXUIElementGetTypeID() -> CFTypeID;
    fn AXUIElementGetPid(element: CFTypeRef, pid: *mut i32) -> i32;
    fn AXUIElementCopyAttributeValue(
        element: CFTypeRef,
        key: CFStringRef,
        out: *mut CFTypeRef,
    ) -> i32;
    fn AXUIElementSetAttributeValue(element: CFTypeRef, key: CFStringRef, value: CFTypeRef) -> i32;
    fn AXUIElementPerformAction(element: CFTypeRef, action: CFStringRef) -> i32;
    fn AXUIElementSetMessagingTimeout(element: CFTypeRef, timeout: f32) -> i32;
    fn AXValueGetTypeID() -> CFTypeID;
    fn AXValueGetValue(value: CFTypeRef, kind: u32, out: *mut c_void) -> u8;
    fn AXValueCreate(kind: u32, bytes: *const c_void) -> CFTypeRef;
}
type Id = (u32, u64, u32);
static RESTORE: LazyLock<Mutex<HashMap<Id, CGRect>>> = LazyLock::new(|| Mutex::new(HashMap::new()));
struct Row {
    pid: u32,
    xid: u32,
    bounds: CGRect,
    app: String,
    title: Option<String>,
}

fn field(dict: &CFDictionary, key: CFStringRef) -> Option<CFType> {
    let ptr = unsafe { CFDictionaryGetValue(dict.as_concrete_TypeRef(), key.cast()) };
    (!ptr.is_null()).then(|| unsafe { CFType::wrap_under_get_rule(ptr) })
}
fn windows() -> Result<Vec<Row>> {
    let array = copy_window_info(
        kCGWindowListOptionAll | kCGWindowListExcludeDesktopElements,
        kCGNullWindowID,
    )
    .context("No macOS WindowServer session is available.")?;
    let mut rows = vec![];
    for item in &array {
        let Some(d) = unsafe { CFType::wrap_under_get_rule(*item) }.downcast::<CFDictionary>()
        else {
            continue;
        };
        let number = |key| field(&d, key)?.downcast::<CFNumber>()?.to_i64();
        let text = |key| {
            field(&d, key)?
                .downcast::<CFString>()
                .map(|s| s.to_string())
                .filter(|s| !s.is_empty())
        };
        // Normal layer application windows only. Exclude menu bars, floating
        // controls and invisible bookkeeping windows.
        if number(unsafe { kCGWindowLayer }) != Some(0) {
            continue;
        }
        let Some(pid) = number(unsafe { kCGWindowOwnerPID })
            .and_then(|n| u32::try_from(n).ok())
            .filter(|p| *p > 0)
        else {
            continue;
        };
        let Some(xid) = number(unsafe { kCGWindowNumber }).and_then(|n| u32::try_from(n).ok())
        else {
            continue;
        };
        let Some(bounds) = field(&d, unsafe { kCGWindowBounds })
            .and_then(|v| v.downcast::<CFDictionary>())
            .and_then(|d| CGRect::from_dict_representation(&d))
        else {
            continue;
        };
        if bounds.size.width <= 1. || bounds.size.height <= 1. {
            continue;
        }
        let Some(app) = text(unsafe { kCGWindowOwnerName }) else {
            continue;
        };
        let title = text(unsafe { kCGWindowName });
        rows.push(Row {
            pid,
            xid,
            app,
            title,
            bounds,
        });
    }
    Ok(rows)
}
pub fn list(starts: &HashMap<u32, u64>) -> Result<Vec<V>, String> {
    let rows = windows().map_err(|e| e.to_string())?;
    Ok(rows
        .into_iter()
        .map(|r| {
            let start = starts
                .get(&r.pid)
                .copied()
                .filter(|tick| portable_control::start(r.pid) == Some(*tick));
            // Without permission to see a title, display the owner name. Being
            // offscreen alone does not establish that a window is minimized.
            json!({"xid":r.xid,"pid":r.pid,"start":start,"verified":start.is_some(),
               "app":r.app,"title":r.title.as_ref().unwrap_or(&r.app),"status":"Running"})
        })
        .collect())
}

fn validate<'a>(r: &V, rows: &'a [Row]) -> Result<(Id, &'a Row)> {
    let row = rows
        .iter()
        .find(|row| r["xid"] == row.xid && r["pid"] == row.pid)
        .context("The selected window closed or its owner changed.")?;
    let start = r["start"].as_u64().context("No verified window owner.")?;
    ensure!(
        r["verified"] != false && portable_control::start(row.pid) == Some(start),
        "The window's owner changed."
    );
    Ok(((row.pid, start, row.xid), row))
}

fn get(element: &CFType, name: &str) -> Option<CFType> {
    let mut out = ptr::null();
    let code = unsafe {
        AXUIElementCopyAttributeValue(
            element.as_CFTypeRef(),
            CFString::new(name).as_concrete_TypeRef(),
            &mut out,
        )
    };
    if code != 0 || out.is_null() {
        return None;
    }
    Some(unsafe { CFType::wrap_under_create_rule(out) })
}
fn set(element: &CFType, name: &str, value: &CFType) -> Result<()> {
    let code = unsafe {
        AXUIElementSetAttributeValue(
            element.as_CFTypeRef(),
            CFString::new(name).as_concrete_TypeRef(),
            value.as_CFTypeRef(),
        )
    };
    ensure!(code == 0, "Application declined {name} (AX error {code}).");
    Ok(())
}
fn flag(element: &CFType, name: &str, value: bool) -> Result<()> {
    set(element, name, &CFBoolean::from(value).as_CFType())
}
fn press(element: &CFType, action: &str) -> Result<()> {
    let code = unsafe {
        AXUIElementPerformAction(
            element.as_CFTypeRef(),
            CFString::new(action).as_concrete_TypeRef(),
        )
    };
    ensure!(
        code == 0,
        "Application declined {action} (AX error {code})."
    );
    Ok(())
}
fn valid(element: &CFType, pid: u32) -> bool {
    let mut owner = 0;
    unsafe {
        element.type_of() == AXUIElementGetTypeID()
            && AXUIElementGetPid(element.as_CFTypeRef(), &mut owner) == 0
            && owner as u32 == pid
    }
}

fn rect(element: &CFType) -> Option<CGRect> {
    let pos = get(element, "AXPosition")?;
    let size = get(element, "AXSize")?;
    let mut result = CGRect::default();
    // AXValueType 1 and 2 correspond to CGPoint and CGSize, respectively.
    unsafe {
        if pos.type_of() != AXValueGetTypeID() || size.type_of() != AXValueGetTypeID() {
            return None;
        }
        if AXValueGetValue(
            pos.as_CFTypeRef(),
            1,
            (&mut result.origin as *mut CGPoint).cast(),
        ) == 0
            || AXValueGetValue(
                size.as_CFTypeRef(),
                2,
                (&mut result.size as *mut CGSize).cast(),
            ) == 0
        {
            return None;
        }
    }
    Some(result)
}
fn place(element: &CFType, frame: CGRect) -> Result<()> {
    let point = unsafe { AXValueCreate(1, (&frame.origin as *const CGPoint).cast()) };
    ensure!(!point.is_null(), "Cannot create an AX position.");
    let point = unsafe { CFType::wrap_under_create_rule(point) };
    let size = unsafe { AXValueCreate(2, (&frame.size as *const CGSize).cast()) };
    ensure!(!size.is_null(), "Cannot create an AX size.");
    let size = unsafe { CFType::wrap_under_create_rule(size) };
    set(element, "AXPosition", &point)?;
    set(element, "AXSize", &size)?;
    set(element, "AXPosition", &point)
}
fn same(a: CGRect, b: CGRect) -> bool {
    (a.origin.x - b.origin.x).abs() < 1.
        && (a.origin.y - b.origin.y).abs() < 1.
        && (a.size.width - b.size.width).abs() < 1.
        && (a.size.height - b.size.height).abs() < 1.
}
fn display(frame: CGRect) -> CGRect {
    let mut best = (0., CGDisplay::main().bounds());
    for id in CGDisplay::active_displays().unwrap_or_default() {
        let d = CGDisplay::new(id).bounds();
        let w = (d.origin.x + d.size.width).min(frame.origin.x + frame.size.width)
            - d.origin.x.max(frame.origin.x);
        let h = (d.origin.y + d.size.height).min(frame.origin.y + frame.size.height)
            - d.origin.y.max(frame.origin.y);
        let area = w.max(0.) * h.max(0.);
        if area > best.0 {
            best = (area, d)
        }
    }
    best.1
}

struct Target {
    key: Id,
    app: CFType,
    window: CFType,
    frame: CGRect,
}
impl Target {
    fn resolve(key: Id, row: &Row, rows: &[Row]) -> Result<Self> {
        // AXIsProcessTrusted() never requests or prompts for permissions.
        ensure!(
            unsafe { AXIsProcessTrusted() } != 0,
            "Window actions require Accessibility access in System Settings."
        );
        let raw = unsafe { AXUIElementCreateApplication(key.0 as i32) };
        ensure!(!raw.is_null(), "Could not access this application.");
        let app = unsafe { CFType::wrap_under_create_rule(raw) };
        unsafe {
            AXUIElementSetMessagingTimeout(app.as_CFTypeRef(), 0.5);
        }
        let candidates = get(&app, "AXWindows")
            .and_then(|v| v.downcast::<CFArray>())
            .context("The application did not expose its windows.")?;
        let mut matches = vec![];
        for ptr in &candidates {
            let win = unsafe { CFType::wrap_under_get_rule(*ptr) };
            if !valid(&win, key.0) {
                continue;
            }
            let Some(frame) = rect(&win) else { continue };
            if !same(frame, row.bounds) {
                continue;
            }
            // Accessibility has no universal public Quartz ID property.
            // Require agreement in both directions. Never pick the first
            // window merely because it belongs to the same process.
            let title = get(&win, "AXTitle")
                .and_then(|v| v.downcast::<CFString>())
                .map(|s| s.to_string())
                .filter(|s| !s.is_empty());
            if row.title.is_some() && title.is_some() && row.title != title {
                continue;
            }
            let compatible = |w: &&Row| {
                w.pid == row.pid
                    && same(w.bounds, frame)
                    && (w.title.is_none() || title.is_none() || w.title == title)
            };
            if rows.iter().filter(compatible).count() != 1 {
                continue;
            }
            matches.push((win, frame));
        }
        ensure!(
            matches.len() == 1,
            "The selected window could not be matched uniquely. Refresh and try again."
        );
        let (window, frame) = matches.pop().unwrap();
        Ok(Self {
            key,
            app,
            window,
            frame,
        })
    }
    fn check(&self) -> Result<()> {
        ensure!(
            valid(&self.window, self.key.0)
                && portable_control::start(self.key.0) == Some(self.key.1),
            "The window owner changed."
        );
        Ok(())
    }
    fn unminimize(&self) -> Result<()> {
        if get(&self.window, "AXMinimized") == Some(CFBoolean::true_value().as_CFType()) {
            flag(&self.window, "AXMinimized", false)?;
        }
        Ok(())
    }
    fn remember(&self) {
        let mut cache = RESTORE.lock().unwrap_or_else(|e| e.into_inner());
        if cache.len() > 512 {
            cache.clear();
        }
        cache.entry(self.key).or_insert(self.frame);
    }
    fn command(&self, cmd: &str) -> Result<()> {
        self.check()?;
        match cmd {
            "close" => {
                let button = get(&self.window, "AXCloseButton")
                    .context("This window has no close button.")?;
                ensure!(valid(&button, self.key.0), "Invalid window control.");
                press(&button, "AXPress")
            }
            "minimize" => flag(&self.window, "AXMinimized", true),
            "restore" => {
                self.unminimize()?;
                if get(&self.window, "AXFullScreen") == Some(CFBoolean::true_value().as_CFType()) {
                    flag(&self.window, "AXFullScreen", false)?;
                }
                let old = RESTORE
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .remove(&self.key);
                if let Some(bounds) = old {
                    place(&self.window, bounds)?;
                }
                Ok(())
            }
            "maximize" => {
                self.unminimize()?;
                self.remember();
                place(&self.window, display(self.frame))
            }
            "switch" | "front" => {
                self.unminimize()?;
                flag(&self.app, "AXFrontmost", true)?;
                press(&self.window, "AXRaise")
            }
            _ => bail!("Unknown window action."),
        }
    }
}

fn tile(mut d: CGRect, i: usize, count: usize, cmd: &str) -> CGRect {
    let (n, i) = (count as f64, i as f64);
    match cmd {
        "horizontal" => {
            let h = d.size.height;
            let dy = (i * h / n).floor();
            d.origin.y += dy;
            d.size.height = ((i + 1.) * h / n).floor() - dy;
        }
        "vertical" => {
            let w = d.size.width;
            let dx = (i * w / n).floor();
            d.origin.x += dx;
            d.size.width = ((i + 1.) * w / n).floor() - dx;
        }
        _ => {
            let step = (d.size.width.min(d.size.height) / (3. * (n - 1.).max(1.)))
                .floor()
                .min(30.);
            d.origin.x += i * step;
            d.origin.y += i * step;
            d.size.width -= (n - 1.) * step;
            d.size.height -= (n - 1.) * step;
        }
    }
    d
}
fn apply(req: &V) -> Result<V> {
    let rows = windows()?;
    let cmd = req["action"].as_str().unwrap_or_default();
    if req["op"] == "window" {
        let (key, row) = validate(req, &rows)?;
        if cmd != "validate" {
            Target::resolve(key, row, &rows)?.command(cmd)?;
        }
    } else {
        ensure!(
            req["op"] == "arrange" && matches!(cmd, "vertical" | "horizontal" | "cascade"),
            "Unknown window layout."
        );
        let mut seen = HashSet::new();
        let mut targets = vec![];
        for r in req["windows"].as_array().context("Select windows first.")? {
            let (key, row) = validate(r, &rows)?;
            ensure!(seen.insert(key), "Duplicate selected window.");
            targets.push(Target::resolve(key, row, &rows)?);
        }
        let screen = display(targets.first().context("Select windows first.")?.frame);
        for (i, t) in targets.iter().enumerate() {
            t.check()?;
            t.unminimize()?;
            t.remember();
            place(&t.window, tile(screen, i, targets.len(), cmd))?;
        }
    }
    Ok(json!({}))
}
pub fn action(req: &V) -> Result<V, String> {
    apply(req).map_err(|e| format!("{e:#}"))
}
