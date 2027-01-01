"""System sleep: the display session is taken down while GSP-RM runs, set up again on the new GSP-RM before DRM lights
its heads, and refused cleanly when that fails. Idle power-off: the same session is given back while nothing is shown."""

import re
import subprocess
import tempfile
import unittest

from pathlib import Path

from test_modeset_dp_dsc import MODESET_SOURCE, extract_function

PCI_SOURCE = MODESET_SOURCE.parents[1] / "nvidia/pci_driver.c"

HEADER = r"""
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;
typedef int64_t ktime_t;
#define ktime_get() ((ktime_t)0)
#define ktime_sub(a, b) ((a) - (b))
#define ktime_to_ms(t) ((long long)(t))
#define BIT(n) (1U << (n))
#define PAGE_SIZE 4096
#define GFP_KERNEL 0
#define kcalloc(n, size, flags) calloc(n, size)
#define kfree free
#define __iomem
#define READ_ONCE(x) (*(const volatile __typeof__(x) *)&(x))
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_load_acquire(p) (*(p))
#define smp_store_release(p, v) (*(p) = (v))
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define NV_RS_KMS_MAX_HEADS 4
static inline int kms_failed(int rc) { return rc; }
#define kms_fail(rc, ...) kms_failed(rc)
#define kms_vblank_sem_start(hs) ((void)(hs))
#define kms_audio_disable_head(d, hs, pre) ((void)(d), (void)(hs), (void)(pre))
#define nvdisp_win_wait_off(d, c) ((void)(d), (c) != NULL)

struct mutex { bool held; };
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }
#define lockdep_assert_held(m) assert((m)->held)
struct list_head { struct list_head *next, *prev; };
#define LIST_INIT(h) ((h)->next = (h)->prev = (h))
static void list_add_tail(struct list_head *n, struct list_head *h) {
    n->next = h; n->prev = h->prev; h->prev->next = n; h->prev = n;
}
#define list_for_each_entry(p, h, m) \
    for (p = container_of((h)->next, __typeof__(*p), m); &p->m != (h); p = container_of(p->m.next, __typeof__(*p), m))

struct work_struct { int w; };
struct delayed_work { struct work_struct work; };
struct nv_rs_modeset_dma_buf { void *os_handle; u32 *cpu_va; u64 dma_addr, size; };
struct nv_rs_kms_dp_sink { u8 state; };
struct nv_rs_kms_hdmi_sink { u8 probed; };
struct nv_rs_kms_connector_info { u32 dpy_id; u8 connected; };
struct nv_rs_kms_memory { u64 size; u8 is_vidmem, no_scanout, block_linear; u32 rm_mem_handle, rm_ctxdma_handle; };
struct nv_rs_kms_mem_entry { struct list_head link; struct nv_rs_kms_memory mem; u32 fb_slot; u8 scanout_vram_valid;
    u32 unconfirmed_ctxdma_handle; void *sysmem_dma_sgt; bool sysmem_rebind; };
struct nv_rs_kms_head_state { u8 active; u32 dpy_id, flip_seq; int mode; int vblank_irq_slot;
    bool hw_10bpc, hw_active, hw_detach_pending, hw_disable_cleanup_pending, hw_dsc_enabled, hw_audio_active, crc_notifier_ready;
    bool hw_win_off, hw_win_off_unconfirmed, crc_stop_pending, vblank_irq_armed, lut_pending, ilut_custom, olut_custom, csc_custom;
    u8 lut_slot, lut_used, lut_next; u32 hw_sor; u32 hw_dpy_id, hw_audio_cleanup_mask, crc_notifier_ctxdma; u64 hw_cursor_handle_id;
    struct nv_rs_modeset_dma_buf crc_notifier_buf; };
struct nv_rs_kms_device { struct list_head link; u32 refcount, gpu_id, h_client, num_heads; u64 dma_session_id; bool rm_open, removing;
    bool rm_client_ready, rm_disp_ready, hw_channels_ready, core_ch_ready, session_down, session_had_core, notify_ready, dp_manual_enabled;
    struct { u32 core_channel_class, window_channel_class, cursor_channel_class, disp_class, sf_user_class, max_heads;
             u8 display_present; } caps;
    void *disp_bar0, *disp_fe; bool has_physical_connectors, connector_probe_ok; u32 dp_dpy_mask, dp_sink_gen[32];
    struct nv_rs_kms_dp_sink dp_sink[32]; struct nv_rs_kms_hdmi_sink hdmi_sink[32];
    u32 edp_dpy_mask, hdmi_dpy_mask, hdmi_pending_disable_mask, dp_link_down_mask, dsc_teardown_sleep_mask;
    u32 dsc_teardown_sink_mask, dsc_teardown_fec_mask, dsc_disconnected_mask, dsc_teardown_gen; struct nv_rs_modeset_dma_buf core_pb, notify_pb, win_pb[NV_RS_KMS_MAX_HEADS];
    u32 core_put, win_put[NV_RS_KMS_MAX_HEADS]; bool win_ready[NV_RS_KMS_MAX_HEADS], cursor_ready[NV_RS_KMS_MAX_HEADS];
    u32 boot_display_mask, ca_boot_dpy, ca_boot_head, ca_boot_sor; int hotplug_irq_slot;
    struct nv_rs_kms_head_state heads[NV_RS_KMS_MAX_HEADS]; struct list_head mem_list;
    struct nv_rs_kms_memory *lut_mem[NVDISP_LUT_SLOTS]; bool color_ready; int hotplug_work; u32 notify_slot;
    struct mutex commit_lock, scanout_bind_lock, conn_probe_lock, idle_lock;
    bool drm_ref, released, idle_monitor, idle_retry, bar1_quiesced; u32 idle_users, off_count; int idle_ticks, display_change, semsurf_dups, vblank_sem_count;
    u32 dsc_teardown_fec_ready_mask; int retained_mem_lock; struct nv_rs_kms_retained_session *session_retention;
    struct list_head retained_mem_list; struct nv_rs_kms_connector_info *off_conns; struct delayed_work idle_work; };
struct nv_rs_kms_head_commit { u32 head, dpy_id; u8 enable; int mode; struct nv_rs_kms_memory *primary_mem, *cursor_mem; };

static struct mutex nv_rs_kms_lock, nv_rs_dp_sink_lock;
static struct list_head nv_rs_kms_devices;
static struct nv_rs_kms_device dev;
static bool detach_pushbuf = true;
static int errors;
static void pr_info(const char *fmt, ...) { (void)fmt; }
static void pr_warn(const char *fmt, ...) { (void)fmt; }
static void pr_err(const char *fmt, ...) { (void)fmt; errors++; }
static u32 readl(const void *p) { (void)p; return 0; }
static void writel(u32 v, void *p) { (void)v; (void)p; }
#define usleep_range(a, b) ((void)0)
#define kms_dp_adopt_retained_cleanups_locked(d) ((void)(d))
#define kms_virtual_set_period(hs) ((void)(hs))
#define nvdisp_pb_wait_idle(c, p) ((void)(p), (c) != NULL)
static u32 hotplugs;
static void kms_hotplug_irq_trampoline(unsigned long d, u32 m, u32 gone) { (void)d; assert(!gone); hotplugs |= m; }
static void kms_vblank_irq_trampoline(unsigned long d, u32 h) { (void)d; (void)h; }

/* what happened, in order */
static char trace[256];
static void step(char c) { size_t n = strlen(trace); assert(n + 1 < sizeof(trace)); trace[n] = c; trace[n + 1] = 0; }

/* the RM side: the objects that exist, by handle */
static bool gsp_up = true;
static u32 objects[64];
static int live_channels;
static u32 *object(u32 h) {
    for (int i = 0; i < 64; i++)
        if (objects[i] == h)
            return &objects[i];
    return NULL;
}
static bool is_channel(u32 h) { return h >= NV_KMS_H_CORE_CH && h < NV_KMS_H_CURSOR_CH_BASE + 8; }
static void add_object(u32 h) { *object(0) = h; live_channels += is_channel(h); }
static u32 windows = 2;
static bool no_subdevice;
static u32 kms_rm_alloc(u32 client, u32 parent, u32 h, u32 class, void *params) {
    (void)params;
    if (class == 0x0073U && !dev.caps.display_present) return 0x56U;
    if (class == 0x2080U && no_subdevice) return 0x1aU;
    assert(client == 0xc1 && gsp_up && (parent == client || object(parent)));
    if (object(h))
        return 0x19U; /* NV_ERR_INSERT_DUPLICATE_NAME: the node's server refuses a handle that exists */
    if (h >= NV_KMS_H_WIN_CH_BASE + windows && h < NV_KMS_H_CURSOR_CH_BASE)
        return 0x1aU;
    add_object(h);
    return 0U;
}
#define kms_rm_alloc_sized(c, p, h, class, params, size) kms_rm_alloc(c, p, h, class, params)
static int roots, hotplug_events;
static u32 kms_rm_alloc_root(u32 *client) { *client = 0xc1; roots++; return 0U; }
#define BUILD_BUG_ON(c) _Static_assert(!(c), #c)
static int kms_rm_hotplug_kcb;
/* the subdevice's action outlives the event, and a sleep that saves GSP-RM's state */
static u32 hotplug_action;
static u32 kms_rm_control(u32 client, u32 h, u32 cmd, void *params, u32 size) {
    assert(client == 0xc1 && object(h));
    if (cmd == NV2080_CMD_EVENT_SET_NOTIFICATION) { /* subdeviceCtrlCmdEventSetNotification_IMPL */
        const u32 *set = params;
        assert(gsp_up && size == 20 && h == NV_KMS_H_SUBDEVICE && set[0] == NV2080_NOTIFIERS_HOTPLUG);
        assert(object(NV_KMS_H_HOTPLUG_EVENT) && (!set[1] || !hotplug_action)); /* else NV_ERR_INVALID_STATE */
        hotplug_action = set[1];
        hotplug_events += set[1] == NV2080_EVENT_SET_NOTIFICATION_REPEAT;
        return 0U;
    }
    assert(cmd == NV0073_CMD_SYSTEM_GET_NUM_HEADS);
    ((struct nv0073_get_num_heads_params *)params)->num_heads = 2;
    return 0U;
}
/* nothing is lit after a resume, so both come out empty */
static u32 kms_get_boot_displays(u32 client) { assert(client == 0xc1); return 0U; }
static void ca_capture_boot_route(struct nv_rs_kms_device *d, u32 heads) { assert(heads == 2); d->ca_boot_dpy = 0; }
static int kms_resolve_rm_device_instance(u32 c, u32 gpu, u32 *inst, u32 *sub) {
    assert(c == 0xc1 && gpu == 0x100); *inst = *sub = 0; return 0; }
/* The front end keeps the pointer to its instance memory until the last channel is gone (SD-98). */
static int fe_stops;
static void kms_save_disp_instmem(u32 gpu, u32 cfg, u32 addr) {
    (void)cfg; (void)addr; assert(gpu == 0x100 && !live_channels); fe_stops++; }
#define kms_restore_disp_instmem(d) ((void)(d))
#define kms_push_notifier_addr_c9(d, a) ((void)(d), (void)(a))
/* The LUTs lose their contents in the sleep: each session fills new ones, and the old ones do not leak. */
static struct nv_rs_kms_memory lut_store[NVDISP_LUT_SLOTS];
static int luts;
static void kms_alloc_luts(struct nv_rs_kms_device *d) {
    for (u32 i = 0; i < NVDISP_LUT_SLOTS; i++) { assert(!d->lut_mem[i] && gsp_up); d->lut_mem[i] = &lut_store[i]; luts++; }
    d->color_ready = true;
}
static void kms_free_memory(struct nv_rs_kms_device *d, struct nv_rs_kms_memory *m) {
    (void)d; assert(!live_channels && m >= lut_store && m < lut_store + NVDISP_LUT_SLOTS); luts--; }
static u32 kms_find_device_instance(u32 gpu) { assert(gpu == 0x100); return 0U; }
static u32 nv_rs_modeset_gsp_register_mem(u32 g, u32 c, u32 d, u32 h, u32 class, u64 pa, u64 size, u32 kind, u32 f) {
    (void)g; (void)c; (void)class; (void)kind; (void)f; assert(object(d) && pa && size);
    assert(!object(h)); /* GSP-RM keeps the pages of an object it has: a new buffer needs a new one */
    add_object(h);
    return 0U;
}
#define nvdisp_core_is_c9_plus(d) ((void)(d), false)
#define nvdisp_pb_make_room(c, pb, put, n) ((c) && (pb)->cpu_va && *(put) + (n) < 4096U)
static void nvdisp_pb_push1(struct nv_rs_modeset_dma_buf *pb, u32 *put, u32 m, u32 v) {
    (void)m; (void)v; assert(pb->os_handle); *put += 8; }
#define nvdisp_pb_kickoff(c, put) ((void)(c), (void)(put))
static u32 client_free_status;
static u32 kms_rm_free_status(u32 client, u32 parent, u32 h) {
    (void)parent;
    assert(client == 0xc1 && gsp_up && !nv_rs_kms_lock.held && h);
    if (h == client) { /* the client goes with everything under it */
        if (!client_free_status) { memset(objects, 0, sizeof(objects)); live_channels = 0; hotplug_action = 0; }
        return client_free_status;
    }
    if (!object(h))
        return 0x57U;
    *object(h) = 0;
    if (is_channel(h)) { live_channels--; step('c'); }
    if (h == NV_KMS_H_NVDISPLAY) assert(!live_channels);
    return 0U;
}
static u32 nv_rs_modeset_gsp_detach_pushbuf(u32 gpu, u32 client, u32 class, u32 inst) {
    (void)gpu; (void)class; (void)inst; assert(client == 0xc1 && live_channels); return 0U;
}
static bool kms_rm_free_confirmed(u32 c, u32 p, u32 h) { (void)c; (void)p; (void)h; return true; }
static int dma_live;
static u32 page[1024];
static int nv_rs_modeset_dma_alloc(u32 gpu, u64 size, struct nv_rs_modeset_dma_buf *b) {
    (void)gpu; assert(!b->os_handle); *b = (struct nv_rs_modeset_dma_buf){ b, page, 0x1000, size }; dma_live++; return 0;
}
static void nv_rs_modeset_dma_free(struct nv_rs_modeset_dma_buf *b) {
    assert(b->os_handle && !live_channels); /* no channel may still read it */
    b->os_handle = NULL; dma_live--;
}
static int irqs;
static int nv_rs_modeset_register_irq_callback(u32 kind, u32 gpu, u32 h, u32 l, unsigned long fn, unsigned long arg,
                                               bool *armed) {
    (void)gpu; (void)h; (void)l; (void)fn; (void)arg; assert(gsp_up && (kind == 2) == (armed != NULL)); return irqs++;
}
static void nv_rs_modeset_unregister_irq_callback(u32 slot) { (void)slot; assert(gsp_up && !dev.commit_lock.held); irqs--; }
/* after the callback is gone, and outside commit_lock */
static void cancel_work_sync(int *w) { assert(w == &dev.hotplug_work && !irqs && !dev.commit_lock.held); }
static int kms_hw_detach_head_core(struct nv_rs_kms_device *d, u32 head, bool audio) {
    assert(d->heads[head].hw_active && live_channels && !audio); step('d'); return 0;
}
static void kms_close_device(struct nv_rs_kms_device *d) { assert(!d->commit_lock.held && d->refcount > 1); d->refcount--; }

/* the outputs as the running GSP-RM sees them */
static bool monitor = true, probe_fails, no_outputs, no_engine;
#ifndef IDLE_TEST /* the idle check also looks at a session that has been probed */
#define check_fresh(d) assert(!(d)->connector_probe_ok && !(d)->dp_dpy_mask && !(d)->dp_sink[8].state && !(d)->dsc_disconnected_mask); \
    assert(!(d)->dsc_teardown_fec_mask && (d)->dsc_teardown_sink_mask == 0x100)
#else
#define check_fresh(d) ((void)0)
#endif
static int kms_query_connectors(struct nv_rs_kms_device *d, struct nv_rs_kms_connector_info *c, u32 max, u32 *n) {
    assert(gsp_up && !d->session_down && d->rm_disp_ready == !no_engine && !d->commit_lock.held && max == 32 && irqs == 3);
    /* nothing is left of what was known before the sleep, but for the state of the monitor itself */
    check_fresh(d);
    step('p');
    if (probe_fails)
        return -EIO;
    *n = 1;
    d->has_physical_connectors = !no_outputs;
    if (no_outputs) { /* kms_virtual_connector_count() */
        c[0] = (struct nv_rs_kms_connector_info){ 1, 1 };
        d->connector_probe_ok = true;
        return 0;
    }
    c[0] = (struct nv_rs_kms_connector_info){ 0x100, monitor };
    d->connector_probe_ok = true; d->dp_dpy_mask = 0x100; d->dp_sink[8].state = monitor ? 1 : 2;
    return 0;
}

static int binds;
static u32 nv_rs_modeset_gsp_alloc_ctxdma(u32 g, u32 c, u32 d, u32 s, u32 ctx, u32 mem, u32 f, u64 o, u64 l) {
    (void)g; (void)c; (void)d; (void)s; (void)ctx; (void)f; (void)o; (void)l; assert(mem && gsp_up); return 0U;
}
static u32 nv_rs_modeset_gsp_bind_ctxdma(u32 g, u32 c, u32 ch, u32 ctx) {
    (void)g; (void)c; assert(object(ch));
    assert(ctx < NV_KMS_H_FB_CTX_BASE || dev.commit_lock.held); /* no resume between the binding and the commit */
    binds += ctx >= NV_KMS_H_FB_CTX_BASE; return 0U;
}
static int hw_commits;
static int kms_hw_commit_head(struct nv_rs_kms_device *d, const struct nv_rs_kms_head_commit *c, void **ctrl, u32 *put) {
    (void)ctrl; (void)put;
    if (!d->hw_channels_ready)
        return -EIO;
    if (c->enable && c->primary_mem) assert(c->primary_mem->rm_ctxdma_handle);
    if (c->enable && c->cursor_mem) assert(c->cursor_mem->rm_ctxdma_handle);
    d->heads[c->head].hw_active = c->enable && monitor; /* no link without a monitor */
    if (c->enable && !monitor)
        return -EIO;
    hw_commits++;
    return 0;
}
static int kms_validate_output_bpc_locked(struct nv_rs_kms_device *d, u32 a, u32 b, u32 c, const void *m, u32 f, bool *o) {
    (void)d; (void)a; (void)b; (void)c; (void)m; (void)f; (void)o; return 0;
}
struct nv_rs_kms_mode_timings;

static int nv_rs_drm_lifecycle_rwsem;
static void down_read(int *s) { ++*s; }
static void up_read(int *s) { --*s; }
static bool nv_rs_drm_cbs_set = true;
/* The console's window is there before DRM lights the heads, and without commit_lock: it calls into RM. */
static int renewals;
static void kms_renew_bar1_windows(struct nv_rs_kms_device *d) { assert(!d->session_down && !d->commit_lock.held); renewals++; }
static void drm_suspend(u32 gpu);
static void drm_resume(u32 gpu);
static struct { void (*gpu_suspend)(u32), (*gpu_resume)(u32); } nv_rs_drm_cbs = { drm_suspend, drm_resume };
"""

MAIN = r"""
static struct nv_rs_kms_mem_entry vram = { .mem = { .size = 4096, .is_vidmem = 1, .rm_mem_handle = 7 }, .fb_slot = 1,
                                           .scanout_vram_valid = 1 };
static struct nv_rs_kms_mem_entry cursor = { .mem = { .size = 4096, .is_vidmem = 1, .rm_mem_handle = 8 }, .fb_slot = 2,
    .scanout_vram_valid = 1 };
static struct nv_rs_kms_mem_entry plain = { .mem = { .size = 4096, .rm_mem_handle = 9, .no_scanout = 1 }, .fb_slot = 3 };
/* contiguous system memory, bound when it was allocated */
static struct nv_rs_kms_mem_entry sys = { .mem = { .size = 4096, .rm_mem_handle = 10, .rm_ctxdma_handle = 0xa0004 }, .fb_slot = 4 };
static bool refused; /* the GPU does not go to sleep after all, and GSP-RM runs on with the objects it has */
static struct nv_rs_kms_head_commit on = { .enable = 1, .primary_mem = &vram.mem, .cursor_mem = &cursor.mem };
static bool lit;

static void drm_suspend(u32 gpu) {
    struct nv_rs_kms_head_commit off = { 0 };
    assert(gpu == 0x100);
    step('S');
    if (lit)
        assert(kms_commit_head(&dev, &off) == 0);
}
static void drm_resume(u32 gpu) {
    assert(gpu == 0x100 && (dev.session_down || renewals == 1));
    renewals = 0;
    step('R');
    if (lit && kms_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0)
        assert(kms_commit_head(&dev, &on) == (monitor ? 0 : -EIO));
    else
        lit = false;
}
static void sleep_cycle(void) {
    trace[0] = 0;
    dev.heads[1].hw_win_off = dev.heads[1].crc_stop_pending = !dev.session_down; /* of channels that are about to go */
    nv_rs_ms_cb_suspend(0x100);
    assert(!dev.heads[1].hw_win_off && !dev.heads[1].crc_stop_pending);
    /* nothing of the session is left for GSP-RM's unload but the client, and memory that goes with it */
    assert(!object(NV_KMS_H_DISP_COMMON) && !object(NV_KMS_H_NVDISPLAY) && !object(NV_KMS_H_SF_USER) && !object(NV_KMS_H_HOTPLUG_EVENT));
    assert(!live_channels && !irqs && dev.session_down && !dev.rm_disp_ready && !dev.hw_channels_ready);
    assert(!vram.mem.rm_ctxdma_handle && !cursor.mem.rm_ctxdma_handle && dev.refcount == 1);
    gsp_up = false;
    for (int i = 0; i < 64 && !refused; i++) /* what on_gsp_gpu_teardown() keeps */
        if (objects[i] != NV_KMS_H_DEVICE && objects[i] != NV_KMS_H_SUBDEVICE)
            objects[i] = 0;
    assert(kms_commit_head(&dev, &on) == -EIO && kms_validate_mode(&dev, 0, 0, 0, NULL, 0) == -EIO);
    gsp_up = true;
    nv_rs_ms_cb_resume(0x100);
    assert(dev.refcount == 1 && !dev.commit_lock.held && !nv_rs_kms_lock.held && !nv_rs_drm_lifecycle_rwsem);
}

int main(void) {
    LIST_INIT(&nv_rs_kms_devices);
    LIST_INIT(&dev.mem_list);
    dev.refcount = 1; dev.gpu_id = 0x100; dev.rm_open = dev.has_physical_connectors = true;
    dev.caps.core_channel_class = 0xc57d; dev.caps.window_channel_class = 0xc57e; dev.caps.cursor_channel_class = 0xc57a;
    dev.caps.disp_class = 0xc570; dev.caps.sf_user_class = 0xc571; dev.caps.display_present = 1; dev.disp_bar0 = dev.disp_fe = page;
    for (int i = 0; i < NV_RS_KMS_MAX_HEADS; i++)
        dev.heads[i].vblank_irq_slot = -1;
    list_add_tail(&dev.link, &nv_rs_kms_devices);
    list_add_tail(&vram.link, &dev.mem_list);
    list_add_tail(&cursor.link, &dev.mem_list);
    list_add_tail(&plain.link, &dev.mem_list);
    list_add_tail(&sys.link, &dev.mem_list);
    kms_init_rm_display_session(&dev);
    assert(dev.h_client == 0xc1 && dev.num_heads == 2);
    kms_register_irqs(&dev);
    assert(irqs == 3 && kms_core_session_complete(&dev));
    dev.boot_display_mask = dev.ca_boot_dpy = 0x2000; dev.ca_boot_head = 1; dev.ca_boot_sor = 2;

    /* A buffer is bound to Core and both windows once, not at every flip; a page-backed one without mapping never. */
    lit = true;
    assert(kms_commit_head(&dev, &on) == 0 && kms_commit_head(&dev, &on) == 0 && binds == 6);
    assert(kms_prepare_scanout(&dev, &plain.mem) == 0 && !plain.mem.rm_ctxdma_handle);

    /* what was known of the outputs before the sleep */
    dev.connector_probe_ok = true;
    dev.dp_dpy_mask = dev.dsc_disconnected_mask = dev.dsc_teardown_sink_mask = dev.dsc_teardown_fec_mask = 0x100;
    dev.dp_sink[8].state = dev.dp_sink[9].state = dev.dp_sink[10].state = 1;
    dev.dp_link_down_mask = 0x400; /* DPMS put this monitor to sleep: it may not answer the probe */
    dev.hdmi_sink[11].probed = 1; dev.hdmi_dpy_mask = dev.hdmi_pending_disable_mask = 0x800; dev.edp_dpy_mask = 0x100;
    dev.heads[1].hw_10bpc = true;
    u32 gen = dev.dp_sink_gen[8] = 7;
    u32 dsc_gen = dev.dsc_teardown_gen;

    /* DRM's heads go off first, then the five channels; the session is back, with the same client,
     * and the outputs are probed again before DRM lights the head. */
    dev.dp_manual_enabled = true;
    dev.core_put = dev.win_put[1] = 64;
    dev.heads[0].lut_slot = 2; dev.heads[0].lut_used = 3; dev.heads[0].ilut_custom = dev.heads[0].olut_custom = true;
    sleep_cycle();
    assert(!strcmp(trace, "ScccccpR") && roots == 1 && dev.dp_sink_gen[8] != gen);
    assert(dev.dsc_teardown_gen != dsc_gen);
    assert(!dev.dp_sink[9].state && dev.dp_sink[10].state == 1 && dev.dp_link_down_mask == 0x400);
    assert(!dev.hdmi_sink[11].probed && !dev.hdmi_dpy_mask && !dev.hdmi_pending_disable_mask && !dev.edp_dpy_mask);
    assert(!dev.heads[1].hw_10bpc);
    assert(lit && dev.heads[0].hw_active && binds == 12 && irqs == 3 && !dev.session_down && !dev.dp_manual_enabled);
    assert(dma_live == 6 && live_channels == 5 && !errors && hotplug_events == 2);
    assert(fe_stops == 1 && luts == (int)NVDISP_LUT_SLOTS && dev.color_ready);
    assert(!dev.heads[0].lut_slot && !dev.heads[0].lut_used && !dev.heads[0].ilut_custom && !dev.heads[0].olut_custom);
    assert(dev.boot_display_mask == 0x2000 && dev.ca_boot_dpy == 0x2000 && dev.ca_boot_head == 1 && dev.ca_boot_sor == 2);

    /* The same when the suspend is refused after the display went down. */
    refused = true;
    sleep_cycle();
    assert(!strcmp(trace, "ScccccpR") && lit && !dev.session_down && !errors && dma_live == 6 && live_channels == 5);
    refused = false;

    /* System memory that had a binding gets it again, once per sleep. */
    struct nv_rs_kms_head_commit on_sys = { .enable = 1, .primary_mem = &sys.mem };
    int before = binds;
    assert(!sys.mem.rm_ctxdma_handle && kms_commit_head(&dev, &on_sys) == 0 && kms_commit_head(&dev, &on_sys) == 0);
    assert(sys.mem.rm_ctxdma_handle == 0xa0004 && binds == before + 3 && !sys.mem.no_scanout);
    assert(kms_commit_head(&dev, &on) == 0);

    /* A head that DRM does not know of is detached before its channel goes. */
    lit = false;
    sleep_cycle();
    assert(!strcmp(trace, "SdcccccpR") && !dev.heads[0].hw_active);

    /* The monitor is gone after the sleep: the session is back, the head is dark, and that shows. When the monitor
     * comes back, the next commit lights it. A probe that fails does not cost the session. */
    lit = true;
    assert(kms_commit_head(&dev, &on) == 0 && nv_rs_kms_head_lit(&dev, 0) && !nv_rs_kms_head_lit(&dev, 9));
    monitor = false;
    sleep_cycle();
    assert(!dev.session_down && dev.dp_sink[8].state == 2 && !nv_rs_kms_head_lit(&dev, 0) && !errors);
    /* a device without outputs or without display registers has nothing to light */
    dev.has_physical_connectors = false;
    assert(nv_rs_kms_head_lit(&dev, 0));
    dev.has_physical_connectors = true;
    dev.disp_bar0 = NULL;
    assert(nv_rs_kms_head_lit(&dev, 0));
    dev.disp_bar0 = page;
    monitor = true;
    assert(kms_commit_head(&dev, &on) == 0 && nv_rs_kms_head_lit(&dev, 0));
    probe_fails = true;
    sleep_cycle();
    assert(!dev.session_down && nv_rs_kms_head_lit(&dev, 0) && errors == 1);
    probe_fails = false;
    errors = 0;

    /* One window is refused: no partial session, no callbacks, everything is refused, and DRM keeps its heads off. */
    lit = true;
    assert(kms_commit_head(&dev, &on) == 0);
    windows = 1;
    sleep_cycle();
    assert(!lit && dev.session_down && errors == 1 && irqs == 0 && live_channels == 0);
    assert(!object(NV_KMS_H_DISP_COMMON) && !object(NV_KMS_H_NVDISPLAY) && !object(NV_KMS_H_SF_USER) && !object(NV_KMS_H_HOTPLUG_EVENT));
    assert(kms_commit_head(&dev, &on) == -EIO && !nv_rs_kms_head_lit(&dev, 0));

    /* The next sleep tries again, without a second teardown. */
    windows = 2;
    sleep_cycle();
    assert(!strcmp(trace, "SpR") && !dev.session_down && errors == 1 && irqs == 3 && dma_live == 6);
    lit = true;
    assert(kms_commit_head(&dev, &on) == 0);

    /* Another GPU, a GPU that is going away, a device that never had a display session. */
    nv_rs_drm_cbs_set = false;
    trace[0] = 0;
    nv_rs_ms_cb_suspend(0x200);
    dev.removing = true;
    nv_rs_ms_cb_suspend(0x100);
    dev.removing = false;
    dev.rm_disp_ready = false;
    nv_rs_ms_cb_suspend(0x100);
    assert(!trace[0] && !dev.session_down && irqs == 3 && dev.refcount == 1);
    return 0;
}
"""

IDLE_MOCK = r"""
#define IDLE_TEST 1
#define NV_RS_KMS_MAX_CONNECTORS 32
#define kzalloc(size, flags) calloc(1, size)
#define kms_dev_removing_locked(d) ((d)->removing)
#define min(a, b) ((a) < (b) ? (a) : (b))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define msecs_to_jiffies(ms) (ms)
#define to_delayed_work(w) container_of(w, struct delayed_work, work)
#define atomic_read(v) (*(v))
#define list_empty(h) ((h)->next == (h))
static int system_freezable_wq, queued, kicked;
#define mod_delayed_work(wq, w, t) ((void)(wq), (void)(w), assert((t) == 0), kicked++)
#define atomic_set(v, n) (*(v) = (n))
static int atomic_xchg(int *v, int n) { int o = *v; *v = n; return o; }
#define queue_delayed_work(wq, w, t) ((void)(wq), (void)(w), (void)(t), queued++)
static int hotplug_busy;
#define work_busy(w) ((void)(w), hotplug_busy)
static u32 pending_dsc;
#define kms_dp_pending_dsc_mask(d) ((void)(d), pending_dsc)
#define nv_rs_modeset_dma_reclaim(gpu) ((void)(gpu))
#define spin_lock_irqsave(l, f) ((void)(l), (void)((f) = 0))
#define spin_unlock_irqrestore(l, f) ((void)(l), (void)(f))
#define LIST_HEAD(name) struct list_head name = { &(name), &(name) }
#define INIT_LIST_HEAD(h) LIST_INIT(h)
#define list_splice_init(from, to) assert(list_empty(from) && list_empty(to))
#define kms_release_retained_mem_list(l, gpu) assert(list_empty(l) && (gpu) == 0x100)
static u64 nv_rs_retire_seq_gen;
#define atomic64_inc_return(v) (++*(v))
#define NOTIFY_DONE 0
struct notifier_block { int n; };
static LIST_HEAD(nv_rs_retained_session_list);
struct sg_table; struct module; struct nv_rs_kms_semsurf;
/* the core: the opens of this module, the other users of the GPU, and what the firmware reported */
static int opens = 1, open_rc, others, wakes;
static bool armed = true;
static int kept; /* buffers of a client that GSP-RM did not confirm freed */
static void nv_rs_modeset_dma_park(struct nv_rs_modeset_dma_buf *b, u32 gpu, u32 client) {
    assert(gpu == 0x100 && client == 0xc1); memset(b, 0, sizeof(*b)); kept++; }
static int nv_rs_modeset_open_gpu(u32 gpu, void *sp) {
    (void)sp; assert(gpu == 0x100 && !opens && !dev.commit_lock.held && !nv_rs_kms_lock.held);
    if (open_rc) return open_rc;
    opens++; wakes++; memset(objects, 0, sizeof(objects)); hotplug_action = 0; gsp_up = true; return 0;
}
static void nv_rs_modeset_close_gpu(u32 gpu, void *sp) {
    (void)sp; assert(gpu == 0x100 && opens == 1 && !dev.h_client && !dev.rm_open && !live_channels && !luts && !irqs);
    for (struct list_head *l = nv_rs_retained_session_list.next; l != &nv_rs_retained_session_list; l = l->next) {
        struct nv_rs_kms_retained_session *k = container_of(l, struct nv_rs_kms_retained_session, link);
        assert(k->gpu_id == 0x100 && k->h_client == 0xc1);
        kept += k->core_pb.os_handle != NULL;
        for (int i = 0; i < NV_RS_KMS_MAX_HEADS; i++) kept += (k->win_pb[i].os_handle != NULL) + (k->crc_notifier_buf[i].os_handle != NULL);
    }
    assert(dma_live == kept && !kept == !client_free_status);
    for (int i = 0; i < 64 && !kept; i++) assert(!objects[i]);
    opens--; gsp_up = others > 0;
}
static int nv_rs_modeset_power_users(u32 gpu) { assert(gpu == 0x100); return armed ? opens + others : -ENODEV; }
/* the GPU is awake again with a new GSP-RM, so what was kept can go */
static void kms_retire_retained_sessions(u32 gpu, bool filter) {
    assert(gpu == 0x100 && filter && opens == 1 && gsp_up && !dev.h_client && !dev.commit_lock.held);
    if (!list_empty(&nv_rs_retained_session_list)) free(container_of(nv_rs_retained_session_list.next, struct nv_rs_kms_retained_session, link));
    LIST_INIT(&nv_rs_retained_session_list); dma_live -= kept; kept = 0;
}
static int kms_device_perm_rm_inst(struct nv_rs_kms_device *d, u32 *inst) { assert(d->h_client); *inst = 0; return 0; }
static struct nv_rs_kms_mem_entry vram = { .mem = { .size = 4096, .is_vidmem = 1, .rm_mem_handle = 7 }, .fb_slot = 1, .scanout_vram_valid = 1 };
static struct nv_rs_kms_memory *kms_alloc_memory(struct nv_rs_kms_device *d, u64 size, u8 bl, u8 comp, u32 flags) {
    (void)size; (void)bl; (void)comp; (void)flags; assert(d->h_client && !d->session_down && d->idle_users == 1);
    list_add_tail(&vram.link, &d->mem_list); return &vram.mem; }
static int released_refs;
static struct nv_rs_kms_device *export_dev;
static int kms_export_dmabuf_sgt_fd(struct nv_rs_kms_device *d, const struct sg_table *t, u64 size, u32 fd,
                                    void (*rel)(void *), void *priv, struct module *own) {
    (void)t; (void)size; (void)fd; (void)rel; (void)priv; (void)own;
    released_refs++; export_dev = d; return d ? 0 : -EINVAL; }
static void drm_suspend(u32 gpu) { (void)gpu; }
static void drm_resume(u32 gpu) { (void)gpu; }
"""

IDLE_MAIN = r"""
static struct nv_rs_kms_connector_info conns[32];
static u32 count;
static void ticks(int n) { while (n--) { int q = queued; kms_idle_work_fn(&dev.idle_work.work); assert(queued == q + 1); } }
static bool off(void) {
    assert(!dev.idle_lock.held && !dev.commit_lock.held && !nv_rs_kms_lock.held && !dev.idle_users);
    assert(dev.released == !opens && dev.released == !dev.rm_open && dev.released == dev.session_down);
    return dev.released;
}
static void acpi_event(void) { int k = kicked; kms_display_change(NULL, 0x200, NULL); assert(kicked == k); kms_display_change(NULL, 0x100, NULL); assert(kicked == k + 1); }
static void go_off(void) { ticks(20); assert(off()); wakes = 0; }

int main(void) {
    LIST_INIT(&nv_rs_kms_devices);
    LIST_INIT(&dev.mem_list);
    LIST_INIT(&dev.retained_mem_list);
    dev.refcount = 1; dev.gpu_id = 0x100; dev.rm_open = dev.has_physical_connectors = dev.drm_ref = true;
    dev.caps.core_channel_class = 0xc57d; dev.caps.window_channel_class = 0xc57e; dev.caps.cursor_channel_class = 0xc57a;
    dev.caps.disp_class = 0xc570; dev.caps.sf_user_class = 0xc571; dev.caps.display_present = 1; dev.disp_bar0 = dev.disp_fe = page;
    for (int i = 0; i < NV_RS_KMS_MAX_HEADS; i++)
        dev.heads[i].vblank_irq_slot = -1;
    list_add_tail(&dev.link, &nv_rs_kms_devices);
    kms_init_rm_display_session(&dev);
    kms_register_irqs(&dev);
    struct nv_rs_kms_head_commit on = { .enable = 1, .primary_mem = &vram.mem }, dark = { 0 };

    /* A connected monitor keeps the GPU on, and is looked at once, not at every tick. */
    trace[0] = 0;
    ticks(20);
    assert(!off() && !strcmp(trace, "p") && irqs == 3);
    /* It is unplugged while the system sleeps, which no interrupt tells. */
    nv_rs_ms_cb_suspend(0x100);
    monitor = false;
    nv_rs_ms_cb_resume(0x100);
    ticks(5);
    assert(off());
    monitor = true;
    acpi_event();
    ticks(20);
    assert(!off() && dev.idle_monitor);
    /* It is unplugged: the interrupt makes the next look possible. Not in one tick, and nothing is left behind. */
    monitor = false;
    dev.idle_monitor = false;
    dev.idle_ticks = 0;
    ticks(4);
    assert(!off());
    ticks(1);
    assert(off() && !errors && dev.disp_bar0);

    /* Probes, an EDID read's guard and the switch-off of a dark head do not wake it. A sleep passes it by. */
    wakes = hotplugs = 0;
    ticks(50);
    count = 9;
    assert(kms_drm_query_connectors(&dev, conns, 32, &count) == 0 && count == 1 && conns[0].dpy_id == 0x100 && !conns[0].connected);
    assert(kms_drm_query_connectors(&dev, conns, 0, &count) == 0 && count == 0);
    assert(kms_drm_commit_head(&dev, &dark) == 0);
    nv_rs_ms_cb_suspend(0x100);
    nv_rs_ms_cb_resume(0x100);
    assert(off() && !wakes && dev.refcount == 1);

    /* A buffer wakes it, with a complete session, and keeps it on; so does a lit head. */
    monitor = true;
    assert(kms_drm_alloc_memory(&dev, 4096, 0, 0, 0) == &vram.mem && wakes == 1 && !off());
    assert(irqs == 3 && live_channels == 5 && kms_core_session_complete(&dev) && hotplugs == 0x100); /* and clients probe again */
    monitor = false; dev.idle_monitor = false;
    ticks(20);
    assert(!off());
    monitor = true;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0 && kms_drm_commit_head(&dev, &on) == 0 && dev.heads[0].hw_active);
    LIST_INIT(&dev.mem_list);
    monitor = false; dev.idle_monitor = false;
    ticks(20);
    assert(!off());
    assert(kms_drm_commit_head(&dev, &dark) == 0);
    go_off();

    /* The modeset itself wakes it too. */
    monitor = true;
    assert(kms_drm_commit_head(&dev, &on) == 0 && wakes == 1 && dev.heads[0].hw_active);
    monitor = false; dev.idle_monitor = false;
    assert(kms_drm_commit_head(&dev, &dark) == 0);
    go_off();

    /* Each of these keeps the session: another user of the GPU, of the device, a call under way, a cleanup that waits,
     * a semaphore surface, a hotplug under way, and a failed look. */
    assert(kms_idle_get(&dev, true) == 0);
    ticks(20); assert(!dev.released); kms_idle_put(&dev);
    others = 1; ticks(20); assert(!off()); others = 0;
    dev.refcount = 2; ticks(20); assert(!off()); dev.refcount = 1;
    pending_dsc = 1; ticks(20); assert(!off()); pending_dsc = 0;
    dev.semsurf_dups = 1; ticks(20); assert(!off()); dev.semsurf_dups = 0;
    hotplug_busy = 1; ticks(20); assert(!off() && irqs == 3); hotplug_busy = 0;
    probe_fails = true; ticks(20); assert(!off() && irqs == 3); probe_fails = false;
    ticks(4); assert(kms_idle_get(&dev, true) == 0); kms_idle_put(&dev); ticks(4); assert(!off()); /* starts over */
    go_off();

    /* A short use of the GPU by others does not bring the session back, a longer one does; the firmware's event at once. */
    others = 1; gsp_up = true; ticks(1); others = 0; gsp_up = false; ticks(1);
    others = 1; gsp_up = true; ticks(1); assert(off());
    ticks(1); assert(!off() && wakes == 1);
    others = 0;
    go_off();
    monitor = true; hotplugs = 0; acpi_event();
    ticks(1); assert(!off() && wakes == 1 && hotplugs == 0x100);
    monitor = false; dev.idle_monitor = false;
    go_off();

    /* The wake fails: the caller hears it, the exporter's references are given back, the device stays released, and the
     * work does not try again at once. */
    errors = 0;
    open_rc = -EIO;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == -EIO && kms_drm_commit_head(&dev, &on) == -EIO);
    assert(!kms_drm_alloc_memory(&dev, 4096, 0, 0, 0) && off());
    assert(kms_drm_export_dmabuf_sgt_fd(&dev, NULL, 0, 0, NULL, NULL, NULL) == -EIO && released_refs == 1 && errors == 4);
    assert(!export_dev); /* no export that works while the caller hears an error */
    acpi_event();
    ticks(1); assert(errors == 5);
    /* The event is not lost: one more attempt, and then no more, also with nobody else on the GPU. */
    ticks(59); assert(errors == 5 && off());
    ticks(1); assert(errors == 6 && off());
    ticks(200); assert(errors == 6);
    others = 1; ticks(2); assert(errors == 7); ticks(59); assert(errors == 7); ticks(3); assert(errors == 8);
    others = 0; ticks(100); assert(errors == 8);
    acpi_event(); ticks(1); assert(errors == 9);
    open_rc = 0; ticks(60); assert(!off() && !dev.idle_retry);
    go_off();
    windows = 1; /* a session that is not complete is none */
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == -EIO && off() && !live_channels && !dma_live && !irqs);
    windows = 2;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0 && !off());

    /* RM does not confirm the free of the client, at a release and at a return that fails: the firmware may still use
     * the channels' buffers, so they stay until the GPU has been on again. */
    client_free_status = 0xffff;
    go_off();
    assert(kept == 6 && dma_live == 6 && !dev.core_pb.os_handle && !dev.notify_pb.os_handle);
    windows = 1;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == -EIO && off() && kept > 0 && dma_live == kept);
    windows = 2;
    client_free_status = 0;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0 && !off() && !kept && dma_live == 6);
    go_off();

    /* A GPU that is being removed is not opened again. */
    dev.removing = true;
    acpi_event();
    ticks(1);
    assert(kms_drm_commit_head(&dev, &on) == -ENODEV && off() && !wakes);
    dev.removing = false; dev.idle_ticks = 0;

    /* A GPU without outputs: the virtual one is no monitor, stays connected for clients, and its return is no news. */
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0);
    no_outputs = true;
    go_off();
    hotplugs = 0;
    assert(kms_drm_query_connectors(&dev, conns, 32, &count) == 0 && count == 1 && conns[0].dpy_id == 1 && conns[0].connected);
    assert(!wakes && kms_drm_alloc_memory(&dev, 4096, 0, 0, 0) && wakes == 1 && !off() && !hotplugs);
    ticks(20); assert(!off()); /* the buffer */
    LIST_INIT(&dev.mem_list);
    go_off();
    /* Without a display engine there is no session either, only the client; one that has the engine needs it back. */
    assert(dev.session_had_core && kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0);
    dev.caps.display_present = 0; dev.caps.core_channel_class = dev.caps.window_channel_class = 0; no_engine = true;
    kms_unregister_irqs(&dev); mutex_lock(&dev.commit_lock);
    kms_end_session_locked(&dev); kms_free_session_buffers_locked(&dev); mutex_unlock(&dev.commit_lock);
    dev.session_had_core = false;
    dev.session_down = false; kms_register_irqs(&dev); errors = 0;
    for (int i = 0; i < 3; i++) {
        go_off();
        assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0 && wakes == 1 && !off() && !dev.rm_disp_ready && !errors);
    }
    /* A client that is not complete is a failed wake, and an open that this module does not have is not given back. */
    go_off();
    no_subdevice = true;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == -EIO && off());
    no_subdevice = false;
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0);
    dev.rm_open = false; ticks(20); assert(!dev.released); dev.rm_open = true;
    go_off();
    dev.caps.display_present = 1; dev.caps.core_channel_class = 0xc57d; dev.caps.window_channel_class = 0xc57e;
    dev.session_had_core = true; no_engine = no_outputs = false; monitor = false;

    /* Without runtime D3 the work ends by itself, and nothing is given back. */
    assert(kms_drm_validate_mode(&dev, 0, 0, 0, NULL, 0) == 0);
    armed = false;
    dev.idle_ticks = 0;
    ticks(4);
    int q = queued;
    kms_idle_work_fn(&dev.idle_work.work);
    assert(queued == q && !off());
    return 0;
}
"""

PM_MOCK = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define HZ 1000
static unsigned long jiffies;
#define dev_warn(...) ((void)0)
struct device { int d; };
struct pci_dev { struct device dev; };
struct nv_rs_gpu_owner { int o; };
enum { NV_RS_PM_ACTION_STANDBY = 1 };
static struct pci_dev pdev;
static struct nv_rs_gpu_owner owner_state;
static char trace[16];
static void step(char c) { trace[strlen(trace)] = c; }
static bool opened, alive, display_kills;
static struct pci_dev *to_pci_dev(struct device *d) { (void)d; return &pdev; }
#define pci_get_drvdata(p) ((void)(p), &owner_state)
#define nv_rs_pm_flush_runtime_err_recovery(o) ((void)(o))
#define nv_rs_gpu_owner_state(o) ((void *)(o))
#define nv_rs_gpu_owner_runtime_active(o) ((void)(o), true)
static int nv_rs_gpu_pm_suspend_begin(void *g, u32 a, bool r, u32 *id) { (void)g; (void)a; (void)r; *id = 0x100; return 1; }
#define nv_rs_gpu_pm_forget_heap_zero(id) ((void)(id))
#define nv_rs_pci_save_state_master_disabled(p) ((void)(p), 0)
#define nv_rs_gpu_owner_trylock_diagnostic_open(o) ((void)(o), !opened)
#define nv_rs_gpu_owner_unlock_diagnostic_open(o) ((void)(o))
#define nv_rs_gpu_pm_suspend_rollback(g) ((void)(g), step('r'))
static int nv_rs_gpu_pm_verify_alive(void *g) { (void)g; return alive ? 0 : -ENODEV; }
static void nv_rs_modeset_notify_suspend(u32 id) { assert(id == 0x100 && alive); step('D'); alive = !display_kills; }
#define nv_rs_rmapi_revoke_runtime_userd(id, lost) ((void)(id), (void)(lost), 0)
static bool bar1_busy;
#define nv_rs_dmabuf_block_pdev_pm(p) ((void)(p), 1ULL)
#define nv_rs_rmapi_pm_bar1_begin(id, seq) ((void)(id), (void)(seq), 1ULL)
#define nv_rs_rmapi_revoke_runtime_userd_bounded(id, lost, t) ((void)(id), (void)(lost), (void)(t), bar1_busy ? -EBUSY : 0)
#define nv_rs_dmabuf_quiesce_pdev_bounded(p, t, l) ((void)(p), (void)(t), (void)(l), 0)
#define nv_rs_dmabuf_restore_pdev_bounded(p, t, g) ((void)(p), (void)(t), (void)(g))
#define nv_rs_rmapi_rollback_pm_bar1_bounded(id, t, r, g, s) ((void)(id), (void)(t), (void)(r), (void)(g), (void)(s))
#define nv_rs_dmabuf_commit_pdev_suspend(p) ((void)(p))
#define nv_rs_rmapi_commit_pm_bar1_suspend(id) step('B')
#define nv_rs_pm_revoke_lost_bus_master(p, o, id) ((void)(p), (void)(o), (void)(id))
#define nv_rs_pm_queue_modeset_resume(o) ((void)(o), step('Q'))
static int nv_rs_pm_suspend_lost(struct pci_dev *p, struct nv_rs_gpu_owner *o, u32 id, bool r) { (void)r; (void)p; (void)o; (void)id; step('L'); return 0; }
static int nv_rs_pm_suspend_alive(struct pci_dev *p, struct nv_rs_gpu_owner *o, u32 id, bool r) { (void)r; (void)p; (void)o; (void)id; step('A'); return 0; }
static int nv_rs_pm_do_resume(struct device *d) { (void)d; assert(0); return 0; }
"""

PM_MAIN = r"""
static const char *suspend(bool is_open, bool is_alive, bool kills, int want) {
    memset(trace, 0, sizeof(trace));
    opened = is_open; alive = is_alive; display_kills = kills;
    assert(nv_rs_pm_do_suspend(&pdev.dev, 0) == want);
    return trace;
}
int main(void) {
    assert(!strcmp(suspend(false, true, false, 0), "DBA")); /* the display goes before its BAR1 windows */
    bar1_busy = true;
    assert(!strcmp(suspend(false, true, false, -EBUSY), "DrQ")); /* a refused suspend brings the display back */
    bar1_busy = false;
    assert(!strcmp(suspend(false, false, false, 0), "L")); /* a lost GPU: no display teardown, so no RPC */
    assert(!strcmp(suspend(false, true, true, 0), "DL"));  /* lost during the display teardown */
    assert(!strcmp(suspend(true, false, false, 0), "L"));
    assert(!strcmp(suspend(true, true, false, -EBUSY), "r"));
    return 0;
}
"""


WINDOW_MOCK = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define READ_ONCE(x) (x)
#define pr_warn(...) ((void)warnings++)
#define pr_info(...) ((void)0)
static inline int kms_failed(int rc) { return rc; }
#define kms_fail(rc, ...) kms_failed(rc)
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
struct mutex { bool held; };
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }
struct list_head { struct list_head *next, *prev; };
#define list_for_each_entry(p, h, m) \
    for (p = container_of((h)->next, __typeof__(*p), m); &p->m != (h); p = container_of(p->m.next, __typeof__(*p), m))
static void list_init(struct list_head *h) { h->next = h->prev = h; }
static void list_add_tail(struct list_head *n, struct list_head *h) {
    n->next = h; n->prev = h->prev; h->prev->next = n; h->prev = n;
}
struct nv_rs_kms_bar1_revoker { struct list_head link; int (*restore)(struct nv_rs_kms_bar1_revoker *, bool, unsigned long); bool text_console; };
struct nv_rs_kms_memory { u64 size, vram_offset, bar1_phys, bar1_cookie; u32 refcount, rm_mem_handle;
    u8 is_vidmem; bool bar1_revoked, bar1_suspended, bar1_peer_suspended, bar1_zap_done; struct mutex bar1_lock, bar1_revoke_lock;
    struct list_head bar1_revokers; };
struct nv_rs_kms_mem_entry { struct list_head link; struct nv_rs_kms_memory mem; u64 bar1_renew_pass; };
struct nv_rs_kms_device { u32 gpu_id, h_client, refcount; bool bar1_quiesced, removing; u64 bar1_revoke_epoch, bar1_renew_pass; struct list_head mem_list; };
struct nv_rs_modeset_vram_alloc { u64 bar1_phys; };
static struct mutex nv_rs_kms_lock;
static int warnings, map_rc, maps, restored;
static u64 unmapped;
static bool revoke_during_map, revoke_during_restore;
static struct nv_rs_kms_device dev;
#define kms_dev_removing_locked(d) ((d)->removing)
#define kms_scanout_vram_unresolved(m) ((void)(m), false)
/* like the real one, it also returns true when a new suspend has revoked the window */
static bool kms_restore_mem_bar1_revokers(u32 g, struct nv_rs_kms_memory *m, bool h, unsigned long l) {
    (void)g; (void)h; (void)l; assert(!m->bar1_revoked && m->bar1_phys);
    m->bar1_revoked = revoke_during_restore; restored += !revoke_during_restore; return true;
}
static int nv_rs_modeset_query_rm_mem(u32 c, u32 h, struct nv_rs_modeset_vram_alloc *q) { (void)c; (void)h; (void)q; return -ENOENT; }
static int nv_rs_modeset_vram_bar1_info(u32 g, u64 o, u64 s, u64 *p) { (void)g; (void)o; (void)s; (void)p; return -ERANGE; }
static int nv_rs_modeset_bar1_map(u32 g, u64 o, u64 s, u64 *phys, u64 *cookie) {
    (void)g; (void)o; (void)s; assert(!nv_rs_kms_lock.held);
    dev.bar1_revoke_epoch += revoke_during_map;
    if (map_rc) return map_rc;
    maps++; *phys = 0xe0000000; *cookie = 0x200 + maps; return 0;
}
static void nv_rs_modeset_bar1_unmap(u32 g, u64 c) { (void)g; assert(!nv_rs_kms_lock.held && c); unmapped = c; }
static void kms_release_bar1_refs(struct nv_rs_kms_device *d, struct nv_rs_kms_mem_entry *e, bool h, unsigned long l) {
    (void)h; (void)l; d->refcount--; e->mem.refcount--; }
"""

WINDOW_MAIN = r"""
static int can_restore(struct nv_rs_kms_bar1_revoker *r, bool h, unsigned long d) { (void)r; (void)h; (void)d; return 0; }
static struct nv_rs_kms_mem_entry console, dumb, fixed;
static struct nv_rs_kms_bar1_revoker console_rev = { .restore = can_restore, .text_console = true },
    dumb_rev = { .restore = can_restore }; /* as nv_rs_gem_restore_bar1() */
static void add(struct nv_rs_kms_mem_entry *e, struct nv_rs_kms_bar1_revoker *r, u64 cookie) {
    e->mem = (struct nv_rs_kms_memory){ .size = 4096, .is_vidmem = 1, .refcount = 1, .bar1_phys = 0xd0000000, .bar1_cookie = cookie };
    list_init(&e->mem.bar1_revokers);
    if (r) list_add_tail(&r->link, &e->mem.bar1_revokers);
    list_add_tail(&e->link, &dev.mem_list);
}
static void suspend(void) { /* what the commit of a suspend leaves behind */
    dev.bar1_revoke_epoch++;
    console.mem.bar1_revoked = console.mem.bar1_zap_done = dumb.mem.bar1_revoked = dumb.mem.bar1_zap_done = true;
    warnings = restored = 0; unmapped = 0;
}
int main(void) {
    list_init(&dev.mem_list);
    dev.refcount = 1; dev.gpu_id = 0x100;
    add(&fixed, NULL, 0); add(&dumb, &dumb_rev, 0x101); add(&console, &console_rev, 0x102);

    /* the console has a new window; the others are left alone */
    suspend();
    kms_renew_bar1_windows(&dev);
    assert(!console.mem.bar1_revoked && !console.mem.bar1_zap_done && console.mem.bar1_phys == 0xe0000000);
    assert(console.mem.bar1_cookie == 0x201 && unmapped == 0x102 && restored == 1 && maps == 1 && !warnings);
    assert(dumb.mem.bar1_revoked && dumb.mem.bar1_cookie == 0x101 && !fixed.mem.bar1_revoked && fixed.mem.bar1_phys);

    /* nothing was revoked: nothing to do */
    kms_renew_bar1_windows(&dev);
    assert(maps == 1 && restored == 1);

    /* no room: the console stays without a window, and that shows; the next resume tries again */
    suspend();
    map_rc = -ENOMEM;
    kms_renew_bar1_windows(&dev);
    assert(!console.mem.bar1_phys && !console.mem.bar1_cookie && !restored && warnings == 1);
    map_rc = 0;
    kms_renew_bar1_windows(&dev);
    assert(console.mem.bar1_phys && console.mem.bar1_cookie && restored == 1 && warnings == 1);

    /* revoked again before the restore: no success is reported */
    suspend();
    revoke_during_restore = true;
    kms_renew_bar1_windows(&dev);
    assert(!restored && warnings == 1);
    revoke_during_restore = false;

    /* somebody may still use the old window: it stays, and that shows */
    suspend();
    console.mem.bar1_zap_done = false;
    kms_renew_bar1_windows(&dev);
    assert(!unmapped && !restored && warnings == 1 && console.mem.bar1_cookie);

    /* another suspend begins while the window is mapped: it is given back, not published */
    suspend();
    revoke_during_map = true;
    kms_renew_bar1_windows(&dev);
    assert(!console.mem.bar1_phys && !console.mem.bar1_cookie && !restored && unmapped == 0x200 + (u64)maps);
    revoke_during_map = false;
    assert(kms_map_bar1(&dev, &console.mem) == 0);

    /* a quiesce or a removal: the old state stays */
    suspend();
    dev.bar1_quiesced = true;
    kms_renew_bar1_windows(&dev);
    dev.bar1_quiesced = false; dev.removing = true;
    kms_renew_bar1_windows(&dev);
    assert(console.mem.bar1_revoked && console.mem.bar1_cookie && !unmapped && !restored && warnings == 2);
    assert(dev.refcount == 1 && console.mem.refcount == 1 && dumb.mem.refcount == 1 && !nv_rs_kms_lock.held);
    return 0;
}
"""


class ModesetSessionResume(unittest.TestCase):
    def build_and_run(self, program):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe"
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-x", "c", "-", "-o", probe],
                           input=program, text=True, check=True)
            subprocess.run([probe], check=True, timeout=15)

    def session_program(self, mock, extra, main):
        # extract_function() ends at the first brace in column 0, and a macro inside a function has one
        source = MODESET_SOURCE.read_text().replace("\n} while (0)", "\n\t} while (0)")
        defines = re.findall(r"^#define (?:NV_KMS_H_|NV01_EVENT_|NV2080_|NVDISP_|NV_UDISP_|NV0073_CMD_|KMS_IDLE_)\w+[ \t]+[^\n]*[^\\\n]$", source, re.M)
        structs = [re.search(r"^struct %s \{.*?^\}[^;]*;" % name, source, re.M | re.S).group() for name in (
            "nv0073_get_num_heads_params", "nv_rs_kms_event_alloc_params", "nvdisp_dma_ch_alloc_params", "nvdisp_pio_ch_alloc_params", "nv_rs_kms_retained_session")]
        header, rm_side = HEADER.split("/* what happened, in order */")
        funcs = [extract_function(source, f"static {name}(") for name in (
            "bool kms_rm_free_done", "void kms_rm_free", "u32 kms_register_sysmem_ctxdma", "bool kms_alloc_bind_ctxdma", "bool kms_core_session_complete", "void kms_register_irqs", "void kms_unregister_irqs",
            "void kms_stop_fe_pbclient", "u32 kms_set_hotplug_notification", "void kms_register_hotplug_event", "void kms_free_display_channels",
            "struct nv_rs_kms_device *kms_get_rm_device", "u32 kms_dp_sink_bump_obs_locked", "void kms_forget_connectors",
            "void kms_init_rm_display_session", "void kms_end_session_locked", "u32 kms_reprobe_connectors",
            "void kms_suspend_session", "void kms_free_luts_locked", "void kms_free_session_buffers_locked", "bool kms_renew_session_locked",
            "void kms_resume_session", "void nv_rs_ms_cb_suspend", "void nv_rs_ms_cb_resume", "int kms_prepare_scanout",
            "int kms_validate_mode", "int kms_commit_head", *extra)]
        funcs.append(extract_function(source, "bool nv_rs_kms_head_lit("))
        marker = "#define IDLE_TEST 1\n" if mock else ""
        return "\n".join([marker, *defines, header, *structs, rm_side, mock.replace(marker, ""), *funcs, main])

    def test_session_goes_down_and_comes_back_around_a_sleep(self):
        self.build_and_run(self.session_program("", (), MAIN))

    def test_an_idle_gpu_is_given_back_and_taken_again(self):
        self.build_and_run(self.session_program(IDLE_MOCK, (
            "void kms_dma_release", "bool kms_free_client", "void kms_give_back_buffers",
            "void kms_idle_arm", "bool kms_idle_unused", "void kms_idle_drop_client_locked", "void kms_idle_release",
            "int kms_idle_return", "void kms_idle_work_fn", "int kms_display_change", "int kms_idle_get", "void kms_idle_put",
            "int kms_drm_query_connectors", "struct nv_rs_kms_memory *kms_drm_alloc_memory", "int kms_drm_export_dmabuf_sgt_fd",
            "int kms_drm_commit_head", "int kms_drm_validate_mode"), IDLE_MAIN))

    def test_the_last_close_stops_the_idle_work_before_it_takes_the_session_down(self):
        put = extract_function(MODESET_SOURCE.read_text(), "static void kms_put_device_locked(")
        stop = put.index("cancel_delayed_work_sync(&dev->idle_work);")
        self.assertLess(put.index("list_del"), stop) # nobody finds the device and arms it again
        self.assertLess(stop, put.index("kms_unregister_irqs(dev);"))
        self.assertLess(stop, put.index("dev->rm_open"))

    def test_the_console_gets_a_new_bar1_window(self):
        source = MODESET_SOURCE.read_text()
        funcs = [extract_function(source, f"static {name}(") for name in ("int kms_map_bar1", "void kms_renew_bar1_windows")]
        self.build_and_run("\n".join([WINDOW_MOCK, *funcs, WINDOW_MAIN]))

    def test_a_lost_gpu_gets_no_display_teardown(self):
        suspend = extract_function(PCI_SOURCE.read_text(), "static int nv_rs_pm_do_suspend(")
        self.build_and_run("\n".join([PM_MOCK, suspend, PM_MAIN]))


if __name__ == "__main__":
    unittest.main()
