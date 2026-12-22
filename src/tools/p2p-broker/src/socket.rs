//! The client protocol: a packet is an operation and up to `MAX_RANGES` ranges, all 64-bit words, with one fd. The answer
//! is one `i32` (0 or `-errno`).
//! `tools/p2p_broker_client.h` is the other end.

use std::io;
use std::os::fd::{AsFd, OwnedFd};

use crate::{sys, Refusal};

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Request {
    /// The fd is the dma-buf that later reads go to.
    SetBuffer,
    /// The fd is a file; read all these ranges of it (at least one).
    Read(Vec<Range>),
}

/// `[file_off, file_off + len)` of the file, to `buf_off` in the dma-buf.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Range {
    pub(crate) file_off: u64,
    pub(crate) buf_off: u64,
    pub(crate) len: u64,
}

/// `P2P_BROKER_MAX_RANGES` in the C header.
const MAX_RANGES: usize = 256;
const MAX_REQUEST: usize = 8 + MAX_RANGES * size_of::<Range>();

impl Request {
    fn parse(bytes: &[u8]) -> Option<Self> {
        let (words, []) = bytes.as_chunks::<8>() else {
            return None;
        };
        let (&op, ranges) = words.split_first()?;
        let (ranges, []) = ranges.as_chunks::<3>() else {
            return None;
        };
        match (u64::from_ne_bytes(op), ranges) {
            (1, [_]) => Some(Self::SetBuffer),
            (2, [_, ..]) => Some(Self::Read(
                ranges
                    .iter()
                    .map(|range| {
                        let [file_off, buf_off, len] = range.map(u64::from_ne_bytes);
                        Range {
                            file_off,
                            buf_off,
                            len,
                        }
                    })
                    .collect(),
            )),
            _ => None,
        }
    }
}

pub(crate) struct Connection(OwnedFd);

impl Connection {
    pub(crate) fn from_stdin() -> io::Result<Self> {
        io::stdin().as_fd().try_clone_to_owned().map(Self)
    }

    pub(crate) fn peer_uid(&self) -> io::Result<u32> {
        sys::peer_uid(&self.0)
    }

    /// The next request, or `None` when the client has hung up. The inner error is a malformed packet.
    pub(crate) fn receive(&self) -> io::Result<Option<Result<(Request, OwnedFd), Refusal>>> {
        // One byte more than the largest request, so a longer packet does not look like one.
        let mut bytes = [0; MAX_REQUEST + 1];
        let (n, fds) = sys::receive_with_fds(&self.0, &mut bytes)?;
        if n == 0 {
            return Ok(None);
        }
        let request = bytes.get(..n).and_then(Request::parse);
        Ok(Some(match (request, <[OwnedFd; 1]>::try_from(fds)) {
            (Some(request), Ok([fd])) => Ok((request, fd)),
            _ => Err(Refusal::new(sys::EINVAL, "malformed request")),
        }))
    }

    pub(crate) fn reply(&self, status: i32) -> io::Result<()> {
        sys::send(&self.0, &status.to_ne_bytes())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;
    use std::os::unix::fs::MetadataExt;

    fn packet(words: &[u64]) -> Vec<u8> {
        words.iter().flat_map(|w| w.to_ne_bytes()).collect()
    }

    #[test]
    fn receives_a_request_with_its_fd() {
        let (client, server) = sys::seqpacket_pair().unwrap();
        let server = Connection(server);
        let file = File::open("/proc/self/exe").unwrap();
        sys::send_with_fds(&client, &packet(&[2, 4096, 8192, 12288]), &[&file]).unwrap();
        let (request, fd) = server.receive().unwrap().unwrap().unwrap();
        assert_eq!(
            request,
            Request::Read(vec![Range {
                file_off: 4096,
                buf_off: 8192,
                len: 12288
            }])
        );
        assert_eq!(
            File::from(fd).metadata().unwrap().ino(),
            file.metadata().unwrap().ino()
        );
        drop(client);
        assert!(server.receive().unwrap().is_none());
    }

    #[test]
    fn receives_up_to_the_largest_number_of_ranges() {
        let (client, server) = sys::seqpacket_pair().unwrap();
        let server = Connection(server);
        let file = File::open("/proc/self/exe").unwrap();
        let words: Vec<u64> = [2].into_iter().chain(0..3 * MAX_RANGES as u64).collect();
        sys::send_with_fds(&client, &packet(&words), &[&file]).unwrap();
        let (request, _) = server.receive().unwrap().unwrap().unwrap();
        let Request::Read(ranges) = request else {
            panic!("{request:?}");
        };
        assert_eq!(ranges.len(), MAX_RANGES);
        assert_eq!(
            ranges[MAX_RANGES - 1],
            Range {
                file_off: 765,
                buf_off: 766,
                len: 767
            }
        );
        let more: Vec<u64> = words.iter().copied().chain([0; 3]).collect();
        sys::send_with_fds(&client, &packet(&more), &[&file]).unwrap();
        assert!(server.receive().unwrap().unwrap().is_err());
    }

    #[test]
    fn refuses_malformed_packets_and_goes_on() {
        let (client, server) = sys::seqpacket_pair().unwrap();
        let server = Connection(server);
        let file = File::open("/proc/self/exe").unwrap();
        let good = packet(&[1, 0, 0, 0]);
        let long: Vec<u8> = good.iter().copied().chain([0]).collect();
        let many = [&file; 5];
        for (bytes, fds) in [
            (&good, &many[..0]),
            (&good, &many[..2]),
            (&good, &many[..5]),
            (&long, &many[..1]),
            (&vec![1], &many[..1]),
            (&packet(&[3, 0, 0, 0]), &many[..1]),
            (&packet(&[2]), &many[..1]),
            (&packet(&[2, 0, 0, 0, 0]), &many[..1]),
            (&packet(&[1, 0, 0, 0, 0, 0, 0]), &many[..1]),
        ] {
            sys::send_with_fds(&client, bytes, fds).unwrap();
            assert!(server.receive().unwrap().unwrap().is_err());
        }
        sys::send_with_fds(&client, &good, &many[..1]).unwrap();
        assert!(server.receive().unwrap().unwrap().is_ok());
    }
}
