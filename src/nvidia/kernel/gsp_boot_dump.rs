//! `gsp_boot_dump=1`: the GMCAPI (driver profile) boot inputs as `NVRS-OURDUMP` lines in the kernel log, the
//! counterparts of the `NVRS-STOCKDUMP` lines of the instrumented stock driver (`stock620-bootdump`), compared by
//! `tools/bootdump_diff.py`. Off by default, and then no behaviour change.
//!
//! A child module of `ga10x_gsp` (see `mod gsp_boot_dump` there), so it reads the private state of [`Ga10xGsp`].

use super::{flcn_off, fw, now_ns, DmaBuf, Ga10xGsp, GSP, GSP_PAGE, NS_PER_S};
use crate::dma::LinuxDma;

unsafe extern "C" {
    fn nv_rs_gsp_boot_dump_enabled() -> bool;
    fn nv_rs_boot_dump_scalar(tag: *const u8, value: u64);
    fn nv_rs_boot_dump_bytes(tag: *const u8, buf: *const u8, size: u32);
    fn nv_rs_boot_dump_liboslog(idx: u32, id8: u64, size: u64, pa: u64);
}

/// The `gsp_boot_dump` module parameter; read once, when the boot starts ([`Ga10xGsp::boot_dump`]).
pub(super) fn param_enabled() -> bool {
    unsafe { nv_rs_gsp_boot_dump_enabled() }
}

/// The two INITDONE reports: while the status queue is not linked yet (once a second), and once it is.
#[derive(Clone, Copy)]
pub(super) enum InitDone {
    Waiting,
    Linked,
}

fn dump_bytes(tag: &'static [u8], buf: &[u8]) {
    if !buf.is_empty() {
        unsafe { nv_rs_boot_dump_bytes(tag.as_ptr(), buf.as_ptr(), buf.len() as u32) };
    }
}

/// `buf` zeroed, filled from `region` at `off`, and dumped as `tag` when that read succeeds.
fn dump_region(dma: &mut LinuxDma, region: &DmaBuf, off: u64, tag: &'static [u8], buf: &mut [u8]) {
    fw::zero(buf);
    if region.read(dma, off, buf).is_ok() {
        dump_bytes(tag, buf);
    }
}

impl Ga10xGsp {
    fn boot_dump_scalar(&self, tag: &'static [u8], value: u64) {
        if self.boot_dump {
            unsafe { nv_rs_boot_dump_scalar(tag.as_ptr(), value) };
        }
    }

    /// Pre-Booter Load dumps matching stock `NVRS-STOCKDUMP` tags (BRIEF8 / stock620-bootdump). `SYSINFO` and
    /// `REGISTRY` (and their `.count` / `.size`) have no counterpart: GMCAPI folds both into `GSP_INIT`.
    /// Uses `self.elem` scratch so the frame stays under the 1 KiB module-gate limit.
    #[inline(never)]
    pub(super) fn boot_dump_pre_booter(&mut self, meta_dma: u64) {
        if !self.boot_dump {
            return;
        }
        let elem = unsafe { core::slice::from_raw_parts_mut(self.elem, fw::MAX_ELEMENT_BYTES) };
        dump_region(&mut self.dma, &self.wpr_meta, 0, b"WPRMETA\0", &mut elem[..256]);
        let args = nv_rs_core::profile::current().layout.rm_args.bytes as usize;
        dump_region(&mut self.dma, &self.rmargs, 0, b"GSPARGS\0", &mut elem[..args]);
        // LIBOSARGS until its zero terminator
        let page = &mut elem[..GSP_PAGE as usize];
        fw::zero(page);
        if self.libos.read(&mut self.dma, 0, page).is_ok() {
            let count = fw::libos_arg_count(page);
            self.boot_dump_scalar(b"LIBOSARGS.count\0", count as u64);
            dump_bytes(b"LIBOSARGS\0", &page[..count * fw::LIBOS_ARG_BYTES]);
        }
        for (i, (name, size)) in self.logs_gmc().iter().enumerate() {
            if !self.logs[i].live {
                continue;
            }
            unsafe {
                nv_rs_boot_dump_liboslog(i as u32, fw::libos_id8(name), *size, self.logs[i].addr());
            }
        }
        let (cmd, stat) = Self::stat_queue_offset_gmc();
        dump_region(&mut self.dma, &self.shm, cmd, b"MSGQ.cmd\0", &mut elem[..256]);
        dump_region(&mut self.dma, &self.shm, stat, b"MSGQ.stat\0", &mut elem[..256]);

        self.boot_dump_scalar(b"BOOTERLOAD.sysmemAddrOfData\0", meta_dma);
        self.boot_dump_scalar(b"BOOTERLOAD.mailbox0\0", meta_dma as u32 as u64);
        self.boot_dump_scalar(b"BOOTERLOAD.mailbox1\0", meta_dma >> 32);
        self.boot_dump_scalar(b"BOOTERLOAD.frtsOffset\0", self.wpr.frts_offset);
        self.boot_dump_scalar(b"BOOTERLOAD.frtsSize\0", self.wpr.frts_size);

        let wpr2_lo = self.rd(nv_rs_core::gpu::gsp_boot::riscv_reg::NV_PFB_PRI_MMU_WPR2_ADDR_LO);
        let wpr2_hi = self.rd(nv_rs_core::gpu::gsp_boot::riscv_reg::NV_PFB_PRI_MMU_WPR2_ADDR_HI);
        self.boot_dump_scalar(b"WPR2.ADDR_LO\0", u64::from(wpr2_lo));
        self.boot_dump_scalar(b"WPR2.ADDR_HI\0", u64::from(wpr2_hi));
        self.boot_dump_scalar(b"WPR2.lo_val\0", u64::from(wpr2_lo >> 4));
        self.boot_dump_scalar(b"WPR2.hi_val\0", u64::from(wpr2_hi >> 4));
        self.boot_dump_scalar(b"WPR2.frtsOffset\0", self.wpr.frts_offset);
        self.boot_dump_scalar(b"WPR2.frtsSize\0", self.wpr.frts_size);
        self.boot_dump_scalar(b"WPR2.gspFwWprStart\0", self.wpr.gsp_fw_wpr_start);
        self.boot_dump_scalar(b"WPR2.gspFwWprEnd\0", self.wpr.gsp_fw_wpr_end);
        self.boot_dump_scalar(b"BOOTERLOAD.t0_ns\0", now_ns());
    }

    /// Booter Load returned. Stock dumps its `NV_STATUS` as `.status`, but only after `kgspExecuteBooterLoad_HAL`
    /// returned `NV_OK` (it returns early otherwise), so `.status` is `0` here too: this is reached only when
    /// `run` succeeded.
    pub(super) fn boot_dump_booter_result(&self, m0: u32, m1: u32) {
        self.boot_dump_scalar(b"BOOTERLOAD_RESULT.mailbox0\0", u64::from(m0));
        self.boot_dump_scalar(b"BOOTERLOAD_RESULT.mailbox1\0", u64::from(m1));
        self.boot_dump_scalar(b"BOOTERLOAD_RESULT.status\0", 0);
    }

    /// GSP mailbox0 and DEBUGINFO, and the time since `t0`: in seconds while waiting for the status queue, in
    /// nanoseconds when it is linked.
    pub(super) fn boot_dump_initdone(&self, t0: u64, which: InitDone) {
        if !self.boot_dump {
            return;
        }
        let mb0 = self.frd(GSP, 0x040);
        let dbg = self.frd(GSP, flcn_off::DEBUGINFO);
        let dt = now_ns() - t0;
        let (dt_tag, dt, mb0_tag, dbg_tag): (&'static [u8], u64, &'static [u8], &'static [u8]) = match which {
            InitDone::Waiting => (
                b"INITDONE.wait_s\0",
                dt / NS_PER_S,
                b"INITDONE.wait_mailbox0\0",
                b"INITDONE.wait_DEBUGINFO\0",
            ),
            InitDone::Linked => (
                b"INITDONE.dt_ns\0",
                dt,
                b"INITDONE.mailbox0\0",
                b"INITDONE.DEBUGINFO\0",
            ),
        };
        self.boot_dump_scalar(dt_tag, dt);
        self.boot_dump_scalar(mb0_tag, u64::from(mb0));
        self.boot_dump_scalar(dbg_tag, u64::from(dbg));
    }
}
