//! The io_uring that reads the block device into the client's dma-buf (Linux 7.4 `IO_REGBUF_TYPE_DMABUF`).

use std::fs::File;
use std::io;
use std::os::fd::OwnedFd;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;

use crate::extents::Segment;
use crate::sys::{self, Cqe, Mapping, Sqe};
use crate::Refusal;

/// Reads in flight, for small ones: 32 x 4 KiB gave 180,000 to 246,000 reads/s on a Samsung 970 EVO Plus.
const DEPTH: u32 = 32;

/// Bytes in flight, for large ones: 8 x 4 MiB reached the drive's limit on a Samsung 970 EVO Plus (3.2 GB/s). More would
/// only take longer to finish when a writer wants the file.
const MAX_BYTES: u64 = 32 << 20;

/// How long one wait for the drive lasts.
const POLL: Duration = Duration::from_secs(1);

pub(crate) struct Ring {
    fd: OwnedFd,
    device: File,
    params: sys::UringParams,
    sq: Mapping,
    cq: Mapping,
    sqes: Mapping,
}

impl Ring {
    pub(crate) fn new(device: File) -> io::Result<Self> {
        let mut params = sys::UringParams::default();
        let fd = sys::uring_setup(DEPTH, &mut params)?;
        let sq = Mapping::new(
            &fd,
            sys::IORING_OFF_SQ_RING,
            params.sq_off.array as usize + params.sq_entries as usize * size_of::<u32>(),
        )?;
        let cq = Mapping::new(
            &fd,
            sys::IORING_OFF_CQ_RING,
            params.cq_off.cqes as usize + params.cq_entries as usize * size_of::<Cqe>(),
        )?;
        let sqes = Mapping::new(
            &fd,
            sys::IORING_OFF_SQES,
            params.sq_entries as usize * size_of::<Sqe>(),
        )?;
        sys::uring_register_empty_buffer(&fd)?;
        Ok(Self {
            fd,
            device,
            params,
            sq,
            cq,
            sqes,
        })
    }

    /// Makes `dmabuf` the read target, replacing the previous one.
    pub(crate) fn register_dmabuf(&self, dmabuf: &OwnedFd) -> io::Result<()> {
        sys::uring_register_dmabuf(&self.fd, dmabuf, &self.device)
    }

    pub(crate) fn device(&self) -> &File {
        &self.device
    }

    fn sq_u32(&self, offset: u32) -> &AtomicU32 {
        self.sq.atomic(offset as usize)
    }

    fn cq_u32(&self, offset: u32) -> &AtomicU32 {
        self.cq.atomic(offset as usize)
    }

    fn push(&self, segment: &Segment) {
        let tail = self.sq_u32(self.params.sq_off.tail);
        let position = tail.load(Ordering::Relaxed);
        let index = position & (self.params.sq_entries - 1);
        // A dma-buf buffer starts at address 0. The tag is the length to expect back.
        let sqe = Sqe::read_fixed(
            &self.device,
            segment.dev_off,
            segment.buf_off,
            segment.len,
            u64::from(segment.len),
        );
        self.sqes.write(index as usize * size_of::<Sqe>(), sqe);
        self.sq_u32(self.params.sq_off.array + index * size_of::<u32>() as u32)
            .store(index, Ordering::Relaxed);
        tail.store(position.wrapping_add(1), Ordering::Release);
    }

    fn pop(&self) -> Option<Cqe> {
        let head = self.cq_u32(self.params.cq_off.head);
        let position = head.load(Ordering::Relaxed);
        if position == self.cq_u32(self.params.cq_off.tail).load(Ordering::Acquire) {
            return None;
        }
        let index = position & (self.params.cq_entries - 1);
        let cqe = self
            .cq
            .read(self.params.cq_off.cqes as usize + index as usize * size_of::<Cqe>());
        head.store(position.wrapping_add(1), Ordering::Release);
        Some(cqe)
    }

    /// Takes back the last `count` entries, which the kernel has not seen: it reads the queue only in
    /// `io_uring_enter`.
    fn unpush(&self, count: u32) {
        let tail = self.sq_u32(self.params.sq_off.tail);
        tail.store(
            tail.load(Ordering::Relaxed).wrapping_sub(count),
            Ordering::Release,
        );
    }

    /// Reads all `segments`, up to `DEPTH` and `MAX_BYTES` at a time, as long as `may_read` holds before each
    /// submission. On an error it starts no more and still waits for those in flight, however long that takes: until
    /// then the caller has to keep the file's blocks where they are.
    pub(crate) fn read_all(
        &self,
        segments: &[Segment],
        may_read: impl Fn() -> bool,
    ) -> Result<(), Refusal> {
        let mut todo = segments.iter().peekable();
        let mut result = Ok(());
        let mut in_flight = 0;
        let mut bytes = 0;
        let mut unsubmitted = 0;
        loop {
            while result.is_ok()
                && let Some(segment) = todo.next_if(|s| has_room(in_flight, bytes, s.len))
            {
                bytes += u64::from(segment.len);
                self.push(segment);
                in_flight += 1;
                unsubmitted += 1;
            }
            // Right before the kernel takes them, also those that a transient error left over. A broken lease lasts
            // `MIN_LEASE_BREAK_SECONDS` more, far longer than the step from here to the submission.
            if unsubmitted > 0 && (result.is_err() || !may_read()) {
                self.unpush(unsubmitted); // `bytes` stays too high, but nothing more is started
                in_flight -= unsubmitted;
                unsubmitted = 0;
                result = result.and(Err(Refusal::new(sys::EAGAIN, "a writer wants the file")));
            }
            if in_flight == 0 {
                return result;
            }
            // Not for each of many small reads: a wakeup and a look at the lease cost CPU time.
            let completions = if result.is_ok() && todo.peek().is_some() {
                in_flight.div_ceil(4)
            } else {
                in_flight
            };
            match sys::uring_enter(&self.fd, unsubmitted, completions, POLL) {
                Ok(submitted) => unsubmitted -= submitted,
                Err(e) if sys::is_transient(&e) => {}
                // Reads may be in flight with nobody to wait for them. Exiting tears the ring down.
                Err(e) => panic!("io_uring_enter: {e}"),
            }
            while let Some(cqe) = self.pop() {
                in_flight -= 1;
                bytes -= cqe.user_data;
                if result.is_ok() && u64::try_from(cqe.res) != Ok(cqe.user_data) {
                    let errno = if cqe.res < 0 { -cqe.res } else { sys::EIO };
                    result = Err(Refusal::new(errno, format!("device read: res {}", cqe.res)));
                }
            }
        }
    }
}

/// Whether a read of `len` may join `in_flight` others of `bytes` together. One alone always may.
fn has_room(in_flight: u32, bytes: u64, len: u32) -> bool {
    in_flight == 0 || in_flight < DEPTH && bytes + u64::from(len) <= MAX_BYTES
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::fd::AsRawFd;

    #[test]
    fn at_most_32_reads_and_32_mib_are_in_flight() {
        const MIB: u32 = 1 << 20;
        assert!(has_room(31, 31 * 4096, 4096) && !has_room(32, 32 * 4096, 4096));
        assert!(has_room(7, 28 << 20, 4 * MIB) && !has_room(8, 32 << 20, 4096));
        assert!(!has_room(1, 29 << 20, 4 * MIB) && has_room(0, 0, 64 * MIB));
    }

    /// Needs no dma-buf: reads into the empty buffer slot fail, which exercises the ring and the error path.
    #[test]
    fn failed_reads_are_reported_after_all_have_completed() {
        let ring = match Ring::new(File::open("/proc/self/exe").unwrap()) {
            Ok(ring) => ring,
            // io_uring may be switched off (containers, kernel.io_uring_disabled)
            Err(e) if matches!(e.raw_os_error(), Some(sys::EPERM | sys::ENOSYS)) => return,
            Err(e) => panic!("{e}"),
        };
        let segments = [Segment {
            buf_off: 0,
            dev_off: 0,
            len: 4096,
        }; 3 * DEPTH as usize];
        for _ in 0..3 {
            assert_eq!(
                ring.read_all(&segments, || true).unwrap_err().errno,
                sys::EFAULT
            );
        }
        assert_eq!(
            ring.read_all(&segments, || false).unwrap_err().errno,
            sys::EAGAIN
        );
        assert!(ring.pop().is_none());
        // Nothing of the refused batch is left in the queue.
        assert_eq!(
            sys::uring_enter(&ring.fd, DEPTH, 1, Duration::from_millis(1)).unwrap(),
            0
        );
    }

    /// Reads segments of these lengths from a file, checks each one's last block, and returns how often `read_all`
    /// looked at the lease: once per submission. On ext4 each round of reads is over at once (4 looks in both tests);
    /// on a tmpfs they finish later, some at a time (up to 10).
    fn looks_while_reading(name: &str, lens: &[u32]) -> Option<usize> {
        let name = format!("p2p-broker-{}-{name}", std::process::id());
        let path = std::env::temp_dir().join(name);
        std::fs::write(&path, b"").unwrap();
        let writer = File::options().write(true).open(&path).unwrap();
        let ring = Ring::new(File::open(&path).unwrap());
        std::fs::remove_file(&path).unwrap();
        let ring = match ring {
            Ok(ring) => ring,
            Err(e) if matches!(e.raw_os_error(), Some(sys::EPERM | sys::ENOSYS)) => return None,
            Err(e) => panic!("{e}"),
        };
        let size = lens.iter().map(|&len| len as usize).sum();
        let buffer = Box::leak(vec![0u8; size].into_boxed_slice());
        let address = buffer.as_mut_ptr().expose_provenance() as u64;
        // SAFETY: the test reserves this writable allocation for the kernel for the process lifetime.
        unsafe { sys::uring_register_memory(&ring.fd, buffer) }.unwrap();
        let mut segments = Vec::new();
        let mut end = 0;
        for (i, &len) in lens.iter().enumerate() {
            segments.push(Segment {
                buf_off: address + end,
                dev_off: end,
                len,
            });
            end += u64::from(len);
            let mark = [i as u8 + 1; 4096];
            std::os::unix::fs::FileExt::write_all_at(&writer, &mark, end - 4096).unwrap();
        }
        let looks = std::cell::Cell::new(0);
        let may_read = || {
            looks.set(looks.get() + 1);
            true
        };
        ring.read_all(&segments, may_read).unwrap();
        let mut end = 0;
        for (i, &len) in lens.iter().enumerate() {
            end += len as usize;
            // SAFETY: inside `buffer`, which the kernel has written behind the compiler's back.
            let last = unsafe { buffer.as_ptr().add(end - 1).read_volatile() };
            assert_eq!(last, i as u8 + 1, "segment {i}");
        }
        Some(looks.get())
    }

    #[test]
    fn large_reads_keep_to_the_byte_limit_and_none_is_lost() {
        let mut lens = [4 << 20; 26];
        lens[9] = 4096;
        lens[25] = 4096;
        // 96 MiB: at least 4 rounds. One read at a time after the first 32 MiB would be 18 rounds.
        if let Some(looks) = looks_while_reading("large", &lens) {
            assert!((4..=15).contains(&looks), "{looks}");
        }
    }

    #[test]
    fn small_reads_keep_to_the_depth_and_none_is_lost() {
        if let Some(looks) = looks_while_reading("small", &[4096; 100]) {
            assert!((4..=15).contains(&looks), "{looks}");
        }
    }

    /// A pipe stands in for a drive that hangs.
    #[test]
    fn waits_for_stuck_reads_after_the_lease_is_gone() {
        let (reader, mut writer) = std::io::pipe().unwrap();
        let ring = match Ring::new(File::from(OwnedFd::from(reader))) {
            Ok(ring) => ring,
            Err(e) if matches!(e.raw_os_error(), Some(sys::EPERM | sys::ENOSYS)) => return,
            Err(e) => panic!("{e}"),
        };
        let buffer = Box::leak(Box::new([0u8; 4096]));
        let address = buffer.as_mut_ptr().expose_provenance() as u64;
        // SAFETY: the test reserves this writable allocation for the kernel for the
        // process lifetime, including unwinding with a read still outstanding.
        unsafe { sys::uring_register_memory(&ring.fd, buffer) }.unwrap();
        let segment = Segment {
            buf_off: address,
            dev_off: 0,
            len: 4096,
        };
        let answered = std::sync::atomic::AtomicBool::new(false);
        let asked = std::cell::Cell::new(0);
        std::thread::scope(|scope| {
            scope.spawn(|| {
                std::thread::sleep(POLL + POLL / 2);
                answered.store(true, Ordering::SeqCst);
                std::io::Write::write_all(&mut writer, &[1; 4096 * DEPTH as usize]).unwrap();
            });
            // The first `DEPTH` go out together, then the lease is gone.
            let result = ring.read_all(&[segment; DEPTH as usize + 1], || {
                asked.set(asked.get() + 1);
                asked.get() == 1
            });
            assert!(
                answered.load(Ordering::SeqCst),
                "returned with reads in flight"
            );
            assert!(result.is_err());
        });
        assert!(ring.pop().is_none());
    }

    /// What `immutable` relies on to know that a dead broker's reads are over.
    #[test]
    fn a_read_in_flight_keeps_the_lock_on_the_device() {
        let (reader, mut writer) = std::io::pipe().unwrap();
        let device = File::from(OwnedFd::from(reader));
        let observer = File::open(format!("/proc/self/fd/{}", device.as_raw_fd())).unwrap();
        let mut ring = match Ring::new(device) {
            Ok(ring) => ring,
            Err(e) if matches!(e.raw_os_error(), Some(sys::EPERM | sys::ENOSYS)) => return,
            Err(e) => panic!("{e}"),
        };
        let buffer = Box::leak(Box::new([0u8; 4096]));
        let address = buffer.as_mut_ptr().expose_provenance() as u64;
        // SAFETY: the test reserves this writable allocation for the kernel for the
        // process lifetime, including unwinding with a read still outstanding.
        unsafe { sys::uring_register_memory(&ring.fd, buffer) }.unwrap();
        sys::lock_byte(&ring.device, 7).unwrap();
        ring.push(&Segment {
            buf_off: address,
            dev_off: 0,
            len: 4096,
        });
        assert_eq!(
            sys::uring_enter(&ring.fd, 1, 1, Duration::from_millis(50)).unwrap(),
            1
        );
        ring.device = File::open("/dev/null").unwrap(); // closes the only fd of the device
        assert!(ring.pop().is_none());
        assert!(sys::byte_is_locked(&observer, 7).unwrap());

        std::io::Write::write_all(&mut writer, &[1; 4096]).unwrap();
        while ring.pop().is_none() {
            let _ = sys::uring_enter(&ring.fd, 0, 1, Duration::from_millis(50));
        }
        let _ = sys::uring_enter(&ring.fd, 0, 1, Duration::from_millis(50));
        assert!(!sys::byte_is_locked(&observer, 7).unwrap());
    }
}
