// SPDX-License-Identifier: MIT
/* The nvidia_rs tracepoints (nv_rs_trace.h) and their exported emitters (nv_rs_trace_emit.h). */
#include <linux/module.h>

#define CREATE_TRACE_POINTS
#include "nv_rs_trace.h"

void nv_rs_trace_semsurf(u32 kind, u64 obj, u64 index, u64 a, u64 b, s32 status)
{
	trace_semsurf(kind, obj, index, a, b, status);
}
EXPORT_SYMBOL(nv_rs_trace_semsurf);

void nv_rs_trace_kms_flip(u32 kind, u32 head, u64 a, u64 b, s32 status)
{
	trace_kms_flip(kind, head, a, b, status);
}
EXPORT_SYMBOL(nv_rs_trace_kms_flip);

void nv_rs_trace_rm_op(u32 client, u32 escape, u32 id, u32 status, u64 dur_ns)
{
	trace_rm_op(client, escape, id, status, dur_ns);
}
EXPORT_SYMBOL(nv_rs_trace_rm_op);

void nv_rs_trace_fail(const char *module, const char *func, s64 value, u32 budget_ms)
{
	trace_fail(module, func, value, budget_ms);
}
EXPORT_SYMBOL(nv_rs_trace_fail);

/* ffi_status() (src/nvidia/kernel/ffi_status.rs): a Rust export returning a failure status. */
void nv_rs_ffi_fail(const char *what, s32 status)
{
	pr_warn_ratelimited("nvidia_rs: %s: status %d (0x%x)\n", what, status, status);
	trace_fail("nvidia_rs", what, status, 0);
}
