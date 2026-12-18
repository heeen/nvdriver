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

### SD-3: KMS memory gets BAR1 on first CPU use and keeps it until free
- **Stock:** nvidia-drm maps dumb buffers up front at creation (`nv_drm_dumb_create`: "Always map dumb buffer
  memory up front", `ioremap_wc`); other NVKMS memory is CPU-mapped through `mapMemory` when a mapping is requested
  and unmapped with it.
- **nvdriver:** `kms_alloc_memory` and imports take no BAR1. `kms_map_bar1` (ops `map_bar1`) maps on the first drm
  mmap, vmap, prime fence context or vblank semaphore kernel map, and the mapping stays until the memory is freed.
- **Why:** scanout reads VRAM through the ContextDma and needs no BAR1; mapping everything up front used up the
  arena (SD-1) with the greeter's buffers.
- **Stock's likely reason (guess):** an up-front dumb-buffer map turns mmap failure into creation failure, which
  userspace handles better than a failing mmap.
- **Suspect it when:** an mmap/vmap of a DRM buffer fails with -ENOMEM (`kms_map_bar1: ... no BAR1 mapping`);
  arena use grows with buffers that were once CPU-mapped.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_map_bar1`), `kernel-open/nvidia-drm/nvidia_rs_drm.c`
  (`nv_rs_kms_mem_bar1`).
- **Status:** open (unmap with the last CPU mapping: nvd-j8t.29).

### SD-4: drm mmap of arena memory faults pages in
- **Stock:** `nv-mmap.c` maps the whole BAR range at mmap time (`nv_io_remap_page_range`).
- **nvdriver:** all KMS vidmem, static window and arena alike (upstream #1525), is mapped by a fault handler
  (`nv_rs_gem_bar1_vm_ops`, `nv_rs_dyn_bar1_fault`) one page at a time, so a GPU removal can zap it too.
- **Why:** revocation (SD-5) zaps the VMAs with `unmap_mapping_range`, and later faults SIGBUS instead of reaching
  a reused BAR1 range.
- **Suspect it when:** a process gets SIGBUS on mapped GPU memory (`dynamic BAR1 fault ... SIGBUS` in dmesg), or a
  first touch of a large buffer is slow.
- **Code:** `kernel-open/nvidia-drm/nvidia_rs_drm.c` (`nv_rs_gem_bar1_vm_fault`), `kernel-open/nvidia/rmapi_node.c`
  (`nv_rs_dyn_bar1_fault`).
- **Status:** open.

### SD-5: arena mappings are revoked on suspend, park and teardown
- **Stock:** BAR1 mappings survive suspend; RM restores BAR1 on resume.
- **nvdriver:** arena maps are revoked (user VMAs zapped, later faults SIGBUS), and `kms_revoke_dyn_bar1` frees KMS
  memory that holds an arena cookie.
- **Why:** the arena page tables live in VRAM and are rebuilt at bring-up; nothing restores them yet.
- **Suspect it when:** anything breaks after suspend/resume or a GPU park: SIGBUS in compositors, vanished
  framebuffers, `dynamic BAR1 map ... revoked by` lines from a non-unmap caller.
- **Code:** `kernel-open/nvidia/rmapi_node.c` (`nv_rs_rmapi_revoke_dyn_bar1_matching_locked`),
  `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_revoke_dyn_bar1`).
- **Status:** open (nvd-j8t.29).

### SD-6: block-linear KMS memory carries a kind hint
- **Stock:** `nvKmsKapiAllocateVideoMemory` sends no PTE kind; RM picks it from the attr bits.
- **nvdriver:** passes `caps.generic_page_kind` for block-linear allocations.
- **Why:** kept from before the request was aligned with stock (2556f5eb); not re-derived.
- **Suspect it when:** block-linear or compressed surfaces show corruption or fail to allocate.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_alloc_memory`, `req_pte_kind`).
- **Status:** open, to be checked against REA.

## Display

### SD-7: DPMS off on DP sends no DPCD D3 and does not power down the link
- **Stock:** DPLib `setPanelPowerParams` writes DPCD 0x600 (D0/D3) and `powerdownLink` drops the link.
- **nvdriver:** neither.
- **Why:** in RM's automatic DP mode GSP-RM refuses the 0-lane DP_CTRL of `powerdownLink` (NV_ERR_GENERIC, tried
  2026-12-16).
- **Stock's likely reason:** lets the monitor sleep and saves link power; some sinks expect D3 before a retrain.
- **Suspect it when:** a monitor does not sleep on DPMS off, or link training fails after DPMS on.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (DPMS path, comment "Stock nvRmSetDpmsEvo").
- **Status:** open.

### SD-8: colour depth downgrade stops at 8 bpc
- **Stock:** `nvDowngradeColorBpc` continues to 6 bpc for RGB when 8 does not fit the link.
- **nvdriver:** stops at 8; no 6 bpc PIXEL_DEPTH is programmed.
- **Suspect it when:** a high mode on a narrow link (few lanes, low rate) is refused although stock shows it.
- **Code:** `kms_validate_output_bpc_locked`.
- **Status:** open.

### SD-9: OR pixel depth follows the surface at modeset time
- **Stock:** derives the output depth from the dpy (EDID, link), independent of the framebuffer format.
- **nvdriver:** uses the surface depth at modeset; a later format-only flip keeps it.
- **Suspect it when:** colour banding or wrong depth after switching between 8- and 10-bit surfaces.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (commit path, "OR depth stays what the last modeset chose").
- **Status:** open.

### SD-10: 620 QUERY_DPY_DYNAMIC_DATA leaves maxWidth/HeightInPixels and allmCapable at 0
- **Stock 620:** fills them from the device caps and EDID.
- **Suspect it when:** a 620 client refuses large modes or never enables ALLM.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (620 dynamic-data reply).
- **Status:** open.

### SD-11: 620 dpyOutputColor is not validated against the mode
- **Stock 620:** checks the requested output colour (format, bpc, range) against the mode.
- **Suspect it when:** a 620 client sets an output colour the link cannot carry and gets a black screen instead of
  an error.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (620 validate-mode request).
- **Status:** open.

### SD-12: vblank semaphore surfaces are imported at ENABLE, not REGISTER_SURFACE
- **Stock:** imports a useFd surface's RM object when the surface is registered.
- **nvdriver:** imports the retained export fd through a temporary fd when the vblank semaphore is enabled.
- **Suspect it when:** vblank semaphore enable fails (`vblank sem surface import (0x3d06) failed`) although the
  surface registered fine.
- **Code:** `kms_vblank_sem_map`.
- **Status:** open.

### SD-16: no WINIM channels, and windows not owned before a head is used
- **Stock:** 580/620 `nvRMSetupEvoChannels` allocates every window immediate channel (C57B) next to each window
  channel, and `EvoInitWindowMappingC3` assigns windows to heads (`win >> 1`) at init.
- **nvdriver:** allocates window channels only, and gives a window an owner when its head is first modeset (in a
  core update of its own, before the interlocked modeset update; see the comment at the `!hs->hw_active` push).
- **Why:** nothing here uses immediate point-in updates; ownership at modeset was enough. Allocating WINIM and
  assigning owners early did not change the cursor failure that led here (dumps in nv620-spike/dispdump-winim,
  -owner).
- **Suspect it when:** a window update fails INVALID_STATE right after a head is enabled, or a window point-in
  (cursor-like plane move) is needed.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_init_rm_display_session`, `kms_hw_commit_head`).
- **Status:** open.

### SD-17: colour pipeline: no dither, wider format bounds, no LUT notifier wait, NVKMS SET_LUT refused
- **Stock:** sets `HEAD_SET_DITHER_CONTROL` (0x221 on a TU104 8 bpc DP head) and core window format usage
  bounds 0x7. `nvEvoSetLut` waits for the LUT notifier before reusing one of a head's three LUT buffers, and the
  NVKMS `SET_LUT` ioctl programs client LUTs.
- **nvdriver:** the default LUT, the three LUT buffers per head and the DRM `DEGAMMA_LUT` / `CTM` / `GAMMA_LUT`
  properties follow stock per class (C37E: UNORM14 LUTs by ctxdma, no default LUT; C57E..C67E: FP16 ILUT / UNORM16
  OLUT by ctxdma; C97E+: the same by vidmem address). Dither is left at 0. Format bounds are 0xe (the packed RGB
  formats the primary plane advertises). The NVKMS `SET_LUT` ioctl still refuses real LUTs (`-ENODEV`); only DRM
  drives them. No notifier wait: one commit per vblank per head is assumed. Only the C57E path has run on
  hardware (TU104); C37E and C97E+ are built from stock's code and headers alone.
- **Why:** dither and bounds are cosmetic for 8 bpc RGB scanout; no NVKMS client sets LUTs yet.
- **Suspect it when:** banding on 8 bpc panels; a format outside 0xe refused by the window; a gamma change that
  tears or flashes during fast night-light transitions; on Volta or Blackwell, any `CMDre` at a LUT/CSC method
  (C37: 0x2b0..0x2ec window, 0x20a4..0x20ac head; C97: 0x688/0x68c window, 0x2158/0x215c head) or a cursor
  enable refused with `CMDre 0 200 1 5 43`.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_set_head_color`).
- **Status:** open.

### SD-23: a sysmem DRM framebuffer gets a ContextDma attempt instead of no NVKMS surface
- **Stock:** `nv_drm_framebuffer_init` (`nvidia-drm-fb.c:167,236`, 620.73.04) creates no NVKMS surface
  (`pSurface = NULL`) when a plane's memory is not vidmem and the device has video memory. ADDFB2 still
  succeeds; the plane check (`nvidia-drm-crtc.c:1241`, cursor `:317`) returns -EINVAL on commit.
- **nvdriver:** ADDFB2 calls `prepare_scanout`, which tries an NV01_CONTEXT_DMA over the sysmem and binds it.
  For fd-imported, non-contiguous sysmem the alloc fails (0x33), the memory is marked `no_scanout`, and the plane
  check returns -EINVAL. The user-visible result matches stock. Our own forced-sysmem fbdev and dumb-fallback
  buffers rely on the same path to scan out when they are DMA-contiguous; stock would refuse them.
- **Why:** the fbdev console fallback (fbdev=1 without vidmem) needs sysmem scanout.
- **Stock's likely reason (guess):** a pre-C9 ContextDma is base plus limit, so display cannot reach
  non-contiguous sysmem; stock does not try.
- **Suspect it when:** dmesg shows `no sysmem pages (-95)`, `sysmem ContextDma alloc/bind failed; not scannable`
  or `fb N memory cannot be scanned out` for a client that rendered without a modifier (e.g. `kmscube -A` without
  `-m`; NVIDIA GBM places linear surfaces in PCI memory, stock as well). That client also fails on stock.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_prepare_scanout`),
  `kernel-open/nvidia-drm/nvidia_rs_drm.c` (`nv_rs_plane_atomic_check`).
- **Status:** open.

## GSP

### SD-13: GSP logs go to a host mirror, not to the kernel log
- **Stock:** `kgspDumpGspLogs` decodes LibOS log records into the RM log (nvlog / dmesg with `NVreg_EnableGpuFirmwareLogs`).
- **nvdriver:** copies the raw rings at the same points into a host mirror of 128 rings of each log (sized from the
  ring: 8 MiB for a 64 KiB log, 0.5 MiB for a 4 KiB one), read out by tools; nothing at frame rate reaches dmesg.
- **Why:** dmesg cannot take the volume during modesets; decoding happens offline (`tools/gsp_log_decode.py`,
  `tools/gsp_log_sites.tsv`).
- **Not mirrored:** a ring whose mirror could not be allocated. There debugfs serves the live ring: only the last
  ring's worth (64 KiB, 4 KiB for LOGROOT/LOGRMON), `lost` stays 0 whatever was overwritten, and nothing is left
  once GSP-RM is torn down.
- **Also unlike stock:** stock samples `put` once and trusts the copy (`libosExtractLogs`); the mirror reads
  `put` again after copying and counts slots GSP-RM may have lapped meanwhile as lost (`log_intact_from`).
- **Suspect it when:** GSP log records are missing (mirror wrapped, or no mirror) around a failure.
- **Code:** `src/nvidia/kernel/ga10x_gsp.rs` (`LOG_MIRROR_RINGS`).
- **Status:** open.

### SD-14: SEMSURF_EXPORT_TO_SYNCOBJ_POINT frees its chain node on failure
- **Stock:** 620 `nv_drm_semsurf_export_to_syncobj_point_ioctl` (`nvidia-drm-fence.c`) allocates the
  `dma_fence_chain` before creating the semsurf fence and does not free it when that fails.
- **nvdriver:** frees it with `dma_fence_chain_free`. Statuses and their order are unchanged.
- **Why:** a leak on a user-triggerable error path. Stock's likely reason: oversight.
- **Suspect it when:** never expected to matter; listed for completeness.
- **Code:** `kernel-open/nvidia-drm/nvidia_rs_drm.c` (`nv_rs_ioctl_semsurf_export_to_syncobj_point`).
- **Status:** open.

### SD-15: SET_FLIPLOCK_GROUP is refused
- **Stock:** 580 `SetFlipLockGroup` (`nvkms.c`) validates the request (devices, disps, active heads, modeset
  ownership) and `nvSetFlipLockGroup` (`nvkms-evo.c`) enables hardware fliplock across the requested heads.
- **nvdriver:** returns `-EINVAL` for every request, with a one-time warning. Stock's own failures are also
  `-EINVAL`, so only a valid request differs.
- **Why:** nothing in nvidia_rs_modeset drives fliplock yet. 620 changed the layout (328 -> 72 bytes), so 620
  clients are refused before the handler (bead nvd-j8t.15).
- **Suspect it when:** a multi-head or framelock client (nvidia-settings, a VR compositor) fails to lock flips;
  dmesg shows "SET_FLIPLOCK_GROUP ... refused".
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`nv_rs_modeset_set_fliplock_group`).
- **Status:** open.

### SD-18: OOMRPT LibOS region allocation failure is fatal
- **Stock:** 620 `kgspSetupLibosInitArgs` (`kernel_gsp.c` ~8203) logs "OOM diagnostics disabled" and continues
  with `nvStatus = NV_OK` when `_kgspAllocOomReportMemDesc` fails.
- **nvdriver:** `append_oom_report` (gated on `layout.oom_report_bytes != 0`) returns the allocation/write error
  to the caller, which fails the boot.
- **Why:** a 620 TU104 boot without the OOMRPT region stalls after LibOS start; keeping the failure fatal is the
  safer host-side behaviour until that stall is understood and matched.
- **Stock's likely reason:** OOM diagnostics are optional; boot must not fail for a reporting buffer.
- **Suspect it when:** GSP boot fails with a DMA alloc error around LibOS args, while stock would have continued.
- **Code:** `src/nvidia/kernel/ga10x_gsp.rs` (`append_oom_report`).
- **Status:** open.

## DisplayPort link training

### SD-19: SET_MANUAL_DISPLAYPORT is not sent when a DP connector is probed
- **Stock:** `EvoMainLink`'s constructor (`dp_evoadapter.cpp:159-165`, 620.73.04) sends
  `NV0073_CTRL_CMD_DP_SET_MANUAL_DISPLAYPORT` (0x00731365, subdevice only) once per link so RM hands off the
  DisplayPort hardware.
- **nvdriver:** does not send it at probe unless `dp_manual_at_init=1` (default 0). The DSC path still sends it
  when a mode actually needs manual watermarks. Virtual fallback connectors are not probed as sinks.
- **Why:** the control latches manual DP for the whole GPU and disables RM's automatic UHBR/watermark path.
  Shipping it on by default would change every SST mode, not only the 4K120 failure under investigation.
- **Stock's likely reason:** DPLib owns link training from the moment the link object exists.
- **Suspect it when:** a mode that stock trains with manual watermarks is left on RM auto-watermarks; dmesg has
  no `DP_SET_MANUAL_DISPLAYPORT` at probe. Set `dp_manual_at_init=1` to match stock.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_query_connectors`, `dp_manual_at_init`).
- **Status:** open.

### SD-20: DP_NOTIFY_LT does not bracket training
- **Stock:** 620 `EvoMainLink::train` (`dp_evoadapter.cpp` ~1446 and ~1676) sends
  `NV0073_CTRL_CMD_DP_NOTIFY_LT` (0x0073138f, 12 bytes: subdevice, displayId, `bLTInProgress` at offset 8).
  TRUE goes out before training when `link.lanes != 0`; FALSE goes out afterwards only if TRUE succeeded.
  The control is not in the 580 tree.
- **nvdriver:** sends the bracket only when `dp_notify_lt=1` (default 0) and the GMC ABI is selected
  (`NV_RS_KMS_ABI_FLAG_GMC`). A failing FALSE send is logged and does not fail the mode.
- **Why:** 580 RM does not implement the control, and whether 620's bracket changes the AUX 0x25 window is the
  live question. Default off keeps the current train sequence.
- **Stock's likely reason:** RM wants to know link training is in progress so it can hold off other DP work.
- **Suspect it when:** 620 link training behaves differently from stock around HPD or FEC and dmesg shows no
  `DP_NOTIFY_LT`. Set `dp_notify_lt=1` on a 620 GSP to match stock.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_dp_ctrl_train`, `kms_dp_notify_lt_send`).
- **Status:** open.

### SD-21: a refused DP_CTRL retries once with FALLBACK_CONFIG, at the same rate
- **Stock:** `EvoMainLink::train` (`dp_evoadapter.cpp` ~1514-1659) clears `FALLBACK_CONFIG` before each
  `DP_CTRL`, sleeps `retryTimeMs`, and stops that inner loop after success or 3 tries or `retryTimeMs == 0`.
  The outer loop then sets `FALLBACK_CONFIG` and walks `lowerConfig` / `CR_DONE_LANE`, clearing the bit again
  before the next `DP_CTRL`.
- **nvdriver:** same inner loop (up to 3 calls, sleep `retryTimeMs` only while it is non-zero). After that,
  one `DP_CTRL` with `FALLBACK_CONFIG` (bit 14) at the same bw and lanes. No `lowerConfig` walk. Downspread
  bits are set when a successful `GET_CAPS` says the GPU has no downspread. `TRAIN_PHY_REPEATER` is set when
  `bIsTrainPhyRepeater` is set and the DPCD repeater count equals the DFP count, including 0 == 0.
- **Why:** the rate ladder is a second policy on top of the retry the 0x25 window needs. Keeping the existing
  same-rate fallback preserves the host tests and the previous DSC rollback behaviour.
- **Stock's likely reason:** a sink that fails clock recovery at the requested rate can still train at a lower one.
- **Suspect it when:** stock trains a lower rate after `DP_CTRL` fails and nvdriver either succeeds at the
  original rate via bit 14 or gives up. dmesg: `DP_CTRL bw=0x.. lanes=.. refused ... retrying with fallback`.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_dp_ctrl_train`, `kms_dp_ornament_cmd`).
- **Status:** open.

### SD-22: a failed sink-cap read installs fake DPCD immediately
- **Stock:** `DPCDHALImpl::notifyHPD(true)` (`dp_configcaps.cpp:1150-1169`, 620.73.04) calls
  `parseAndReadCaps` and, while `dpcdOffline`, tries again up to 3 times. `notifyHPD(false)` reads `NV_DPCD_REV`
  (16 AUX retries) and calls `populateFakeDpcd` only when that read fails.
- **nvdriver:** probe and hotplug try the cap read once. Any failure stores fake DPCD (revision 1.1, HBR3 x4,
  the `populateFakeDpcd` ceiling) and drops the previous slot. A disconnected DP display is stored as fake
  without an AUX read. Validation and training never touch AUX.
- **Why:** the live failure is an AUX read that already succeeded at probe and then returns 0x25 during
  atomic_check. Re-reading there is what admitted the GPU maximum. A second or third read on the hotplug path
  can be added if the single attempt proves too eager.
- **Stock's likely reason:** some eDP and LG panels answer AUX only after HPD has settled.
- **Suspect it when:** a sink that stock trains at its real rate is trained at the fake HBR3 ceiling (or
  rejected) after one AUX failure at probe or hotplug. The caps line ends in `fake`.
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`kms_dp_refresh_sink_caps_gsp`).
- **Status:** open.
