"""A hotplug event can light a head and wait for its vblank, so the DRM callbacks must not hold nv_rs_drm_list_lock,
which the vblank callback takes, while they send one. The same holds for the suspend and the resume, which turn the
heads off and on again. A head that DRM has on and the hardware has off after the resume is reported, and its link is
marked bad."""

import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from .cc_helper import cc_cmd, run_probe
    from .test_modeset_dp_dsc import DRM_SOURCE, extract_function
else:
    from cc_helper import cc_cmd, run_probe
    from test_modeset_dp_dsc import DRM_SOURCE, extract_function

MOCK = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef uint32_t u32;
struct mutex { bool held; };
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }
struct drm_device { int refs, sections; bool unplugged, lit, locked; struct { void *suspend_state; } mode_config; };
struct drm_crtc_state { bool active; };
struct drm_crtc { int vblanks; struct drm_crtc_state *state; };
enum { DRM_LINK_STATUS_GOOD, DRM_LINK_STATUS_BAD };
struct drm_connector_state { struct drm_crtc *crtc; int link_status; };
struct drm_connector { const char *name; struct drm_connector_state *state; };
struct nv_rs_drm_crtc { struct drm_crtc base; u32 head; };
struct nv_rs_drm_device { u32 gpu_id, num_heads, num_connectors; struct drm_device *dev;
                          struct nv_rs_drm_crtc crtcs[2]; struct { struct drm_connector base; } connectors[2]; };
static struct drm_device drm[2];
static struct nv_rs_drm_device devices[2] = {
    { .gpu_id = 0x100, .num_heads = 2, .dev = &drm[0] }, { .gpu_id = 0x200, .num_heads = 2, .dev = &drm[1] } };
static int nv_rs_drm_devices;
#define list_for_each_entry(p, head, member) \
    for ((void)(head), p = devices; p < devices + 2; p++)
static struct mutex nv_rs_drm_list_lock;
static bool modeset = true;
static void drm_dev_get(struct drm_device *d) { d->refs++; }
static void drm_dev_put(struct drm_device *d) { assert(d->refs-- > 0); }
static bool drm_dev_enter(struct drm_device *d, int *idx) { *idx = d == &drm[1]; d->sections += !d->unplugged; return !d->unplugged; }
static void drm_dev_exit(int idx) { drm[idx].sections--; }
static void drm_crtc_handle_vblank(struct drm_crtc *c) { c->vblanks++; }
static int events, polls;
static void nv_rs_drm_cb_vblank(u32 gpu_id, u32 head);
/* a poll that is under way also sends the event, and disabling waits for it */
static int errors;
static void pr_err(const char *fmt, ...) { (void)fmt; errors++; }
struct nv_rs_kms_device { bool lit[2]; } hw;
static bool removed;
static struct nv_rs_drm_device *to_nv_drm_dev(struct drm_device *d) { return &devices[d - drm]; }
static struct nv_rs_drm_crtc *to_nv_crtc(struct drm_crtc *c) { return (struct nv_rs_drm_crtc *)c; }
static struct nv_rs_kms_device *nv_rs_kms_enter(struct nv_rs_drm_device *d, int *idx) {
    d->dev->sections++; *idx = 1; return removed ? NULL : &hw; }
static void nv_rs_kms_exit(int idx) { drm[idx].sections--; }
static bool nv_rs_kms_head_lit(struct nv_rs_kms_device *k, u32 head) { return k->lit[head]; }
static void drm_modeset_lock_all(struct drm_device *d) { assert(!d->locked); d->locked = true; }
static void drm_modeset_unlock_all(struct drm_device *d) { assert(d->locked); d->locked = false; }
static bool off_fails, session_down;
static int saved;
static void drm_kms_helper_poll_disable(struct drm_device *d);
static void drm_kms_helper_poll_enable(struct drm_device *d);
static int drm_mode_config_helper_suspend(struct drm_device *d) {
    assert(d->refs == 1 && d->sections == 1); /* the removal waits for the section, then drops suspend_state */
    nv_rs_drm_cb_vblank(0x200, 1); /* the head that goes off completes */
    if (off_fails)
        return -5;
    drm_kms_helper_poll_disable(d);
    d->mode_config.suspend_state = d->lit ? &saved : NULL;
    d->lit = false;
    return 0;
}
static int drm_mode_config_helper_resume(struct drm_device *d) {
    assert(d->refs == 1 && d->sections == 1 && d->mode_config.suspend_state == &saved);
    d->mode_config.suspend_state = NULL;
    drm_kms_helper_poll_enable(d);
    if (session_down)
        return -22; /* the check of the saved state */
    nv_rs_drm_cb_vblank(0x200, 1);
    d->lit = true;
    return 0;
}
static void drm_kms_helper_poll_disable(struct drm_device *d) { assert(d->refs == 1); polls--; nv_rs_drm_cb_vblank(0x200, 1); }
static void drm_kms_helper_poll_enable(struct drm_device *d) { assert(d->refs == 1); polls++; }
static void drm_kms_helper_hotplug_event(struct drm_device *d) {
    assert(d->refs == 1 && d->sections >= 1 && !d->locked);
    nv_rs_drm_cb_vblank(0x200, 1); /* the head it lights completes */
    events++;
}
"""

MAIN = r"""
int main(void) {
    nv_rs_drm_cb_hotplug(0x200, 1);
    assert(events == 1 && devices[1].crtcs[1].base.vblanks == 1);
    drm[1].lit = true;
    nv_rs_drm_cb_gpu_suspend(0x200);
    assert(!drm[1].lit && polls == -1);
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(drm[1].lit && events == 2 && polls == 0);

    /* no display session after the resume: the heads stay off, the client still hears of it */
    session_down = true;
    nv_rs_drm_cb_gpu_suspend(0x200);
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(!drm[1].lit && events == 3 && polls == 0 && !drm[1].mode_config.suspend_state);

    /* the heads did not go off: nothing to restore, and the poll stops and starts all the same */
    off_fails = true;
    nv_rs_drm_cb_gpu_suspend(0x200);
    assert(polls == -1);
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(events == 4 && polls == 0);

    /* DRM has head 1 on. Lit: nothing to say. Dark (no monitor, or the suspend helper failed as here): an error and a
     * bad link, before the event. A connector without a head and one whose head is off are left alone. */
    struct drm_crtc_state active = { true }, off = { false };
    struct drm_connector_state on_head1 = { &devices[1].crtcs[1].base, 0 }, on_head0 = { &devices[1].crtcs[0].base, 0 };
    devices[1].num_connectors = 2;
    devices[1].crtcs[1].head = 1;
    devices[1].crtcs[1].base.state = &active;
    devices[1].crtcs[0].base.state = &off;
    devices[1].connectors[0].base.state = &on_head0;
    devices[1].connectors[1].base.state = &on_head1;
    hw.lit[1] = true;
    errors = 0;
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(!errors && on_head1.link_status == DRM_LINK_STATUS_GOOD);
    hw.lit[1] = false;
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(errors == 1 && on_head1.link_status == DRM_LINK_STATUS_BAD && on_head0.link_status == DRM_LINK_STATUS_GOOD);
    /* the same when DRM's own restore reports success; and a GPU that is being removed is not asked */
    off_fails = session_down = false;
    on_head1.link_status = DRM_LINK_STATUS_GOOD;
    drm[1].lit = true;
    nv_rs_drm_cb_gpu_suspend(0x200);
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(errors == 2 && on_head1.link_status == DRM_LINK_STATUS_BAD);
    removed = true;
    nv_rs_drm_cb_gpu_resume(0x200);
    assert(errors == 2);
    events = 2;
    nv_rs_drm_cb_hotplug(0x300, 1); /* not ours */
    drm[1].unplugged = true;
    nv_rs_drm_cb_hotplug(0x200, 1);
    drm[1].mode_config.suspend_state = &saved; /* the removal's now */
    int polls_before = polls;
    nv_rs_drm_cb_gpu_resume(0x200);
    nv_rs_drm_cb_gpu_suspend(0x200);
    assert(drm[1].mode_config.suspend_state == &saved && polls == polls_before);
    modeset = false;
    nv_rs_drm_cb_hotplug(0x100, 1);
    assert(events == 2 && !nv_rs_drm_list_lock.held);
    for (int i = 0; i < 2; i++)
        assert(drm[i].refs == 0 && drm[i].sections == 0);
    return 0;
}
"""


class DrmHotplugListLock(unittest.TestCase):
    def test_no_event_under_the_lock_the_vblank_callback_takes(self):
        source = DRM_SOURCE.read_text()
        funcs = [extract_function(source, f"static {name}(") for name in (
            "struct drm_device *nv_rs_drm_get_modeset_dev", "void nv_rs_drm_cb_gpu_suspend",
            "void nv_rs_drm_send_hotplug", "void nv_rs_drm_check_lit", "void nv_rs_drm_cb_gpu_resume", "void nv_rs_drm_cb_hotplug",
            "void nv_rs_drm_cb_vblank")]
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "hotplug"
            subprocess.run([*cc_cmd(), "-std=gnu11", "-Wall", "-Werror", "-x", "c", "-", "-o", str(probe)],
                           input="\n".join([MOCK, *funcs, MAIN]), text=True, check=True)
            run_probe(probe, "drm_hotplug_list_lock", cwd=tmp)


if __name__ == "__main__":
    unittest.main()
