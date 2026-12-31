//! Small owned-string ABI to keep Qt and the Rust engine independently buildable.
use super::{action, Monitor};
use serde_json::{json, Value};
use std::ffi::{c_char, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
#[no_mangle]
pub extern "C" fn ctm_version() -> *const c_char {
    concat!(env!("CARGO_PKG_VERSION"), "\0").as_ptr().cast()
}

#[no_mangle]
pub extern "C" fn ctm_new() -> *mut Monitor {
    catch_unwind(|| Box::into_raw(Box::new(Monitor::new()))).unwrap_or(std::ptr::null_mut())
}
/// # Safety
/// Pass null or a live handle once, after the last sampling call returns.
#[no_mangle]
pub unsafe extern "C" fn ctm_free(p: *mut Monitor) {
    if !p.is_null() {
        drop(Box::from_raw(p))
    }
}
fn response(f: impl FnOnce() -> Value) -> *mut c_char {
    let result = catch_unwind(AssertUnwindSafe(f))
        .unwrap_or_else(|_| json!({"ok":false,"error":"Internal monitor error"}));
    CString::new(result.to_string()).unwrap().into_raw()
}
/// # Safety
/// Handle must be live and exclusively borrowed until this call returns.
#[no_mangle]
pub unsafe extern "C" fn ctm_sample(p: *mut Monitor) -> *mut c_char {
    response(|| match p.as_mut() {
        Some(m) => m.sample(),
        None => json!({"error":"Missing monitor handle"}),
    })
}
/// # Safety
/// Same handle and ownership requirements as ctm_sample.
#[no_mangle]
pub unsafe extern "C" fn ctm_sample_force(p: *mut Monitor) -> *mut c_char {
    response(|| match p.as_mut() {
        Some(m) => m.sample_force(),
        None => json!({"error":"Missing monitor handle"}),
    })
}
/// # Safety
/// Input must be null or point to a valid NUL-terminated string until return.
#[no_mangle]
pub unsafe extern "C" fn ctm_action(p: *const c_char) -> *mut c_char {
    response(|| {
        if p.is_null() {
            return json!({"ok":false,"error":"Missing request"});
        }
        let data = serde_json::from_slice(CStr::from_ptr(p).to_bytes())
            .map_err(|e| e.to_string())
            .and_then(|v| action(&v));
        match data {
            Ok(v) => json!({"ok":true,"data":v}),
            Err(e) => json!({"ok":false,"error":e}),
        }
    })
}
/// # Safety
/// Only strings returned by ctm_action or ctm_sample, exactly once per allocation.
#[no_mangle]
pub unsafe extern "C" fn ctm_release(p: *mut c_char) {
    if !p.is_null() {
        drop(CString::from_raw(p))
    }
}
