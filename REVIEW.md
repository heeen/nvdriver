# What reviews look for

`AGENTS.md` has the project rules; this list does not repeat them, and `AGENTS.md` and the behaviour of the stock
driver win where a rule here says something else. The list names mistakes that came up again and again in reviews of
this driver.

## Failures that look like success

- **Error words are not data.** A register read can return a PRI error word (top 12 bits 0xbad, such as 0xbad0_1100 or
  0xbadf_1100) or all ones although the transport reports success. Where that cannot be a valid value of the register,
  reject it before it is stored, restored, masked-written or used as a status predicate. Memory and ROM contents, and
  registers that can legitimately read all ones, need another check.
- **Status zero is not a reply.** A control RPC that returns status zero does not prove the reply was copied back.
  Before decoding an output, caching it, or confirming a free, check the copy-back flag or the reply length and status
  word, and return an invalid-state error for a short reply. Never use the request's unchanged buffer as the result.
- **A timeout is not an answer.** A timeout or transport error is not a reply. Return it as its own error, never as a
  status from the device and never as success, and keep the transport marked failed after it. A reply that arrives
  after its request timed out must be discarded by sequence, not taken as the answer to the next request, and a later
  error must not clear the timeout state.
- **An unconfirmed flush has failed.** Clear the page-table entries first, then invalidate the TLB, and free the
  backing pages or retire the record only once the invalidate is confirmed. The invalidate, a cache flush and a BAR
  readback return a status that must be checked: a timeout, a removed device, an unacknowledged poll or a
  still-pending state is a failure, never success or confirmed completion.
- **Old samples are not new ones.** A telemetry value that could not be read must not be published as a valid sample.
  Keep the sample's acquisition time through caching and republication, invalidate the channel when its read fails,
  and never replace a failed or expired reading with zero, the previous value or a new timestamp. Check each read's
  return code before decoding.
- **Zero and unreadable are not identities.** Zero can be a valid identifier, and an unreadable field is not one. Keep
  an explicit presence flag for device IDs, DSNs and UUIDs, so that an absent field neither matches nor skips a device
  and a present zero still matches where the identifier allows it. Reject a PRI error value such as 0xbadf.... before
  it identifies a GPU.

## Teardown, undo and retry

- **Stop first, then release.** Before a teardown step releases DMA memory, frees a buffer or starts an unload image,
  confirm the engine has stopped: read its reset, halt or scrub status and reject PRI fault values (0xbadf...) and
  timeouts. An unconfirmed stop must block the release, and a failed earlier step must not skip the reset that follows
  it.
- **Kept resources need a way out.** When a teardown step fails and its DMA buffer, mapping, device lease or reference
  is kept for retry, a later path must really release it once the device is quiesced. Check that removal, unbind and
  unload reach that retry, and that the retained object is not dropped or pinned forever once the device is gone,
  including on the removed-device path.
- **An undo counts once it is confirmed.** When an error path undoes a hardware change (restore, rollback, disarm,
  reset), keep the undo obligation until a readback confirms the original state, or for a write-only register the
  completion or state check that the hardware offers. A successful write status alone is enough only where the write
  call guarantees that the value took effect. Do not clear a saved value, release a reservation or set a completion
  flag on a failed undo, and do not discard its error; return it with the state still pending.
- **The record follows the hardware.** Change a local record that mirrors a firmware or hardware object (mirror,
  binding, backing, handle, bookkeeping entry) only after the firmware's free or write result is confirmed. On failure
  or ambiguity keep it in place, return the real status, and queue a retry that can still confirm.
- **Retries belong to one unit.** Retry and deferred-work state for hardware must be kept per unit (device, mapper,
  allocation) with its own deadline and attempt budget. A failed attempt, such as an IRQ rearm or a poll, must
  schedule a retry. A shared timer, budget or flag must not delay, consume or repeat another unit's work, and retries
  must back off while nothing changes.

## Shared state and stale owners

- **Every path takes the lock.** Shared driver state (pools, node facts, tables, registries) may be read or written
  only under the lock that protects it, or through atomics designed for it. This holds on every path, including early
  returns, after a guard is dropped, and in code reached from a worker or under a different mutex.
- **Tables forget removed devices.** Per-device state kept in a table keyed by device ID or slot must be cleared when
  that device is removed, and each lookup must match the exact ID. Do not treat ID 0 as a wildcard, and do not let an
  empty or retired slot match a device that owns another slot. A reused ID must not inherit another device's entries.
- **Pending work carries its owner.** A deferred worker or interrupt that takes a pending value (bits, a capture, an
  acknowledgment) must take the owner ID or generation with it and check that tag at the point of use. Reading the
  owner and the pending bits separately lets a stop and restart reuse the slot, so old bits post under a new owner.

## Bounds and input

- **Reject what stock rejects.** An RM control handler must reject every input the stock ABI rejects, before any
  fallback, NOT_SUPPORTED or OK return. Check counts, indices, enum values and sizes against the layout in use, and
  check the parameter pointer and size before reading fields. Masking or truncating an ID before its range check turns
  an invalid request into a valid answer.
- **Checked arithmetic before access.** Before an access, descriptor or mapping uses an offset, length or computed end
  address, check with checked arithmetic that offset plus length fits inside the buffer, aperture or field it targets.
  A wrapped sum or a value wider than its field must be rejected before any write, not after success is returned.
- **Firmware images are untrusted.** Every offset, length, size and address read from a firmware or ROM image is
  untrusted until it is checked as a whole: its end (start plus size) computed with checked arithmetic and inside the
  image or allowed window, not overlapping another section or descriptor field, and aligned where the format or the
  access needs it. Reject the image before the first write, upload or register access.
- **Report the span that was mapped.** A map must report success only with the span it actually installed. Check a
  zero or partial requested length, a wrapping end address and the window limit before the first page-table write.
  Record exactly the installed span, and return failure when a reservation or record insert fails rather than OK with
  no record.

## What we report and choose

- **Reports match what works.** A device's capability, engine and class reports must come from the same source as the
  allocation and query paths they describe. Report an engine, class or window as present only if a later allocation or
  query on that path will succeed; otherwise clients see a present item that then fails with NOT_SUPPORTED or
  INVALID_CLASS.
- **The ABI is chosen per client.** An ABI or firmware-version choice must come from this client's own negotiation or
  from the configured value, never from a global reported-version slot that another probe, bind or client can
  overwrite. Check that a later bind or negotiation cannot change the layout an existing client already uses.
- **Probe the way the loader loads.** A presence check for firmware must use the same lookup as the loader: the same
  root, the same base for relative paths, the same compressed-file suffixes, and every file the selected mode needs. A
  probe that disagrees with the loader can select a firmware release the loader cannot load, or a mode with an
  incomplete file set.

## Builds and kernels

- **Gate the uses too.** A name excluded by a build-configuration gate must be gated out at every use too, including
  callers in other files and C shims. Otherwise the configuration fails to compile or link even when the call is never
  reached. Check each gated definition against its callers.
- **Kernel APIs need a probe.** Before a kernel-open C shim uses a kernel API, struct member, or header, confirm it
  exists on every supported kernel. Guard it with a capability probe or with the version where it appeared, and give
  older kernels their own path. A guard with the wrong boundary, too new or too narrow, breaks the build or skips a
  working API.

## Tests

- **Wire new symbols into every fixture.** When a change adds a module, a symbol, or a changed signature that a file
  uses, check every test or fixture harness that compiles that file, including #[path] includes and standalone crate
  roots. Each harness must declare or stub what the file now references, and any script that extracts a renamed or
  re-signatured call must follow the rename. Otherwise the test target fails to compile.
- **Prove the operation ran.** A test of a cleanup, unmap, free or reuse path must prove the operation ran. Assert the
  engine call with its full arguments, the released slot, or a value that differs before the call. A check that
  compares zero with zero or the fixture's existing value passes when the operation is skipped.
- **Compare the whole object.** A test that says a state was preserved, cleared or left unchanged must compare the
  whole object it covers (every byte, array element and struct field) with the expected value. Checking one byte,
  element or field lets a regression in the unchecked part pass.
