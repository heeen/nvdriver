//! CrashCat v1, the way firmware on an NVIDIA RISC-V core tells the CPU that it crashed (`nv-crashcat.h`,
//! `nv-crashcat-decoder.h`, `libraries/crashcat` of open-gpu-kernel-modules 580.178.04; 620.85.02 reads the same
//! fields). A scratch register (the level 0 wayfinder) names a group of scratch registers, these name a ring of
//! reports and hold its put and get pointers.

use super::gsp_xid::Line;

/// `NV_CRASHCAT_SIGNATURE`, in the low half word of the level 0 wayfinder and of every packet header.
const SIGNATURE: u16 = 0xdead;
/// `NV_CRASHCAT_WAYFINDER_VERSION_1` and `NV_CRASHCAT_PACKET_FORMAT_VERSION_1`.
const VERSION: u32 = 1;
/// `GSP_ERROR` (`nverror.h`), the Xid of a crash.
pub const XID_GSP_ERROR: u32 = 120;
/// `NV_PFALCON_FALCON_DEBUGINFO`: the level 0 wayfinder (`kcrashcatEngineGetWFL0Offset_TU102`).
pub const WAYFINDER: u32 = 0x94;
/// `NvCrashCatReport_V1`: a header and seven words.
const REPORT_WORDS: u32 = 8;
/// `NV_CRASHCAT_REPORT_IMPLEMENTER_SIGNATURE_LIBOS2` ("LIBOS2.0").
const LIBOS2: u64 = 0x4c49_424f_5332_2e30;
/// `NV_CRASHCAT_REPORT_IMPLEMENTER_SIGNATURE_LIBOS3` ("LIBOS3.1").
const LIBOS3: u64 = 0x4c49_424f_5333_2e31;

/// `NV_CRASHCAT_MEM_APERTURE`: where the ring is.
pub mod aperture {
    pub const SYSMEM: u32 = 0;
    pub const FB: u32 = 1;
    pub const DMEM: u32 = 2;
    pub const EMEM: u32 = 3;
}

/// The core that reports: its registers (offsets in its falcon block) and the memory of the ring.
pub trait Io {
    fn rd(&mut self, reg: u32) -> u32;
    fn wr(&mut self, reg: u32, value: u32);
    /// The eight bytes at `at` of the aperture; `None` when they cannot be read.
    fn word(&mut self, aperture: u32, at: u64) -> Option<u64>;
}

/// `NvCrashCatReport_V1` without its header and reporter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Report {
    pub implementer: u64,
    pub source_id: u64,
    pub source_cause: u64,
    pub pc: u64,
    pub data: u64,
}

impl Report {
    /// `NV_CRASHCAT_CAUSE_TYPE`: 0 exception, 1 timeout, 2 panic, 3 watchdog.
    pub const fn cause(&self) -> u32 {
        (self.source_cause & 0xf) as u32
    }

    /// `crashcatReportIsWatchdog_V1`: a task that ran for too long, not a crash.
    pub const fn is_watchdog(&self) -> bool {
        self.cause() == 3
    }

    /// `kgspCrashCatReportImpactsGspRm`: the crash took down more than the task it happened in, i.e. machine mode, the
    /// hart, or it is not contained. Only LibOS 3 says so (`crashcatReportSourceContainment`): the firmware of TU10x
    /// and GA100 is LibOS 2, whose reports stock logs and does not act on.
    pub const fn impacts_firmware(&self) -> bool {
        self.implementer == LIBOS3 && matches!((self.source_cause >> 4) & 0xf, 1 | 4 | 0xf)
    }
}

/// `LibosPanicReason` of `libos_v2_crashcat.h` and `libos_v3_crashcat.h`, in `crashcatReportPanicReasonToString`'s words.
const fn panic_reason(libos3: bool, reason: u8) -> &'static [u8] {
    match (libos3, reason) {
        (false, 1) => b"unrecoverable task crash",
        (false, 2) | (true, 1) => b"unhandled state",
        (false, 3) | (true, 2) => b"invalid configuration",
        (false, 4) | (true, 3) => b"fatal hardware error",
        (false, 5) | (true, 4) => b"insufficient resources",
        (false, 6) | (true, 5) => b"timeout",
        (false, 7) | (true, 6) => b"environment call failed",
        (false, 8) => b"stack smashing detected",
        (false, 9) | (true, 8) => b"asan memory error detected",
        (false, 0xa) => b"test",
        (false, 0xb) | (true, 0xa) => b"programming error",
        (false, 0xc) => b"debug assertion failed",
        (true, 0xb) => b"condition failed",
        (true, 0xc) => b"unhandled trap",
        (true, 0xd) => b"instruction access fault",
        _ => b"unknown error",
    }
}

/// `crashcatReportRiscvCauseToString`.
const fn riscv_cause(xcause: u64) -> &'static [u8] {
    match (xcause >> 63 != 0, xcause & 0x1f) {
        (true, 0) => b"user software interrupt",
        (true, 1) => b"supervisor software interrupt",
        (true, 3) => b"machine software interrupt",
        (true, 4) => b"user timer interrupt",
        (true, 5) => b"supervisor timer interrupt",
        (true, 7) => b"machine timer interrupt",
        (true, 8) => b"user external interrupt",
        (true, 9) => b"supervisor external interrupt",
        (true, 0xb) => b"machine external interrupt",
        (true, _) => b"unknown interrupt",
        (false, 0) => b"instruction address misaligned",
        (false, 1) => b"instruction access fault",
        (false, 2) => b"illegal instruction",
        (false, 3) => b"breakpoint",
        (false, 4) => b"load address misaligned",
        (false, 5) => b"load access fault",
        (false, 6) => b"store address misaligned",
        (false, 7) => b"store access fault",
        (false, 8) => b"environment call from U-mode",
        (false, 9) => b"environment call from S-mode",
        (false, 0xb) => b"environment call from M-mode",
        (false, 0xc) => b"instruction access page fault",
        (false, 0xd) => b"load access page fault",
        (false, 0xf) => b"store access page fault",
        (false, _) => b"unknown exception",
    }
}

/// Holds the longest text of [`Report::text`].
pub const TEXT_BYTES: usize = 160;

impl Report {
    /// Writes the report's Xid text into `out` and returns its length: "GSP " and the first line of
    /// `crashcatReportLogSource_V1_LIBOS2` / `_LIBOS3`, with the function number (GFID) from 615.71.09 on. A report of
    /// another implementer gets the LibOS 3 form, not `_GENERIC`'s: no GSP-RM sends one.
    pub fn text(&self, out: &mut [u8], r615: bool) -> usize {
        let libos3 = self.implementer != LIBOS2;
        let mode: &[u8] = match ((self.source_id >> 16) & 7, libos3) {
            (1, true) => b"monitor",
            (1, false) | (2, _) => b"kernel",
            (3, _) => b"task",
            _ => b"unspecified",
        };
        let mut w = Line { out, len: 0 };
        w.put(b"GSP ");
        w.put(mode);
        match self.cause() {
            0 => {
                w.put(b" exception: ");
                w.put(riscv_cause(self.data));
                w.put(b" (cause:0x");
                w.hex(self.data, 1);
                w.put(b")");
            }
            1 => w.put(b" timeout"),
            3 => w.put(b" watchdog timeout"),
            2 => {
                let reason = (self.source_cause >> 32) as u8;
                w.put(b" panic: ");
                w.put(panic_reason(libos3, reason));
                w.put(b" (");
                w.dec(u32::from(reason));
                w.put(b")");
            }
            // the original prints no first line for a cause it does not know
            _ => w.put(b" stopped, unknown cause"),
        }
        w.put(b" @ pc:0x");
        w.hex(self.pc, 1);
        if self.cause() == 2 {
            w.put(b", aux:0x");
            w.hex(self.data, 1);
        }
        if libos3 {
            w.put(b", partition:");
            w.dec(u32::from(self.source_id as u8));
            w.put(b"#");
            w.dec(u32::from((self.source_id >> 8) as u8));
        }
        let task = (self.source_id >> 24) as u8;
        if task != 0xff {
            w.put(b", task:");
            w.dec(u32::from(task));
        }
        if libos3 && r615 {
            w.put(b", gfid: ");
            w.dec(u32::from((self.source_id >> 32) as u8));
        }
        w.len
    }
}

/// What [`Reader::next`] took from the ring.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Found {
    Report(Report),
    /// The ring held no version 1 report at its get pointer (the word there); all of it was skipped.
    Skipped(u64),
    /// The wayfinder (level 0, level 1) leads to no ring that can be read. Said once; nothing is read after it.
    NoRing(u32, u64),
}

#[derive(Clone, Copy, Debug)]
struct Ring {
    aperture: u32,
    at: u64,
    size: u32,
    put: u32,
    get: u32,
}

impl Ring {
    fn word(&self, io: &mut impl Io, get: u32, index: u32) -> Option<u64> {
        io.word(
            self.aperture,
            // `at` is the firmware's word; an address outside its memory reads as nothing
            self.at
                .wrapping_add(u64::from((get + index * 8) % self.size)),
        )
    }

    /// What is at the front of the `used` words, and the get pointer behind it; `None` when a word of it cannot be read.
    fn front(&self, io: &mut impl Io, get: u32, put: u32, used: u32) -> Option<(Found, u32)> {
        let header = self.word(io, get, 0)?;
        let valid = used >= REPORT_WORDS
            && is_report(header)
            && matches!(payload_words(header), Some(n) if n == REPORT_WORDS - 1);
        if !valid {
            return Some((Found::Skipped(header), put));
        }
        let r = Report {
            implementer: self.word(io, get, 1)?,
            source_id: self.word(io, get, 4)?,
            source_cause: self.word(io, get, 5)?,
            pc: self.word(io, get, 6)?,
            data: self.word(io, get, 7)?,
        };
        Some((Found::Report(r), end_of_report(self, io, get, used)))
    }
}

/// The consumer of one core's reports (`CrashCatEngine`). A new boot of the core needs a new one.
#[derive(Clone, Copy, Debug, Default)]
pub enum Reader {
    #[default]
    Waiting,
    Open(RingState),
    Closed,
}

/// The ring of an open [`Reader`].
#[derive(Clone, Copy, Debug)]
pub struct RingState(Ring);

/// `NV_CRASHCAT_DEF_SCRATCH_GROUP_V1_REGMAP_TABLE`: the first register of a group and whether it has four.
const fn scratch_group(id: u32) -> Option<(u32, bool)> {
    match id {
        1 => Some((0x40, false)), // MAILBOX0, MAILBOX1
        2..=5 => Some((0x300 + (id - 2) * 0x10, true)),
        _ => None,
    }
}

/// `crashcatPacketHeaderPayloadSize`, in words; `None` without a valid header (`crashcatPacketHeaderValid`).
const fn payload_words(header: u64) -> Option<u32> {
    let h = header as u32;
    if h as u16 != SIGNATURE || (h >> 16) & 0xf != VERSION {
        return None;
    }
    let shift = match (h >> 20) & 3 {
        0 => 0,
        1 => 7,
        2 => 9,
        _ => 13,
    };
    Some(((h >> 22) + 1) << shift)
}

const fn is_report(header: u64) -> bool {
    (header >> 32) as u8 == 0
}

impl Reader {
    /// `crashcatEngineGetNextCrashReport`: the next report, which is then consumed with the packets that follow it.
    pub fn next(&mut self, io: &mut impl Io) -> Option<Found> {
        let ring = match *self {
            Self::Closed => return None,
            Self::Open(RingState(r)) => r,
            Self::Waiting => {
                let l0 = io.rd(WAYFINDER);
                if l0 as u16 != SIGNATURE {
                    return None;
                }
                match open(io, l0) {
                    Ok(None) => return None,
                    Ok(Some(r)) => {
                        *self = Self::Open(RingState(r));
                        r
                    }
                    Err(l1) => {
                        *self = Self::Closed;
                        return Some(Found::NoRing(l0, l1));
                    }
                }
            }
        };
        // `crashcatQueueConsumeNextReport_V1`
        let (put, get) = (io.rd(ring.put), io.rd(ring.get));
        if put >= ring.size || get >= ring.size || put == get {
            return None;
        }
        let used = if put > get {
            put - get
        } else {
            ring.size - get + put
        } / 8;
        let Some((found, next)) = ring.front(io, get, put, used) else {
            *self = Self::Closed;
            return Some(Found::NoRing(
                io.rd(WAYFINDER),
                ring.at | u64::from(ring.aperture),
            ));
        };
        io.wr(ring.get, next);
        Some(found)
    }
}

/// The get pointer behind the report at `get` and the packets that belong to it (`crashcatReportExtract_V1`): up to the
/// next report, or all `used` words when one has no valid header.
fn end_of_report(ring: &Ring, io: &mut impl Io, get: u32, used: u32) -> u32 {
    let mut at = REPORT_WORDS;
    while at < used {
        let Some(h) = ring.word(io, get, at) else {
            at = used;
            break;
        };
        match payload_words(h) {
            Some(_) if is_report(h) => break,
            Some(n) => at = at.saturating_add(1 + n).min(used),
            None => at = used,
        }
    }
    (get + at * 8) % ring.size
}

/// `crashcatWayfinderGetReportQueue_V1`: the ring that `l0` leads to, `None` while its level 1 wayfinder is 0; `Err` has
/// the level 1 wayfinder of a bad one.
fn open(io: &mut impl Io, l0: u32) -> Result<Option<Ring>, u64> {
    let (base, four) = match scratch_group((l0 >> 20) & 7) {
        Some(g) if (l0 >> 16) & 0xf == VERSION => g,
        _ => return Err(0),
    };
    let l1 = u64::from(io.rd(base + 4)) << 32 | u64::from(io.rd(base));
    if l1 == 0 {
        return Ok(None);
    }
    let shift = match (l1 >> 3) & 3 {
        1 => 10,
        2 => 12,
        3 => 16,
        _ => return Err(l1), // no size: the ring's unit is 1 KiB at least
    };
    let regs = if four { base + 8 } else { base };
    if !four {
        // the firmware waits for the location to be cleared, then uses the two registers for put and get
        io.wr(base + 4, 0);
        io.wr(base, 0);
        io.wr(WAYFINDER, l0 & !(7 << 20));
    }
    Ok(Some(Ring {
        aperture: (l1 & 7) as u32,
        at: l1 & !0x3ff,
        size: (((l1 >> 6) & 0xf) as u32 + 1) << shift,
        put: regs,
        get: regs + 4,
    }))
}

#[cfg(test)]
#[path = "crashcat_tests.rs"]
mod tests;
