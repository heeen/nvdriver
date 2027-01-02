//! The RC watchdog of the kernel side (`KernelWatchdog`, 620.85.02 `src/nvidia/src/kernel/gpu/gr/kernel_watchdog.c`
//! and `kernel_watchdog_callback.c`; the same in 580.178.04): a channel of the driver's own on the graphics engine gets
//! a tiny job now and then. When the job is not done in time, GSP-RM is asked to end what blocks the engine.
//!
//! Here: when to do what ([`Timer`], `kwdtWatchdog_IMPL`) and the channel's memory ([`encode`],
//! `_watchdogInitPushbuffer`).
use super::gv100_ce_scrub::{encode_gpfifo_entry_user, method_inc};

/// `NV_REG_STR_RM_WATCHDOG_TIMEOUT_DEFAULT`, `NV_REG_STR_RM_WATCHDOG_INTERVAL_DEFAULT`.
pub const TIMEOUT_SECS: u64 = 7;
const INTERVAL_SECS: u64 = 7;
/// `WATCHDOG_RESET_SECONDS`.
const RESET_SECS: u64 = 4;
const SEC: u64 = 1_000_000_000;

/// What one call of [`Timer::tick`], made once a second, asks for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tick {
    Wait,
    /// The job is late, but not too late.
    Late,
    /// Mark the notifier as not written and submit the job.
    Submit,
    /// The engine is probably locked: start recovery and mark the notifier as written.
    Locked,
}

/// `nextRunTime`, `notifyLimitTime` and `resetLimitTime`, in ns. All 0: submit at once.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Timer {
    next_run: u64,
    notify_limit: u64,
    reset_limit: u64,
}

impl Timer {
    /// `answered`: the notifier of the last job is written (or there was no job).
    pub fn tick(&mut self, now: u64, answered: bool) -> Tick {
        if !answered {
            if now >= self.notify_limit {
                self.next_run = 0;
                return Tick::Locked;
            }
            // stock submits again here once `next_run` has come, which with these times is never before `notify_limit`
            return if now >= self.reset_limit {
                Tick::Late
            } else {
                Tick::Wait
            };
        }
        if now < self.next_run {
            return Tick::Wait;
        }
        self.next_run = now + INTERVAL_SECS * SEC;
        self.notify_limit = now + TIMEOUT_SECS * SEC;
        self.reset_limit = now + RESET_SECS * SEC;
        Tick::Submit
    }
}

pub const FERMI_TWOD_A: u32 = 0x902d;
/// `WATCHDOG_GPFIFO_ENTRIES`.
pub const GPFIFO_ENTRIES: u32 = 4;

// The page of the channel: the pushbuffer, the GPFIFO and the job's `NvNotification`.
pub const GPFIFO_OFF: usize = 0x400;
const NOTIFIER_OFF: usize = 0x500;
/// The word of `NvNotification` with `info16` and, in its upper half, `status`.
pub const STATUS_OFF: usize = NOTIFIER_OFF + 12;
/// That word before the GPU has written the notifier (status 0xffff).
pub const STATUS_PENDING: u32 = 0xffff_0000;

/// Whether the GPU has written the notifier whose [`STATUS_OFF`] word is `word`.
pub const fn answered(word: u32) -> bool {
    word >> 16 == 0
}

/// Gives `put` each word of the channel's page, which the GPU sees at `va`, with its offset. Stock sets the object in a
/// first GPFIFO entry and writes the later ones one by one; here each job sets it, so all entries are the same and
/// nothing but `GP_PUT` changes afterwards.
pub fn encode(va: u64, mut put: impl FnMut(usize, u32)) {
    const SUBCH: u32 = 3; // `NVA06F_SUBCHANNEL_2D`
    let notifier = va + NOTIFIER_OFF as u64;
    let job = [
        (0, FERMI_TWOD_A),                // NV902D_SET_OBJECT
        (0x104, (notifier >> 32) as u32), // NV902D_SET_NOTIFY_A
        (0x108, notifier as u32),         // NV902D_SET_NOTIFY_B
        (0x10c, 0),                       // NV902D_NOTIFY, TYPE_WRITE_ONLY
        (0x100, 0),                       // NV902D_NO_OPERATION
        (0x50, 0),                        // NV906F_SET_REFERENCE
    ];
    for (i, (method, data)) in job.into_iter().enumerate() {
        put(8 * i, method_inc(SUBCH, method, 1));
        put(8 * i + 4, data);
    }
    let [lo, hi] = encode_gpfifo_entry_user(va, 2 * job.len() as u32);
    for i in 0..GPFIFO_ENTRIES as usize {
        put(GPFIFO_OFF + 8 * i, lo);
        put(GPFIFO_OFF + 8 * i + 4, hi | 1 << 31); // NV906F_GP_ENTRY1_SYNC_WAIT
    }
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;

    /// Once a second, as the kernel side calls it.
    fn run(timer: &mut Timer, from: u64, to: u64, answered: bool) -> std::vec::Vec<(u64, Tick)> {
        (from..=to)
            .map(|s| (s, timer.tick(s * SEC, answered)))
            .filter(|(_, t)| *t != Tick::Wait)
            .collect()
    }

    #[test]
    fn a_gpu_that_answers_gets_a_job_every_seven_seconds() {
        let mut timer = Timer::default();
        assert_eq!(
            run(&mut timer, 100, 115, true),
            [
                (100, Tick::Submit),
                (107, Tick::Submit),
                (114, Tick::Submit)
            ]
        );
    }

    #[test]
    fn a_gpu_that_does_not_answer_is_locked_after_seven_seconds() {
        let mut timer = Timer::default();
        assert_eq!(timer.tick(100 * SEC, true), Tick::Submit);
        assert_eq!(
            run(&mut timer, 101, 107, false),
            [
                (104, Tick::Late),
                (105, Tick::Late),
                (106, Tick::Late),
                (107, Tick::Locked)
            ]
        );
        // the recovery marks the notifier as written: the next job follows at once, with the full time again
        assert_eq!(timer.tick(108 * SEC, true), Tick::Submit);
        assert_eq!(timer.tick(114 * SEC, false), Tick::Late);
        assert_eq!(timer.tick(115 * SEC, false), Tick::Locked);
    }

    #[test]
    fn a_late_answer_is_no_lock() {
        let mut timer = Timer::default();
        assert_eq!(timer.tick(100 * SEC, true), Tick::Submit);
        assert_eq!(timer.tick(106 * SEC, false), Tick::Late);
        assert_eq!(timer.tick(107 * SEC, true), Tick::Submit);
    }

    #[test]
    fn the_page_holds_the_job_and_a_ring_of_it() {
        const VA: u64 = 0x1_1000_0000;
        let mut page = std::collections::BTreeMap::new();
        encode(VA, |off, word| assert!(page.insert(off, word).is_none()));
        // PUSH_PAIR: one incrementing method each on subchannel 3
        let job: std::vec::Vec<u32> = (0..12).map(|i| page[&(4 * i)]).collect();
        assert_eq!(
            job,
            [
                0x2001_6000,
                0x902d,
                0x2001_6041,
                0x1,
                0x2001_6042,
                0x1000_0500,
                0x2001_6043,
                0,
                0x2001_6040,
                0,
                0x2001_6014,
                0
            ]
        );
        for entry in 0..4 {
            assert_eq!(
                [page[&(0x400 + 8 * entry)], page[&(0x404 + 8 * entry)]],
                [0x1000_0000, 1 << 31 | 12 << 10 | 1]
            );
        }
        assert_eq!(page.len(), 12 + 8);
    }

    #[test]
    fn only_the_status_half_says_that_the_notifier_is_written() {
        assert!(!answered(STATUS_PENDING));
        assert!(answered(0x1234), "info16 is not the status");
    }
}
