#!/usr/bin/env python3
"""Host test: kms_wait_core_idle_gsp is limited by time, also when GSP-RM takes seconds for each answer."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/vm"))
from cc_helper import cc_cmd, extract_block, run_probe  # noqa: E402

SOURCE = ROOT / "kernel-open/nvidia-modeset/nvidia_rs_modeset.c"

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
#define NV_KMS_H_NVDISPLAY 0
#define NVC370_CMD_GET_CHANNEL_INFO 0
#define msecs_to_jiffies(ms) ((unsigned long)(ms))
#define time_after(a, b) ((long)((b) - (a)) < 0)
#define kms_fail(...) (fails++)
struct nv_rs_kms_device { u32 h_client; struct { u32 core_channel_class; } caps; };
static unsigned long jiffies, answer_ms, idle_at = -1UL;
static u32 calls, fails, status;
static void usleep_range(unsigned long lo, unsigned long hi) { (void)lo; jiffies += hi / 1000; }
static u32 kms_rm_control(u32 c, u32 o, u32 cmd, u32 *params, unsigned long size)
{
    (void)c; (void)o; (void)cmd; (void)size;
    calls++; jiffies += answer_ms;
    params[4] = jiffies >= idle_at ? 1U : 0x40U;
    return status;
}
@FUNCTION@
static bool run(unsigned long ms, unsigned long idle)
{
    struct nv_rs_kms_device dev = { 1, { 0xc57d } };

    jiffies = 0; answer_ms = ms; idle_at = idle; calls = 0; fails = 0;
    return kms_wait_core_idle_gsp(&dev);
}
int main(void)
{
    assert(run(0, 0) && calls == 1 && !fails);
    assert(run(0, 400) && !fails);
    /* A hung channel logs one line. Quick answers: the end comes just after the limit of 500 ms. Answers of 4 s:
     * the one in progress at the limit is waited for, then a sleep and one last query, about 8 s. */
    assert(!run(0, -1UL) && fails == 1 && jiffies >= 500 && jiffies < 510);
    assert(!run(4000, -1UL) && fails == 1 && jiffies <= 8010);
    /* one slow answer is not the end: the state is asked for once more */
    assert(run(4000, 8000) && calls == 2);
    status = 0x65;
    assert(!run(0, 0) && calls == 1 && fails == 1);
    return 0;
}
"""


class CoreIdleWait(unittest.TestCase):
    def test_the_wait_is_limited_by_time(self):
        function = extract_block(
            SOURCE.read_text(), "static bool kms_wait_core_idle_gsp(struct nv_rs_kms_device *dev)\n{", "\n}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            source, probe = Path(tmp) / "t.c", Path(tmp) / "t"
            source.write_text(HARNESS.replace("@FUNCTION@", function))
            subprocess.run([*cc_cmd(), "-Wall", "-Wextra", "-Werror", str(source), "-o", str(probe)], check=True)
            run_probe(probe, "core idle wait")


if __name__ == "__main__":
    unittest.main()
