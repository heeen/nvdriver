# Divergences from stock behaviour

Every place where nvdriver knowingly does something other than stock NVIDIA (580.178.04, or 620.73.04 for the 620
ABI) is listed here, with the stock reference, nvdriver's reason, and the symptom that should lead back to it. Stock
often does a thing for a reason nobody wrote down: when a bug looks unexplained, check this list for the area first.

Rules (AGENTS.md §1.4):
- A divergence is any behaviour that differs from stock on purpose: a shortcut, a simplification, a different
  mechanism, a missing step. Unknown or accidental differences are bugs, not entries.
- Each entry has an ID (`SD-<n>`, never reused). The code site says `stock divergence SD-<n>` in its comment, so
  `rg 'SD-<n>\b'` finds both ends.
- When a divergence is removed, mark the entry **Closed** with the commit instead of deleting it.
- "Stock's likely reason" is a guess unless it cites a source; label it so.

Format: **Stock** (with source), **nvdriver**, **Why**, **Stock's likely reason**, **Suspect it when**, **Code**,
**Status**.

Entries arrive with the change that introduces the divergence, filed under a section for its area (Memory and BAR1,
Display, GSP, ...). IDs are handed out once and keep their number even when another change lands first, so the list
may have gaps. SD-1 to SD-25 are taken by changes under review (SD-24 and SD-25 by the memory-ordering change);
a new entry starts at SD-26.

---

## Memory and BAR1

### SD-1: BAR1 is a fixed 1:1 window plus an on-demand arena
- **Stock:** CPU-RM builds its own BAR1 VA space and maps every CPU mapping on demand, reusing mappings
  (`kbusInitBar1_GM107`, `kbusMapFbAperture_GM107`); 64 KiB pages when BAR1 <= 256 MiB
  (`kbusDetermineBar1Force64KBMapping`). Nothing is mapped permanently except RM's own needs.
- **nvdriver (GSP GPUs, `Ga10xMem::bar1_identity`):** BAR1 below `client_base` + 2 MiB maps VRAM 1:1 for good
  (page-table pool, probe page); only the rest (about 146 MiB of 256 on TU104) is an on-demand arena of 64 KiB pages.
- **Why:** the page-table pool is written by the CPU through BAR1 and needs a fixed mapping; the arena was added on
  top of the earlier all-identity window (nvd-j8t.28).
- **Stock's likely reason:** with on-demand mapping all of BAR1 is shared by whoever maps now; no fixed carve-out
  wastes it, and any VRAM offset is mappable.
- **Suspect it when:** a CPU map fails with -12 / `NV_ERR_NO_MEMORY`, or a dma-buf importer's map or mmap fails
  with -ENOSPC (arena full); P2P through BAR1 or `nv_rs_modeset_vram_alloc(BAR1-mappable)` fails for memory above
  about 110 MiB (they only use the static window); `BAR1: static map past the window refused` in dmesg. dma-buf
  exports map pieces the window covers 1:1 and the rest through the arena at map time (`dmabuf_bar1_place`).
- **Code:** `src/nvidia/kernel/ga10x_mem.rs` (`bar1_identity`, `bar1_dyn_*`), `src/nvidia/src/mmu/bar1_dynamic.rs`
  (`init_window`), `rmapi_memory.rs` (`gsp_bar1_static_check`), `rmapi_node.rs` (`dmabuf_bar1_place`).
- **Status:** open.

### SD-2: an arena unmap that is not confirmed retires the range
- **Stock:** (GV100 path in this tree) keeps such ranges as `pending_unmap_ops` and retries.
- **nvdriver:** the VA range is left out of the free list for good and an error is noted.
- **Why:** a stale BAR1 TLB entry may still name the range; never handing it out again is the safe minimum.
- **Suspect it when:** `BAR1 arena: unmap not confirmed, range retired` appears; the arena slowly shrinks.
- **Code:** `src/nvidia/kernel/ga10x_mem.rs` (`bar1_dyn_unmap`).
- **Status:** open.

### SD-24: the Turing membar WAR is set on every client TLB invalidate, not only on downgrades
- **Stock:** `kgmmuInvalidateTlb_GM107` (`kern_gmmu_gm107.c:230-235`, 620.85.02) calls
  `kgmmuSetTlbInvalidateMembarWarParameters_HAL` for every non-BAR2 PTE downgrade (unmap, permission drop). On Turing
  (`kern_gmmu_tu102.c:181-182`) that sets `SYS_MEMBAR_TRUE` and `ACK_GLOBALLY` in `MMU_INVALIDATE`. On Ampere and
  later the callback does nothing.
- **nvdriver:** `Ga10xMem::tlb_invalidate` sets both bits on every Turing client invalidate (`0x8000_00c1`, or
  `0x8000_00c3` for all PDBs). Its callers do not say whether the change was a downgrade. Before this entry, both
  bits were missing on every invalidate.
- **Why:** without the barrier, an engine write already translated through a dropped entry can land after the pages
  go back to the kernel. That is the leading suspect for the 2026-12-17 memory corruption (nvd-0ri.13), which showed
  up once the PAT pool no longer held freed WC/UC pages back. Setting the bits on upgrades too costs a little
  latency and is never wrong.
- **Stock's likely reason:** skips the system membar on upgrades because nothing in flight can be using a mapping
  that does not exist yet.
- **Suspect it when:** map-heavy workloads (UVM, many small allocations) have noticeably higher latency on Turing
  than stock. The fix is to pass a downgrade flag from the unmap callers.
- **Code:** `src/nvidia/src/gpu/ga10x_gsp.rs` (`VfTlbInvalidate::MEMBAR_WAR`), `src/nvidia/kernel/ga10x_mem.rs`
  (`tlb_invalidate`).
- **Status:** open.

### SD-25: GPU-cacheable sysmem frees evict the L2 only on Turing, Ampere and Ada
- **Stock:** `memdescFlushGpuCaches` (`mem_desc.c:1775-1790`, 620.85.02) runs `kmemsysCacheOp_HAL(.., FB_CACHE_EVICT)`
  before a GPU-cacheable system-memory free. Up to Ada that is `kmemsysCacheOp_GM200`: sysmembar, then
  `NV_UFLUSH_L2_FLUSH_DIRTY` and `L2_SYSMEM_INVALIDATE` (VF 0xf00 from Turing on), each polled.
  Hopper and later use `kmemsysCacheOp_GH100`.
- **nvdriver:** `Ga10xGpu::evict_sysmem_from_l2` does the GM200 sequence on Turing, Ampere and Ada, and GB20x has
  its own sequence (`gb20x_evict_sysmem`, #1835). Hopper (GH100) and the native pre-GSP families still do nothing
  there. Before these, no family did anything (the hook only counted).
- **Why:** the GH100 sequence and the native families' register access were not derived for this change.
- **Stock's likely reason:** a dirty L2 line of a freed page is written back after the page is reused.
- **Suspect it when:** memory corruption after GPU-cacheable sysmem frees on Hopper or pre-Turing GPUs.
- **Code:** `src/nvidia/kernel/rmapi_memory.rs` (`flush_gpu_cache`), `src/nvidia/kernel/ga10x.rs`
  (`evict_sysmem_from_l2`), `src/nvidia/src/gpu/ga10x_gsp.rs` (`pre_hopper_evict_sysmem`).
- **Status:** open (Turing, Ampere, Ada and GB20x closed).

## GSP

### SD-13: GSP logs go to a host mirror, not to the kernel log
- **Stock:** `kgspDumpGspLogs` decodes LibOS log records into the RM log (nvlog / dmesg with `NVreg_EnableGpuFirmwareLogs`).
- **nvdriver:** copies the raw rings at the same points into a fixed 128-ring host mirror, read out by tools; nothing
  at frame rate reaches dmesg.
- **Why:** dmesg cannot take the volume during modesets; decoding happens offline (`tools/gsp_log_decode.py`,
  `tools/gsp_log_sites.tsv`).
- **Not mirrored:** a GMC profile (`LOGS_GMC`, eight rings, would cost 64 MiB of mirrors per GPU) and a ring
  whose mirror could not be allocated. There debugfs serves the live ring: only the last ring's worth (64 KiB,
  4 KiB for LOGROOT/LOGRMON), `lost` stays 0 whatever was overwritten, and nothing is left once GSP-RM is torn
  down.
- **Also unlike stock:** stock samples `put` once and trusts the copy (`libosExtractLogs`); the mirror reads
  `put` again after copying and counts slots GSP-RM may have lapped meanwhile as lost (`log_intact_from`).
- **Suspect it when:** GSP log records are missing (mirror wrapped, or no mirror) around a failure.
- **Code:** `src/nvidia/kernel/ga10x_gsp.rs` (`LOG_MIRROR_RINGS`).
- **Status:** open.

