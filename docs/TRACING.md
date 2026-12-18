# Tracing, failure reporting and crash capture

What nvidia_rs records while it runs, how to keep it on disk, and how to read it back. Everything here observes the
driver. Nothing loads, reloads or resets anything, except the crash-capture setup at the end, which changes kernel
settings until the next reboot. Do not run any of it on geodd03 (AGENTS.md §2) without checking the section first.

## 1. Failure reporting in the driver

An error path in the C shims or in a Rust FFI export must leave a log line and a `nvidia_rs:fail` trace event. A path
that returns an error and says nothing is a bug. `tools/check_silent_errors.py` finds such paths, and validate_all runs
it in its `silent_errors` step.

C (`kernel-open/common/nv_rs_trace_emit.h`, shared by nvidia_rs, nvidia_rs_modeset and nvidia_rs_drm):

| Macro | Use |
|---|---|
| `NV_RS_FAIL(module, rc, fmt, ...)` | Logs `module: function: message` (ratelimited), traces it, and evaluates to `rc`. |
| `NV_RS_CHECK(module, expr)` | Evaluates an int status. A nonzero status is logged as `expr = value` and traced. |
| `NV_RS_WAIT_TIMEOUT(module, expired, budget_ms, fmt, ...)` | Wraps a wait's own expiry test. On expiry it logs `no <what> within N ms` and traces value -110 with the budget. |

Rust: every `#[no_mangle] nv_rs_*` export that returns an i32 status hands an error to C through
`ffi_status(res, c"nv_rs_<export>")` (`src/nvidia/kernel/ffi_status.rs`). `Ok(v)` is returned unchanged. For
`Err(status)` it calls `nv_rs_ffi_fail` (`kernel-open/nvidia/nv_rs_trace.c`), which prints
`nvidia_rs: <export>: status <n> (0x<n>)` (ratelimited) and traces `fail` with module `nvidia_rs`, func `<export>`
and value `<n>`. The returned value and the order of checks stay exactly as they were.

`nv_rs_core::gpu::bar0_poll::poll_until_checked` is `#[track_caller]`. Its error, `PollError { status, at }`, carries
the `core::panic::Location` of the line that polled, so a timeout report can name that call site and not the helper.

The checker's rules (`python3 tools/check_silent_errors.py --help`; the fixtures are in `tests/silent-errors/`):

- **R1**: a timeout (`-ETIMEDOUT`, or an expired `wait_event*_timeout`, `wait_for_completion*_timeout`,
  `dma_fence_wait_timeout`, `schedule_timeout*` or `read*_poll_timeout*`) that is not reported.
- **R2**: an RM status dropped with a `(void)` cast.
- **R3**: a wrapper whose whole body discards a status.
- **R4**: a Rust export that returns an error status without `ffi_status()`. This covers a literal negative errno, a
  named errno (`EINVAL`, `-EIO`, `nvkms::EINVAL`), and a Result's error passed through unchanged (`Err(e) => e`,
  `map_or_else(|e| e, ..)`, `unwrap_or_else(|e| e)`). R4 is a warning by default. With `--strict` it is fatal, which is
  how validate_all runs it.

The silent-ok rule: a path that is silent on purpose gets a `silent-ok: <reason>` comment on its line or on the line
before. The reason is required. One comment exempts one finding. Example:

```c
return -ETIMEDOUT; /* silent-ok: the enclosing NV_RS_WAIT_TIMEOUT reported it */
```

## 2. Tracepoints

nvidia_rs.ko defines the trace system `nvidia_rs` (`kernel-open/nvidia/nv_rs_trace.h`). The other modules call
nvidia_rs's exported emitters, so all their events appear under that one system.

| Event | Emitted by | Fields |
|---|---|---|
| `nvidia_rs:rm_op` | rmapi_node.c, per RM API call | client, escape, id, status, dur_ns |
| `nvidia_rs:semsurf` | nvidia_rs_drm.c, nvidia_rs_modeset.c (semaphore-surface waiters and fences) | kind, obj, index, a, b, status |
| `nvidia_rs:kms_flip` | nvidia_rs_modeset.c (flip commit, done, fail) | kind, head, a, b, status |
| `nvidia_rs:fail` | `NV_RS_FAIL`, `NV_RS_CHECK`, `NV_RS_WAIT_TIMEOUT`, `ffi_status()` | module, func, value, budget_ms |

To record the events (root; the module must be loaded first, because events of a module loaded after `trace-cmd`
started are not enabled):

```sh
trace-cmd record -C mono -e nvidia_rs -e dma_fence -e drm -o nv.dat     # Ctrl-C to stop
trace-cmd report -i nv.dat > nv-report.txt
```

`-C mono` stamps events with CLOCK_MONOTONIC, which the timeline merger (§4) needs. Without trace-cmd:

```sh
echo 1 > /sys/kernel/tracing/events/nvidia_rs/enable
cat /sys/kernel/tracing/trace_pipe
```

To watch failures alone, enable only `events/nvidia_rs/fail/enable`.

## 3. GSP-RM logs: debugfs and nv_rs_logd

Each GPU that runs GSP-RM has `/sys/kernel/debug/nvidia_rs/<bdf>/gsp_logs` (root, read-only,
`kernel-open/nvidia/gsp_log_adapter.c`). It holds one 24-byte header plus a host mirror of GSP's ring for each LibOS
ring. Each read first copies the new records from GSP's rings into the mirror. To decode a one-off copy:

```sh
cp /sys/kernel/debug/nvidia_rs/0000:01:00.0/gsp_logs gsp_logs.bin
python3 tools/gsp_log_decode.py gsp_logs.bin [--ring LOGRM] [--last 200] [--sites] [--fw /lib/firmware/nvidia/<rel>/gsp_tu10x.bin]
```

`tools/nv_rs_logd.py` keeps the log on disk continuously. It is a root daemon. Every 100 ms it reads the new records
of every GPU and appends them to `<root>/gsp/<bdf>/current.log`, one line per record:

```text
<host UTC> <host CLOCK_MONOTONIC ns> <GSP ns> <ring> <text>
```

- **Rotation:** files are rotated at `--rotate-bytes` and compressed (zstd, or gzip without zstd). The oldest
  segments are deleted while the total exceeds `--budget-bytes`.
- **Restarts:** the daemon resumes from `state.json` instead of logging the mirror again.
- **`--trace`:** also supervises `trace-cmd record -C mono -e nvidia_rs -e dma_fence -e drm` into `<root>/trace/`.
  The recording is split at `--trace-split-bytes` and restarted when a GPU appears.

To run it as a service (`tools/systemd/nv-rs-logd.service`; nothing installs it for you):

```sh
sudo cp tools/systemd/nv-rs-logd.service /etc/systemd/system/
sudoedit /etc/systemd/system/nv-rs-logd.service   # ExecStart: this checkout's path; add --trace if wanted
sudo systemctl daemon-reload && sudo systemctl enable --now nv-rs-logd
journalctl -u nv-rs-logd -f                         # the daemon's own notes; data is under /var/log/nvidia_rs
```

Or run it in the foreground: `sudo python3 tools/nv_rs_logd.py --root /var/log/nvidia_rs --trace`.

### release_retained

`/sys/kernel/debug/nvidia_rs/release_retained` is a root-only, write-only file (`kernel-open/nvidia/retained_release.c`;
this is our addition, stock has no such path). A teardown that could not prove GSP-RM stopped keeps the DMA memory the
firmware may still reach. Each kept set pins the module, so `rmmod nvidia_rs` fails with refcount > 0 even after the GPU
is unbound. Writing the BDF of an unbound GPU makes the driver reset it by FLR only (never a bus reset). The held sets
are freed only if the FLR succeeded:

```sh
echo 0000:01:00.0 > /sys/kernel/debug/nvidia_rs/release_retained   # GPU unbound first; then rmmod nvidia_rs
```

**This is a GPU reset. Never use it on geodd03 (AGENTS.md §2).** On the workstation it is the alternative to a
reboot after a failed GSP teardown. dmesg says what happened: `unbind <driver> first`, `no FLR, memory stays held
until reboot`, or `FLR failed (rc), memory stays held`.

## 4. Merging everything into one timeline

`tools/nv_rs_timeline.py` merges these sources and sorts them by wall-clock time:

- the GSP logs (nv_rs_logd output);
- a `trace-cmd report` text;
- ioctl captures.

```sh
python3 tools/nv_rs_timeline.py --gsp /var/log/nvidia_rs/gsp/0000:01:00.0 \
    --trace nv-report.txt --ioctl cap.jsonl@2026-12-16T10:00:00Z --since 10:00:05 --until 10:00:09
```

- **GSP time:** GSP time is mapped to host time with the smallest host - GSP offset per GSP boot.
- **Trace time:** trace times (CLOCK_MONOTONIC, hence `-C mono`) move to wall time with the logs' wall - monotonic
  offset.
- **ioctl time:** ioctl records carry no absolute time. `@START` says when the capture began, and their times are
  estimates, marked `~`.

## 5. ioctl captures

`tools/ioctl_capture/nv_ioctl_capture.c` is an LD_PRELOAD shim. It records every ioctl a process sends to
`/dev/nvidia*` as JSON lines, plus `/dev/dri/*` when `NV_CAPTURE_DRM` is set. It only reads memory:

```sh
gcc -shared -fPIC -O1 -o target/nv_ioctl_capture.so tools/ioctl_capture/nv_ioctl_capture.c -ldl
NV_CAPTURE_DRM=1 NV_CAPTURE_OUT=/tmp/cap-%c-%p.jsonl LD_PRELOAD=$PWD/target/nv_ioctl_capture.so <workload>
```

`tools/ioctl_capture/decode_nv_drm.py` names and decodes the DRM ioctls in those captures:

- core DRM ioctls, from `<drm/drm.h>`;
- nvidia-drm's private ioctls, from `nvidia_rs_drm.c`'s UAPI block;
- 620-only ioctls, from the installed 620 header.

Field layouts come from a gcc probe, cached in `target/ioctl_capture/`:

```sh
python3 tools/ioctl_capture/decode_nv_drm.py cap.jsonl [--filter 'SYNCOBJ|ATOMIC'] [--summary] [--json] [--all]
```

`--all` also lists the RM, UVM and NVKMS records under generic names.

## 6. Crash capture on the workstation (hard lockups)

The workstation has hung completely (no ping, no input) while the RTX 2080 ran nvidia_rs. Such a hang leaves no
dmesg. The setup below is how the spike captures one: `nv620-spike/arm-crash-capture.sh`, run as root before loading
nvidia_rs. Its settings last until the next reboot.

1. **Panic on lockup:**

   ```sh
   sysctl -w kernel.hardlockup_panic=1 kernel.softlockup_panic=1 kernel.panic=30 kernel.printk="7 4 1 7"
   ```

   A hard or soft lockup now panics the kernel instead of hanging. The machine restarts itself after 30 s.
   `printk` 7 sends every message above debug level to the consoles, netconsole included.
2. **efi_pstore:** the panic's dmesg is written to EFI variables. After the reboot it is in `/sys/fs/pstore/`
   (`dmesg-efi-*`; systemd-pstore moves it to `/var/lib/systemd/pstore/`). Check that `/sys/fs/pstore/` is
   mounted, and empty it now and then, because the EFI variable space is small.
3. **netconsole to a second machine:** kernel messages go out over UDP as they are printed, so the lines just before
   a hang reach the other machine even when nothing reaches the disk:

   ```sh
   modprobe -r netconsole 2>/dev/null || true
   modprobe netconsole netconsole=+6665@<workstation-ip>/<eth-if>,6666@<receiver-ip>/<receiver-mac>
   echo "netconsole armed $(date +%T)" > /dev/kmsg
   ```

   - The leading `+` selects extended (`ncfrag`) messages, which carry sequence numbers.
   - Use the wired interface. netconsole needs a NIC driver with netpoll support, which Wi-Fi and Tailscale's tun
     device do not have.
   - The receiver must be on the same LAN, and its MAC is required: there is no ARP in panic context.

   The receiver here is thinkpad, on the same Ethernet segment. It runs a user unit that stamps each line with the
   receiver's time:

   ```sh
   mkdir -p ~/netconsole
   systemd-run --user --unit netconsole-rx -p Restart=always sh -c \
     'exec socat -u UDP4-RECV:6666,reuseaddr - | while IFS= read -r l; do printf "%s %s\n" "$(date +%F_%T.%N)" "$l"; done >> $HOME/netconsole/workstation.log'
   tail -F ~/netconsole/workstation.log     # on thinkpad
   ```

   After a hang, read the end of `workstation.log` on thinkpad, `/sys/fs/pstore/` on the workstation, and
   `journalctl -b -1`. Record the result in HANDOFF.md before any further hardware work.

kdump is not part of this setup on the workstation. geodd03 has its own hardening (kdump, IPMI watchdog,
panic_on_oops), described in AGENTS.md §2.
