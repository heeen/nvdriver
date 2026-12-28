//! NVMe -> VRAM peer-to-peer reads for unprivileged clients.
//!
//! Raw reads are refused until block ownership can be guaranteed through DMA completion.
//!
//! One process serves one connection, which is its stdin (systemd `Accept=yes`, see `systemd/`).
//! To install: the binary to /usr/local/sbin, the units to /etc/systemd/system, `P2P_BROKER_DEVICE=/dev/disk/by-uuid/<uuid>`
//! to /etc/default/p2p-broker, then `systemctl enable --now p2p-broker.socket`.
//! To remove it, or to serve another device: `systemctl disable --now p2p-broker.socket`, stop `p2p-broker@*.service`,
//! then `systemctl start p2p-broker-cleanup.service`: once that succeeds, every file with a marker is cleared. Only
//! then remove or change the files. A power cut while a drive hung can have lost a marker: the journal names each inode
//! that was made immutable; `chattr -i` clears it.
//!
//! Every refusal is a `-errno` reply; the client then reads the file the normal way.

#[cfg(test)]
mod extents;
mod file;
mod ring;
mod socket;
mod stuck;
mod sys;

use std::fs::{File, OpenOptions};
use std::io::{self, Seek, SeekFrom};
use std::os::fd::OwnedFd;
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt};
use std::process::ExitCode;

use file::{Device, LeasedFile};
use ring::Ring;
use socket::{Op, Request};

const BLOCK: u64 = 4096;

/// A failed request: the errno the client gets and the reason for the journal.
#[derive(Debug)]
struct Refusal {
    errno: i32,
    why: String,
}

impl Refusal {
    fn new(errno: i32, why: impl Into<String>) -> Self {
        Self {
            errno,
            why: why.into(),
        }
    }

    /// For `map_err`: names the call that failed.
    fn call(what: &str) -> impl FnOnce(io::Error) -> Self + '_ {
        move |e| Self::new(e.raw_os_error().unwrap_or(sys::EIO), format!("{what}: {e}"))
    }
}

struct Broker {
    device: Device,
    ring: Ring,
    /// Size of the registered dma-buf, which bounds a request. The kernel refuses more than 4 GiB.
    buffer: Option<u64>,
}

impl Broker {
    fn open(path: &str) -> Result<Self, Refusal> {
        let raw = OpenOptions::new()
            .read(true)
            .custom_flags(sys::O_DIRECT)
            .open(path)
            .map_err(Refusal::call(path))?;
        let meta = raw.metadata().map_err(Refusal::call("fstat device"))?;
        if !meta.file_type().is_block_device() {
            return Err(Refusal::new(
                sys::EINVAL,
                format!("{path} is not a block device"),
            ));
        }
        let ring = Ring::new(raw).map_err(Refusal::call("io_uring setup"))?;
        Ok(Self {
            device: Device::new(meta.rdev())?,
            ring,
            buffer: None,
        })
    }

    fn handle(&mut self, request: Request, fd: OwnedFd) -> Result<(), Refusal> {
        match request.op {
            Op::SetBuffer => self.set_buffer(fd),
            Op::Read => self.read(&request, fd),
        }
    }

    fn set_buffer(&mut self, fd: OwnedFd) -> Result<(), Refusal> {
        // The kernel does not check the fd's mode here, and we are about to write to the buffer.
        if sys::access_mode(&fd).map_err(Refusal::call("F_GETFL"))? != sys::O_RDWR {
            return Err(Refusal::new(sys::EACCES, "dma-buf is not open for writing"));
        }
        self.ring
            .register_dmabuf(&fd)
            .map_err(Refusal::call("register dma-buf"))?;
        self.buffer = None;
        let size = File::from(fd)
            .seek(SeekFrom::End(0))
            .map_err(Refusal::call("dma-buf size"))?;
        self.buffer = Some(size);
        Ok(())
    }

    fn read(&mut self, request: &Request, fd: OwnedFd) -> Result<(), Refusal> {
        let buffer = self
            .buffer
            .ok_or_else(|| Refusal::new(sys::EINVAL, "read before a buffer was set"))?;
        let &Request {
            file_off,
            buf_off,
            len,
            ..
        } = request;
        if len == 0 || (file_off | buf_off | len) % BLOCK != 0 {
            return Err(Refusal::new(sys::EINVAL, "range is not 4 KiB aligned"));
        }
        if buf_off.checked_add(len).is_none_or(|end| end > buffer) {
            return Err(Refusal::new(sys::EINVAL, "range is outside the dma-buf"));
        }

        let file = LeasedFile::open(fd, &self.device)?;
        // Bytes past the end of the file in its last block are not the file's data.
        if file_off.checked_add(len).is_none_or(|end| end > file.size) {
            return Err(Refusal::new(
                sys::EINVAL,
                "range is outside the file's whole blocks",
            ));
        }
        stuck::announce(file.file(), self.ring.device()).map_err(Refusal::call("lock device"))?;
        // A delegation can expire or disappear on exit, and setting immutable can fail.
        // Refuse before submission, even if FIEMAP would still show the same blocks.
        let result = refuse_raw_read();
        if let Err(e) = stuck::release(file.file(), self.ring.device()) {
            eprintln!("cannot undo the immutable flag: {e}");
            std::process::exit(1);
        }
        result
    }
}

fn refuse_raw_read() -> Result<(), Refusal> {
    Err(Refusal::new(
        sys::EOPNOTSUPP,
        "cannot guarantee block ownership until raw reads complete",
    ))
}

#[test]
fn refuses_reads_without_a_block_lifetime_guarantee() {
    assert_eq!(refuse_raw_read().unwrap_err().errno, sys::EOPNOTSUPP);
}

fn serve(device: &str) -> Result<(), Refusal> {
    file::check_lease_break_time()?;
    sys::ignore_lease_signal();
    let mut broker = Broker::open(device)?;
    let connection = socket::Connection::from_stdin().map_err(Refusal::call("stdin"))?;
    while let Some(message) = connection.receive().map_err(Refusal::call("recvmsg"))? {
        let result = message.and_then(|(request, fd)| broker.handle(request, fd));
        let status = match result {
            Ok(()) => 0,
            Err(refusal) => {
                eprintln!("refused: {} (errno {})", refusal.why, refusal.errno);
                -refusal.errno
            }
        };
        connection.reply(status).map_err(Refusal::call("send"))?;
    }
    Ok(())
}

/// `--cleanup`: after a broker was killed, and when the socket is started (that is, after a reboot).
fn cleanup(path: &str) -> Result<(), Refusal> {
    let device = File::open(path).map_err(Refusal::call(path))?;
    let dev = device.metadata().map_err(Refusal::call("fstat"))?.rdev();
    match stuck::cleanup(&device, dev).map_err(Refusal::call("cleanup"))? {
        true => Ok(()),
        false => Err(Refusal::new(
            sys::EIO,
            "some files are still immutable or have a marker",
        )),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let result = match args[..] {
        ["--cleanup", device] => cleanup(device),
        [device] => serve(device),
        _ => {
            eprintln!(
                "usage: p2p-broker <block device>   (stdin: a connected SOCK_SEQPACKET socket)"
            );
            eprintln!("       p2p-broker --cleanup <block device>");
            return ExitCode::from(2);
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(refusal) => {
            eprintln!("p2p-broker: {}", refusal.why);
            ExitCode::FAILURE
        }
    }
}
