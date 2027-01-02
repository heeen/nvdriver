"""bridge_pbdma_poll_fn must treat PRI error words (0xbadXXXXX) like U32_MAX: not data."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
_VM_TESTS = str(ROOT / "tests/vm")
if _VM_TESTS not in sys.path:
    sys.path.insert(0, _VM_TESTS)
from cc_helper import cc_cmd, run_probe  # noqa: E402
BRIDGE = ROOT / "kernel-open/uvm_bridge/uvm_bridge.c"

ITEMS = (
    r"#define MAX_BRIDGE_GPUS[^\n]+",
    r"struct nv_rs_bridge_gpu \{.*?\n\};",
    r"static struct nv_rs_bridge_gpu g_bridge_gpus\[[^;]+;",
    r"static DEFINE_MUTEX\(g_bridge_lock\);",
    r"static bool debug_trace;",
    r"static atomic_t g_pbdma_poll_active[^\n]+",
    r"static struct UvmOpsUvmEvents g_uvm_ops;",
    r"static atomic_t g_uvm_ops_valid[^\n]+",
    r"/\* Dedicated scratch.*?\} g_pbdma_poll_active_gpus\[MAX_BRIDGE_GPUS\];",
    r"static bool bridge_reg_ok\(.*?\n\}",
    r"static void bridge_pbdma_poll_fn\(struct work_struct \*w\)\n\{.*?\n\}",
)

FIXTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
typedef struct { u8 uuid[16]; } NvProcessorUuid;
struct work_struct { int unused; };
struct UvmOpsUvmEvents { void (*isrTopHalf)(const NvProcessorUuid *); };
typedef int atomic_t;
#define __iomem
#define U32_MAX UINT32_MAX
#define ATOMIC_INIT(x) (x)
#define DEFINE_MUTEX(x) bool x
#define mutex_lock(x) do { assert(!*(x)); *(x) = true; } while (0)
#define mutex_unlock(x) do { assert(*(x)); *(x) = false; } while (0)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define pr_info(...) ((void)0)
#define smp_rmb() ((void)0)
#define schedule_delayed_work(w, d) ((void)0)
#define readl(a) (*(volatile u32 *)(a))
#define writel(v, a) fake_writel((v), (a))
static int atomic_read(atomic_t *a) { return *a; }

static unsigned writes;
static unsigned isr_calls;
static u32 last_write_val[8];
static void fake_writel(u32 v, void *a)
{
    (void)a;
    assert(writes < 8);
    last_write_val[writes++] = v;
}
static void isr(const NvProcessorUuid *u) { (void)u; ++isr_calls; }
"""

MAIN = r"""
static u32 *regs;

static void reset(void)
{
    memset(regs, 0, 0x101000);
    writes = 0;
    isr_calls = 0;
    g_bridge_gpus[0].registered = true;
    g_bridge_gpus[0].bar0_vaddr = (u64)(uintptr_t)regs;
    g_uvm_ops.isrTopHalf = isr;
    g_uvm_ops_valid = 1;
    g_pbdma_poll_active = 1;
}

static void poll_once(void)
{
    bridge_pbdma_poll_fn(NULL);
    g_pbdma_poll_active = 0;
}

int main(void)
{
    regs = calloc(1, 0x101000);
    assert(regs);

    /* PRI error in the PBDMA id register: bit 0 would select PBDMA 0, whose
     * interrupt word looks like SW_METHOD. Must be skipped, no register writes. */
    reset();
    regs[0x25a0 / 4] = 0xbad00001u;
    regs[0x40108 / 4] = 0x00800000u;
    regs[0x400c0 / 4] = 0x80000001u;
    poll_once();
    assert(writes == 0);

    /* PRI error in a PBDMA interrupt word that looks like SW_METHOD: no ack write. */
    reset();
    regs[0x25a0 / 4] = 0x1;
    regs[0x40108 / 4] = 0xbad00800u;
    regs[0x400c0 / 4] = 0x80000001u;
    poll_once();
    assert(writes == 0);

    /* Real SW_METHOD interrupt: the ack writes still happen. */
    reset();
    regs[0x25a0 / 4] = 0x1;
    regs[0x40108 / 4] = 0x00800000u;
    regs[0x400c0 / 4] = 0x80000001u;
    poll_once();
    assert(writes == 2);
    assert(last_write_val[0] == 0x00000001u);
    assert(last_write_val[1] == 0x00800000u);

    /* Fault-buffer GET/PUT read as PRI error: no top-half dispatch. */
    reset();
    regs[0x100e40 / 4] = 0xbadf1000u;
    regs[0x100e44 / 4] = 0;
    regs[0x100a20 / 4] = 0x08000000u;
    poll_once();
    assert(isr_calls == 0);

    /* Valid replayable fault interrupt still dispatches. */
    reset();
    regs[0x100e40 / 4] = 0;
    regs[0x100e44 / 4] = 0;
    regs[0x100a20 / 4] = 0x08000000u;
    poll_once();
    assert(isr_calls == 1);

    free(regs);
    return 0;
}
"""


class BridgePriErrorTest(unittest.TestCase):
    def test_pri_error_words_are_not_register_data(self):
        source = BRIDGE.read_text()
        bridge = "\n".join(re.search(item, source, re.S).group() for item in ITEMS)
        out = ROOT / "target/pci-bridge"
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=out) as work:
            src = Path(tmp) / "bridge-pri.c"
            binary = Path(work) / "bridge-pri"
            src.write_text(FIXTURE + bridge + MAIN)
            subprocess.run(
                [*cc_cmd(), "-Wall", "-Wextra", "-Werror", src, "-o", binary],
                check=True,
            )
            run_probe(binary, "uvm_bridge_pri_error")


if __name__ == "__main__":
    unittest.main()
