//! The one way an `nv_rs_*` export hands a failure back to C as its i32 status.
//!
//! `tools/check_silent_errors.py` (R4) flags an export that returns an error status any other way, so every
//! failing FFI call leaves a ratelimited log line and a `nvidia_rs:fail` trace event naming the export.

use core::ffi::{CStr, c_char};

#[cfg(not(test))]
unsafe extern "C" {
    fn nv_rs_ffi_fail(what: *const c_char, status: i32);
}

/// Host fixtures (`--test` builds) do not link nv_rs_trace.c.
#[cfg(test)]
unsafe fn nv_rs_ffi_fail(_: *const c_char, _: i32) {}

/// Returns `Ok(v)` unchanged; reports `Err(status)` under `what` (the export's name) and returns it.
#[inline]
pub(crate) fn ffi_status(res: Result<i32, i32>, what: &'static CStr) -> i32 {
    match res {
        Ok(v) => v,
        Err(status) => {
            unsafe { nv_rs_ffi_fail(what.as_ptr(), status) };
            status
        }
    }
}
