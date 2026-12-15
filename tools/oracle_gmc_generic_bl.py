#!/usr/bin/env python3
"""Record NVIDIA's `EXEC_GENERIC_BOOTLOADER` handler (`kgspLoadAndExecuteGenericBootloader_TU102`) for `gsp_gmc.rs`.

`kgspLoadAndExecuteGenericBootloader_TU102`, `s_setupLoader`, `s_setupLoaderAperture`, `s_dmemCopyTo_TU102` and
`s_imemCopyTo_TU102` are cut out of `src/kernel/gpu/gsp/arch/turing/kernel_gsp_falcon_tu102.c`, and
`kflcnDisableCtxReq_TU102`, `kflcnMaskImemAddr_TU102` and `kflcnMaskDmemAddr_TU102` out of
`src/kernel/gpu/falcon/arch/turing/kernel_falcon_tu102.c`, of NVIDIA's open kernel modules at a GMCAPI release
tag, and compiled with the tree's flags and the TU102 register headers. Register access goes through the TU102 HAL
bodies (`registerBase + offset`, `GPU_REG_*`: absolute) into a logging register file; the GSP falcon is configured
as `kgspConfigureFalcon_TU102` does. The HAL calls that are whole procedures of their own (processor-suspend
wait, falcon reset, start, wait for halt, core resume) log their name and can be made to fail.
`ksec2GetGenericBlUcode_HAL` hands out a stand-in bootloader (a patterned image, start tag 0xfd and the case's
code size), so the trace shows the IMEM placement and tagging for aligned and unaligned code sizes.

Scenarios: every aperture (FB, cached and uncached system memory) and refused ones, `ctxDma` 0, 7 and 8, a wrong
descriptor size, each composite step failing, a TRANSCFG with stray bits, and an IMEM smaller than the
bootloader. Output: `src/nvidia/src/profile/v<release>/vectors/generic_bl.rs`, replayed by `gsp_gmc_tests.rs`
against `exec_generic_bootloader`.

    OPEN_GPU_ROOT=/path/to/open-gpu-kernel-modules@<release> python3 tools/oracle_gmc_generic_bl.py [--check]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gmc_facts import DEFINES, PRELUDE_SOURCE, makefile_flags, tree_version  # noqa: E402
from oracle_gmc_static_info import function  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TREE = {"version": ""}


def default_out(version: str) -> Path:
    """`src/nvidia/src/profile/v<release>/vectors/generic_bl.rs`, where `tools/driver_profile.py add` puts it."""
    return ROOT / "src/nvidia/src/profile" / ("v" + re.sub(r"\W", "_", version)) / "vectors" / "generic_bl.rs"


# bootloader stand-in: image bytes (i * 29 + 11) & 0xff, start tag 0xfd
BL_IMAGE_BYTES = 0x300
BL_START_TAG = 0xfd
ADDR_SYSMEM, ADDR_FBMEM = 1, 2
CACHED, UNCACHED = 0, 1
HWCFG = 0x0420_0100  # IMEM_SIZE 0x100 blocks, stray bits above it
# (name, [ctxDma, dmemDescSize, addrSpace, cpuCacheAttrib, HWCFG, TRANSCFG(ctxDma) before, BL code size], fail)
BASE = [4, 0x54, ADDR_FBMEM, UNCACHED, HWCFG, 0, 0x200]


def case(name, fail="", **kw):
    p = list(BASE)
    for k, v in kw.items():
        p[["ctx", "size", "space", "cache", "hwcfg", "cfg", "code"].index(k)] = v
    return (name, p, fail)


CASES = [
    case("fb"),
    case("sysmem_cached", space=ADDR_SYSMEM, cache=CACHED),
    case("sysmem_uncached", space=ADDR_SYSMEM, cache=UNCACHED),
    case("sysmem_bad_cache", space=ADDR_SYSMEM, cache=2),
    case("unknown_space", space=0),
    case("ctx_dma_0", ctx=0),
    case("ctx_dma_7", ctx=7),
    case("ctx_dma_8", ctx=8),
    case("desc_size_wrong", size=0x50),
    case("transcfg_stray_bits", cfg=0xa5a5_a5a7),
    case("code_size_unaligned", code=0x1f4),
    case("imem_smaller_than_bl", hwcfg=0x1),
    case("suspend_fails", "SUSPEND"),
    case("reset_fails", "RESET"),
    case("halt_fails", "HALT"),
    case("resume_fails", "RESUME"),
]

HARNESS = r"""
#include <stdatomic.h>
#include <stdio.h>
#include <stddef.h>
#include <string.h>
@@PRELUDE@@
#include "gpu/falcon/kernel_falcon.h"
#include "gpu/sec2/kernel_sec2.h"
#include "rmflcnbl.h"
#include "rmgspseq.h"
#include "published/turing/tu102/dev_falcon_v4.h"
#include "published/turing/tu102/dev_fbif_v4.h"

static NvU32 regFile[0x4000];
static const char *failStep = "";
static RM_FLCN_BL_DESC blDesc;
static NvU8 blImg[@@BL_BYTES@@];

static NvU32 rd(NvU32 a) { NvU32 v = regFile[(a - 0x110000) / 4]; printf("R %u %u\n", a, v); return v; }
static void wr(NvU32 a, NvU32 v) { printf("W %u %u\n", a, v); regFile[(a - 0x110000) / 4] = v; }
static NV_STATUS op(const char *name) { printf("%s\n", name); return strcmp(failStep, name) ? NV_OK : NV_ERR_TIMEOUT; }
static NV_STATUS getBl(const RM_FLCN_BL_DESC **ppDesc, const NvU8 **ppImg)
{
    *ppDesc = &blDesc;
    *ppImg = blImg;
    return NV_OK;
}

static KernelFalcon flcn;

#undef NV_PRINTF
#define NV_PRINTF(...) do { } while (0)
#undef DBG_BREAKPOINT
#define DBG_BREAKPOINT() do { } while (0)
#undef NV_ASSERT_FAILED
#define NV_ASSERT_FAILED(m) do { } while (0)
#undef NV_ASSERT_OR_RETURN
#define NV_ASSERT_OR_RETURN(c, s) do { if (!(c)) return (s); } while (0)
#undef NV_ASSERT_OK_OR_RETURN
#define NV_ASSERT_OK_OR_RETURN(e) do { NV_STATUS s_ = (e); if (s_ != NV_OK) return s_; } while (0)
#undef GPU_REG_RD32
#define GPU_REG_RD32(g, a) rd(a)
#undef GPU_REG_WR32
#define GPU_REG_WR32(g, a, v) wr((a), (v))
#undef kflcnRegRead_HAL
#define kflcnRegRead_HAL(g, f, o) rd((f)->registerBase + (o))
#undef kflcnRegWrite_HAL
#define kflcnRegWrite_HAL(g, f, o, v) wr((f)->registerBase + (o), (v))
#undef kflcnDisableCtxReq_HAL
#define kflcnDisableCtxReq_HAL(g, f) kflcnDisableCtxReq_TU102(g, f)
#undef kflcnMaskImemAddr_HAL
#define kflcnMaskImemAddr_HAL(g, f, a) kflcnMaskImemAddr_TU102(g, f, a)
#undef kflcnMaskDmemAddr_HAL
#define kflcnMaskDmemAddr_HAL(g, f, a) kflcnMaskDmemAddr_TU102(g, f, a)
#undef ksec2GetGenericBlUcode_HAL
#define ksec2GetGenericBlUcode_HAL(g, s, d, i) getBl(d, i)
#undef GPU_GET_KERNEL_SEC2
#define GPU_GET_KERNEL_SEC2(g) ((KernelSec2 *)&flcn)
#undef kgspWaitForProcessorSuspend_HAL
#define kgspWaitForProcessorSuspend_HAL(g, k, b) op("SUSPEND")
#undef kflcnReset_HAL
#define kflcnReset_HAL(g, f) op("RESET")
#undef kflcnStartCpu_HAL
#define kflcnStartCpu_HAL(g, f) (void)op("START")
#undef kflcnWaitForHalt_HAL
#define kflcnWaitForHalt_HAL(g, f, t, fl) op("HALT")
#undef kgspExecuteCoreResume_HAL
#define kgspExecuteCoreResume_HAL(g, k) op("RESUME")
#undef staticCast
#define staticCast(p, T) (&flcn)

@@FUNCS@@

int main(void)
{
    static GspLoadExecGenericBootloaderParams p;
    NV_STATUS s;
    unsigned i;
    flcn.registerBase = 0x110000;
    flcn.fbifBase = 0x110600;
    for (i = 0; i < sizeof(blImg); i++) blImg[i] = (NvU8)(i * 29 + 11);
    blDesc.blStartTag = @@TAG@@;
@@CASES@@
    return 0;
}
"""


def c_case(name, params, fail):
    ctx, size, space, cache, hwcfg, cfg, code = params
    cfg_idx = (0x600 + 4 * ctx) // 4
    pre = f"regFile[{cfg_idx}] = {cfg:#x}u; " if ctx < 8 else ""
    return (f'    memset(regFile, 0, sizeof(regFile)); regFile[0x624 / 4] = 0x5a5a5a5a; regFile[0x108 / 4] = {hwcfg:#x}u; '
            f'{pre}memset(&p, 0, sizeof(p)); '
            f'for (i = 0; i < sizeof(p.dmemDesc); i++) ((NvU8 *)&p.dmemDesc)[i] = (NvU8)(i * 7 + 3); '
            f'p.dmemDesc.ctxDma = {ctx}; p.dmemDescSize = {size:#x}; p.addrSpace = {space}; '
            f'p.cpuCacheAttrib = {cache}; blDesc.blImgHeader.blCodeSize = {code:#x}; failStep = "{fail}"; '
            f'printf("case {name}\\n"); s = kgspLoadAndExecuteGenericBootloader_TU102(NULL, NULL, &p); '
            'printf("-> %u\\n", (unsigned)s);')


def harness(root: Path) -> str:
    rm = root / "src/nvidia"
    prelude = [line for line in (rm / PRELUDE_SOURCE).read_text().splitlines()[:150]
               if re.match(r"#(include|define|undef)\b", line)]
    src = (rm / "src/kernel/gpu/gsp/arch/turing/kernel_gsp_falcon_tu102.c").read_text()
    flcn = (rm / "src/kernel/gpu/falcon/arch/turing/kernel_falcon_tu102.c").read_text()
    funcs = [function(flcn, n) for n in ("kflcnDisableCtxReq_TU102", "kflcnMaskImemAddr_TU102",
                                         "kflcnMaskDmemAddr_TU102")]
    funcs += [function(src, n) for n in ("s_dmemCopyTo_TU102", "s_imemCopyTo_TU102", "s_setupLoaderAperture",
                                        "s_setupLoader", "kgspLoadAndExecuteGenericBootloader_TU102")]
    text = HARNESS
    for k, v in {"PRELUDE": "\n".join(prelude), "FUNCS": "\n\n".join(funcs), "BL_BYTES": str(BL_IMAGE_BYTES),
                 "TAG": hex(BL_START_TAG), "CASES": "\n".join(c_case(*c) for c in CASES)}.items():
        text = text.replace(f"@@{k}@@", v)
    return text


def run(root: Path) -> str:
    rm = root / "src/nvidia"
    with tempfile.TemporaryDirectory() as tmp:
        src, exe = Path(tmp) / "genbl_ref.c", Path(tmp) / "genbl_ref"
        src.write_text(harness(root))
        flags = ["-std=gnu11", "-w", *DEFINES, *makefile_flags(rm), "-I", str(rm / "arch/nvalloc/common/inc"),
                 "-I", str(root / "src/common/inc/swref")]
        r = subprocess.run(["gcc", *flags, "-include", "stdatomic.h", str(src), "-o", str(exe)],
                           cwd=rm, capture_output=True, text=True)
        if r.returncode != 0:
            sys.stderr.write(r.stderr[-8000:])
            raise SystemExit("compile failed")
        return subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout


def render(trace: str) -> str:
    lines = [
        f"// Generated by tools/oracle_gmc_generic_bl.py from NVIDIA open-gpu-kernel-modules {TREE['version']} "
        "(kernel_gsp_falcon_tu102.c, kernel_falcon_tu102.c); do not edit.",
        f"/// The stand-in bootloader: {BL_IMAGE_BYTES:#x} bytes `(i * 29 + 11) & 0xff`, start tag {BL_START_TAG:#x}.",
        f"pub(super) const BL_IMAGE_BYTES: usize = {BL_IMAGE_BYTES:#x};",
        f"pub(super) const BL_START_TAG: u32 = {BL_START_TAG:#x};",
        "/// (name, [ctxDma, dmemDescSize, addrSpace, cpuCacheAttrib, HWCFG, TRANSCFG(ctxDma) before, BL code size],",
        "/// failing step); the descriptor's bytes are `(i * 7 + 3) & 0xff` with ctxDma at 0x20",
        "#[rustfmt::skip]",
        "pub(super) const CASES: &[(&str, [u32; 7], &str)] = &[",
        *[f'    ("{n}", [{", ".join(hex(v) for v in p)}], "{f}"),' for n, p, f in CASES],
        "];",
        "#[rustfmt::skip]",
        "pub(super) const TRACE: &[&str] = &[",
        *[f'    "{line}",' for line in trace.splitlines()],
        "];",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.environ.get("OPEN_GPU_ROOT", ""))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", help="vectors file (default: the release's profile vectors directory)")
    ap.add_argument("--print", action="store_true", help="print the reference trace instead of writing it")
    args = ap.parse_args()
    root = Path(args.root).resolve() if args.root else None
    if root is None or not (root / "version.mk").is_file():
        print("need --root or OPEN_GPU_ROOT pointing at an open-gpu-kernel-modules checkout")
        return 2
    TREE["version"] = tree_version(root)
    out = Path(args.out) if args.out else default_out(TREE["version"])
    trace = run(root)
    if args.print:
        sys.stdout.write(trace)
        return 0
    text = render(trace)
    if args.check:
        same = out.is_file() and out.read_text() == text
        print("generic bootloader vectors: " + ("up to date" if same else "DIFFER"))
        return 0 if same else 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
