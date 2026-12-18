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

## Display

### SD-15: SET_FLIPLOCK_GROUP is refused
- **Stock:** 580 `SetFlipLockGroup` (`nvkms.c:4753-4840`) validates the request (devices, disps, active heads, modeset ownership) and `nvSetFlipLockGroup` enables hardware fliplock across the requested heads.
- **nvdriver:** returns `-EINVAL` for every request, with a one-time warning. Stock's own failures are also `-EINVAL`, so only a valid request differs.
- **Why:** nothing in `nvidia_rs_modeset` drives fliplock yet. 620 changed the layout (328 -> 72 bytes), so 620 clients are refused before the handler.
- **Stock's likely reason:** guess: fliplock keeps multi-head flips from tearing across CRTCs that share a swap group.
- **Suspect it when:** a multi-head or framelock client (nvidia-settings, a VR compositor) fails to lock flips; dmesg shows "SET_FLIPLOCK_GROUP ... refused".
- **Code:** `kernel-open/nvidia-modeset/nvidia_rs_modeset.c` (`nv_rs_modeset_set_fliplock_group`).
- **Status:** open.
