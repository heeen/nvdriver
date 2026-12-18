// R4: error statuses an nv_rs_* export returns without ffi_status().
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nv_rs_demo_bad(x: i32) -> i32 {
    if x == 0 {
        return -22; // expect R4
    }
    match x {
        1 => -16, // expect R4
        _ => {}
    }
    let s = "return -5";
    let _c = '"';
    if x > 3 {
        -28 // expect R4
    } else {
        x - 1
    }
}

#[unsafe(no_mangle)]
#[allow(clippy::not_unsafe_ptr_arg_deref)]
pub extern "C" fn nv_rs_demo_good<'a>(x: &'a i32) -> i32 {
    if *x == 0 {
        return ffi_status(Err(-22), c"nv_rs_demo_good");
    }
    *x - 1
}

#[unsafe(no_mangle)]
pub extern "C" fn nv_rs_demo_named(x: i32) -> i32 {
    if x == 0 {
        return EINVAL; // expect R4
    }
    if x == 1 {
        return -nv_rs_core::errno::EIO; // expect R4
    }
    match x {
        2 => nvkms::ENOSPC, // expect R4
        _ => ffi_status(Err(EINVAL), c"nv_rs_demo_named"),
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn nv_rs_demo_result(x: u64) -> i32 {
    let v = match parse(x) {
        Ok(v) => v,
        Err(e) => return e, // expect R4
    };
    match check(v) {
        Ok(()) => 0,
        Err(err) => err, // expect R4
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn nv_rs_demo_chain(x: u64) -> i32 {
    if x == 0 {
        return check(x).map_or_else(|e| e, |()| 0); // expect R4
    }
    if x == 1 {
        return check(x).unwrap_or_else(|e| e); // expect R4
    }
    if x == 2 {
        return check(x).map_or_else(|e| ffi_status(Err(e), c"nv_rs_demo_chain"), |()| 0);
    }
    match check(x) {
        Err(e) => e.code(),
        Ok(()) => ffi_status(check(x + 1).map(|()| 0), c"nv_rs_demo_chain"),
    }
}

#[no_mangle]
pub extern "C" fn nv_rs_demo_void(x: i32) {
    let _ = -22;
}

fn helper() -> i32 {
    -12
}

fn helper_result(r: Result<(), i32>) -> i32 {
    match r {
        Ok(()) => 0,
        Err(e) => e,
    }
}
