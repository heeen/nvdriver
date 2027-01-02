//! The hang detector: NVIDIA's RC watchdog ([`nv_rs_core::gpu::rc_watchdog`]) on a GPU with GSP-RM. A program that
//! blocks the graphics engine without an error gets no Xid by itself when nothing else waits for the engine; this
//! channel waits for it, and GSP-RM then ends what is on the engine (`NV2080_CTRL_CMD_INTERNAL_RC_WATCHDOG_TIMEOUT`).
//!
//! It runs while OpenGL, Vulkan or X ask for it; CUDA asks for the opposite (`kernel_rc::change_state`). The channel
//! comes with the first time it is wanted. Everything here runs under the RM API node's lock.
use super::*;
use core::sync::atomic::{fence, Ordering};
use nv_rs_core::gpu::chip_arch::ArchFamily;
use nv_rs_core::gpu::rc_watchdog::{answered, encode, Tick, Timer, STATUS_OFF, STATUS_PENDING, TIMEOUT_SECS};

/// Stock's `WATCHDOG_PUSHBUFFER_CHANNEL_ID`, `WATCHDOG_GROBJ_ID` and `WATCHDOG_VIRTUAL_CTX_ID`.
const WATCHDOG: GrHandles = GrHandles {
    client: nv_rs_core::gpu::kchan::kernel_client::WATCHDOG,
    vas: 0x3141_590f,
    chan: 0x3141_5900,
    gr: 0x3141_590c,
};

/// Where the channel's page is in its VA space: below the context buffers of `internal_gr_channel_run`.
pub(super) const VA: u64 = 0x1_1000_0000;

/// `NV2080_CTRL_CMD_INTERNAL_RC_WATCHDOG_TIMEOUT`, no parameters.
const CMD_RC_WATCHDOG_TIMEOUT: u32 = 0x2080_0a6a;

/// This many channels in a row that answered no job are enough.
const TRIES: u8 = 3;

/// All zero at first: no channel.
pub(crate) struct Watchdog {
    /// There is a channel.
    live: bool,
    /// It has answered a job. Before that a late answer says nothing about the engine.
    proved: bool,
    /// Channels since the last answer. With [`TRIES`] of them none is made until GSP-RM starts anew.
    failed: u8,
    chan: GoldenTemps,
    page: DmaBuf,
    put: u32,
    /// The last job went out, so its notifier is the GPU's answer.
    sent: bool,
    token: u32,
    timer: Timer,
}

/// Has [`tick`] called once a second from now on, as long as [`wanted`].
pub(crate) fn schedule() {
    unsafe extern "C" {
        fn nv_rs_rc_watchdog_schedule();
    }
    // SAFETY: queues a work item; no arguments and no requirements.
    unsafe { nv_rs_rc_watchdog_schedule() };
}

/// The GPUs this was written for; stock has it on all without MIG (stock divergence SD-196).
fn supported(g: &Ga10xGpu) -> bool {
    let id = g.boot_id();
    matches!(id.arch_family(), Some(ArchFamily::Turing | ArchFamily::Ampere | ArchFamily::Ada))
        && !(id.architecture == 0x170 && id.implementation == 0) // GA100
}

/// Whether the watchdog of this GPU may still have something to do.
pub(crate) fn wanted(g: &Ga10xGpu) -> bool {
    g.golden_done && g.watchdog.failed < TRIES && supported(g)
}

/// `kwdtWatchdogTimerProc`: looks at the last job and submits the next. Returns whether the watchdog has its channel.
#[inline(never)]
pub(crate) fn tick(g: &mut Ga10xGpu, enabled: bool) -> bool {
    if g.gsp_lost() {
        return false;
    }
    if !enabled || g.pci_suspended() {
        return g.watchdog.live;
    }
    if !g.watchdog.live {
        if wanted(g) {
            start(g);
        }
        return g.watchdog.live;
    }
    if g.watchdog_rc() {
        // stock writes the pushbuffer again and goes on with the channel; here the next call makes a new one (SD-196)
        ga10x_gsp::error(g.pci, b"RC watchdog: error on our channel (reinitializing)\0", 0, 0, 0, 0);
        drop_channel(g);
        return false;
    }
    let now = ga10x_gsp::now_ns();
    let Ok(status) = g.watchdog.page.try_rd32(g.sys.dma(), STATUS_OFF as u64) else {
        return true; // not read is not late
    };
    if answered(status) && g.watchdog.sent && !g.watchdog.proved {
        (g.watchdog.proved, g.watchdog.failed) = (true, 0);
    }
    match g.watchdog.timer.tick(now, answered(status)) {
        Tick::Wait => {}
        Tick::Late => ga10x_gsp::note(g.pci, b"RC watchdog: GPU is possibly locked\0", 0, 0, 0, 0),
        Tick::Locked if !g.watchdog.proved => {
            ga10x_gsp::error(g.pci, b"RC watchdog: our channel answered no job\0", 0, 0, 0, 0);
            drop_channel(g);
            return false;
        }
        Tick::Locked => {
            ga10x_gsp::error(
                g.pci,
                b"RC watchdog: GPU is probably locked! Trying to recover (timeout in seconds)\0",
                TIMEOUT_SECS,
                0,
                0,
                0,
            );
            let _ = g.internal_control(CMD_RC_WATCHDOG_TIMEOUT, &mut []); // logs a failure itself
            let _ = g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, 0);
        }
        Tick::Submit => {
            let r = submit(g);
            g.watchdog.sent = r.is_ok();
            if let Err(e) = r {
                ga10x_gsp::error(g.pci, b"RC watchdog: no job submitted (errno)\0", e as u64, 0, 0, 0);
                // a job that never went out must not count as late
                let _ = g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, 0);
            }
        }
    }
    true
}

/// `kwdtWatchdogWriteNotifierToGpfifo`. All GPFIFO entries are the same job.
fn submit(g: &mut Ga10xGpu) -> Result<(), i32> {
    g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, STATUS_PENDING)?;
    let put = (g.watchdog.put + 1) % rc_watchdog::GPFIFO_ENTRIES;
    let [_, _, _, (userd, _)] = g.watchdog.chan.pages;
    fence(Ordering::SeqCst);
    crate::ga10x_scrub::publish_gp_put(g, userd, put)?;
    g.watchdog.put = put;
    fence(Ordering::SeqCst);
    g.mem.regs.try_wr(crate::ga10x_scrub::VF_DOORBELL, g.watchdog.token)
}

/// `kwdtWatchdogInit`.
#[inline(never)]
fn start(g: &mut Ga10xGpu) {
    // one whose client free failed: that again first, as in `golden`, because a new one has the same handles
    stop(g);
    if g.watchdog.chan.held {
        g.watchdog.failed += 1;
        return;
    }
    let r = make_channel(g);
    (g.watchdog.live, g.watchdog.proved) = (r.is_ok(), false);
    ga10x_gsp::note(
        g.pci,
        b"RC watchdog channel (on, chid, video memory in bytes, errno)\0",
        u64::from(r.is_ok()),
        u64::from(g.watchdog.chan.chid),
        g.watchdog.chan.pages.iter().map(|&(_, size)| size).sum(),
        r.err().unwrap_or(0) as u64,
    );
    if r.is_err() {
        drop_channel(g);
    }
}

/// [`stop`] for a channel that is no good. Only one that never answered counts as a failed try.
fn drop_channel(g: &mut Ga10xGpu) {
    if !g.watchdog.proved {
        g.watchdog.failed = g.watchdog.failed.saturating_add(1);
    }
    stop(g);
}

#[inline(never)]
fn make_channel(g: &mut Ga10xGpu) -> Result<(), i32> {
    if !g.runlist_valid[1] {
        return Err(EINVAL); // GR0
    }
    if !g.watchdog.page.live {
        g.sys.alloc_dma_buf(&mut g.watchdog.page, 0x1000)?;
    }
    let mut written = Ok(());
    encode(VA, |off, word| {
        written = written.and_then(|()| g.watchdog.page.wr32(g.sys.dma(), off as u64, word));
    });
    written?;
    g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, 0)?;
    let (r, chan) = internal_gr_channel(g, WATCHDOG, Some(g.watchdog.page.addr()));
    g.watchdog.chan = chan;
    r?;
    g.watch_watchdog(chan.chid);
    match g.rm_control(WATCHDOG.client, WATCHDOG.chan, nv_rs_core::gpu::kchan::GPFIFO_SCHEDULE_CMD, &mut [1, 0, 0])? {
        0 => {}
        _ => return Err(ga10x_gsp::EIO),
    }
    g.watchdog.token = work_submit_token_for(g, g.runlist[1], chan.chid);
    (g.watchdog.put, g.watchdog.sent) = (0, false);
    g.watchdog.timer = Timer::default();
    Ok(())
}

/// `kwdtWatchdogShutdown`: before GSP-RM goes or saves itself. What GSP-RM does not confirm as freed stays allocated.
/// The page stays for the next channel: the GPU may reach it through a stale TLB entry until GSP-RM is stopped.
#[inline(never)]
pub(crate) fn stop(g: &mut Ga10xGpu) {
    g.watchdog.live = false;
    if !g.watchdog.page.live {
        return; // the page comes first and goes last
    }
    g.watch_watchdog(0);
    let chan = g.watchdog.chan;
    g.watchdog.chan = NO_CHANNEL;
    if let Some(kept) = free_internal_gr_channel(g, WATCHDOG, chan) {
        g.watchdog.chan = kept;
    }
}

const NO_CHANNEL: GoldenTemps = GoldenTemps { held: false, chid: 0, pages: [(0, 0); 4], mthd: 0, mthd_size: 0 };

/// GSP-RM is stopped: the page can go too.
pub(crate) fn after_gsp_stop(g: &mut Ga10xGpu) {
    g.sys.free_dma_buf(&mut g.watchdog.page);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ga10x_scrub::tests::with_test_ring;

    /// A channel whose USERD is the scrubber's of the test, and a page.
    fn with_channel(gpu: u32, test: impl FnOnce(&mut Ga10xGpu)) {
        with_test_ring(gpu, |g| {
            g.sys.alloc_dma_buf(&mut g.watchdog.page, 0x1000).unwrap();
            g.watchdog.chan.pages[3].0 = g.scrub.sleep_pages().1;
            (g.watchdog.live, g.watchdog.proved) = (true, true);
            test(g);
            g.watchdog.live = false;
            g.sys.free_dma_buf(&mut g.watchdog.page);
        });
    }

    fn status(g: &Ga10xGpu) -> u32 {
        g.watchdog.page.try_rd32(g.sys.dma(), STATUS_OFF as u64).unwrap()
    }

    #[test]
    fn a_job_goes_out_and_is_waited_for() {
        with_channel(0x7777_0101, |g| {
            assert!(tick(g, true));
            assert_eq!((g.watchdog.put, status(g)), (1, STATUS_PENDING));
            assert!(tick(g, true), "not late yet");
            assert_eq!(g.watchdog.put, 1);
        });
    }

    #[test]
    fn nothing_goes_out_while_it_is_disabled() {
        with_channel(0x7777_0102, |g| {
            assert!(tick(g, false), "the channel stays");
            assert_eq!((g.watchdog.put, status(g)), (0, 0));
        });
    }

    /// The job of long ago has no answer: GSP-RM gets one control, and the next call submits a new job.
    #[test]
    fn a_locked_engine_is_reported_to_gsp_rm_once() {
        with_channel(0x7777_0103, |g| {
            let ok = [0u8; 0x40];
            crate::ga10x_gsp::with_test_rm_replies(&[(fw::function::GSP_RM_CONTROL, &ok[..])], |gsp| {
                let before = gsp.test_cmdq_writes();
                let gsp: *mut _ = gsp;
                let old = g.test_swap_gsp(gsp);
                assert_eq!(g.watchdog.timer.tick(0, true), Tick::Submit);
                g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, STATUS_PENDING).unwrap();
                assert!(tick(g, true));
                assert_eq!((g.watchdog.put, status(g)), (0, 0));
                // SAFETY: `gsp` lives until the end of the closure, and `g` does not use it during this read.
                assert_eq!(unsafe { &*gsp }.test_cmdq_writes(), before + 1);
                assert!(tick(g, true));
                assert_eq!((g.watchdog.put, status(g)), (1, STATUS_PENDING));
                g.test_swap_gsp(old);
            });
        });
    }

    /// GSP-RM is asked to free the client, and only when it has done so are the ChID and the memory free again.
    #[test]
    fn a_channel_with_an_error_goes() {
        let done = [0u8; 16];
        let mut refused = done;
        fw::wr32(&mut refused, 12, ST_INVALID_ARGUMENT).unwrap();
        for (reply, freed) in [(done, true), (refused, false)] {
            with_channel(0x7777_0104, |g| {
                crate::ga10x_gsp::with_test_rm_replies(&[(fw::function::FREE, &reply[..])], |gsp| {
                    let before = gsp.test_cmdq_writes();
                    let gsp: *mut _ = gsp;
                    let old = g.test_swap_gsp(gsp);
                    let kept = g.watchdog.chan.pages[3].0;
                    let used = g.mem.int_used;
                    let pages = [(); 4].map(|()| (g.mem.alloc(0x1000, 0x1000).unwrap(), 0x1000));
                    g.objs.chid_set(3, true);
                    let chan = GoldenTemps { held: true, chid: 3, pages, mthd: 0, mthd_size: 0 };
                    (g.watchdog.chan, g.watchdog.proved) = (chan, freed);
                    g.watch_watchdog(3);
                    assert!(!g.watchdog_rc());
                    g.set_watchdog_rc_for_test();
                    assert!(!tick(g, true));
                    assert!(!g.watchdog.live && !g.watchdog_rc());
                    assert_eq!(g.watchdog.failed, u8::from(!freed), "one that had answered is no failed try");
                    // SAFETY: `gsp` lives until the end of the closure, and `g` does not use it during these calls.
                    let sent = unsafe { &mut *gsp };
                    assert_eq!(sent.test_cmdq_writes(), before + 1);
                    let args = sent.test_cmdq_payload(before, 12);
                    let word = |at| fw::rd32(&args, at).unwrap();
                    assert_eq!([word(0), word(4), word(8)], [WATCHDOG.client, 0, WATCHDOG.client]);
                    assert_eq!(g.watchdog.chan, if freed { NO_CHANNEL } else { chan });
                    assert_eq!(g.objs.chid_used(3), !freed);
                    assert_eq!(g.mem.int_used - used, if freed { 0 } else { 4 * 0x1000 });
                    g.objs.chid_set(3, false);
                    g.watchdog.chan = NO_CHANNEL;
                    g.watchdog.chan.pages[3].0 = kept;
                    g.test_swap_gsp(old);
                });
            });
        }
    }

    /// Nothing is known about the engine when the channel never answered: GSP-RM gets no control that would end a
    /// program, and after three such channels none is made.
    #[test]
    fn a_channel_that_never_answered_ends_no_program() {
        with_channel(0x7777_0105, |g| {
            g.test_set_ga102();
            g.golden_done = true;
            for failed in 1..=TRIES {
                assert!(wanted(g));
                (g.watchdog.live, g.watchdog.proved, g.watchdog.timer) = (true, false, Timer::default());
                assert_eq!(g.watchdog.timer.tick(0, true), Tick::Submit);
                g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, STATUS_PENDING).unwrap();
                let sent = g.test_gsp().test_cmdq_writes();
                assert!(!tick(g, true));
                assert_eq!((g.watchdog.live, g.watchdog.failed), (false, failed));
                assert_eq!(g.test_gsp().test_cmdq_writes(), sent);
            }
            assert!(!wanted(g) && !tick(g, true));
            g.golden_done = false;
        });
    }

    #[test]
    fn an_answered_job_proves_the_channel() {
        with_channel(0x7777_0106, |g| {
            (g.watchdog.proved, g.watchdog.failed) = (false, 2);
            assert!(tick(g, true));
            assert!(!g.watchdog.proved);
            g.watchdog.page.wr32(g.sys.dma(), STATUS_OFF as u64, 0).unwrap();
            g.watchdog.sent = false; // cleared by us, no answer of the GPU
            assert!(tick(g, true));
            assert!(!g.watchdog.proved);
            g.watchdog.sent = true;
            assert!(tick(g, true));
            // at once, not when the next job is due
            assert_eq!((g.watchdog.proved, g.watchdog.failed, g.watchdog.put), (true, 0, 1));
        });
    }

    /// Without a runlist for GR0 no channel can be made: each tick tries once, up to the limit.
    #[test]
    fn a_gpu_that_gives_no_channel_is_asked_three_times() {
        with_test_ring(0x7777_0107, |g| {
            assert!(!wanted(g), "no graphics context yet");
            g.golden_done = true;
            assert!(!wanted(g), "a GPU that is not supported");
            g.test_set_ga102();
            g.runlist_valid[1] = false;
            for failed in 1..=TRIES {
                assert!(wanted(g));
                assert!(!tick(g, true));
                assert_eq!(g.watchdog.failed, failed);
            }
            assert!(!wanted(g));
            g.golden_done = false;
        });
    }
}
