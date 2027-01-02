use super::*;
extern crate std;
use std::collections::BTreeMap;
use std::vec::Vec;

/// A core with a 1 KiB ring in DMEM at 0x2400.
struct Core {
    regs: BTreeMap<u32, u32>,
    ring: Vec<u64>,
    /// How many words can be read from the start of the ring.
    readable: usize,
}

impl Io for Core {
    fn rd(&mut self, reg: u32) -> u32 {
        self.regs.get(&reg).copied().unwrap_or(0)
    }
    fn wr(&mut self, reg: u32, value: u32) {
        self.regs.insert(reg, value);
    }
    fn word(&mut self, aperture: u32, at: u64) -> Option<u64> {
        assert_eq!(aperture, aperture::DMEM);
        let i = (at - 0x2400) as usize / 8;
        (i < self.readable).then(|| self.ring[i])
    }
}

/// Aperture DMEM, unit 1 KiB, one unit, offset 0x2400.
const L1: u32 = 0x2400 | 1 << 3 | aperture::DMEM;

const fn header(kind: u64, words: u64) -> u64 {
    0xdead | 1 << 16 | (words - 1) << 22 | kind << 32
}

const fn report(implementer: u64, containment: u64, cause: u64, pc: u64) -> [u64; 8] {
    [
        header(0, 7),
        implementer,
        0,
        0,
        0x0502_0001,
        containment << 4 | cause,
        pc,
        0xd,
    ]
}

impl Core {
    fn new(group: u32) -> Self {
        let base = scratch_group(group).unwrap().0;
        Self {
            regs: BTreeMap::from([(WAYFINDER, 0xdead | 1 << 16 | group << 20), (base, L1)]),
            ring: std::vec![0; 128],
            readable: 128,
        }
    }
    /// Writes `words` at the word `at` of the ring, around its end.
    fn put(&mut self, at: usize, words: &[u64]) {
        for (i, w) in words.iter().enumerate() {
            self.ring[(at + i) % 128] = *w;
        }
    }
}

fn pc_of(f: Option<Found>) -> u64 {
    match f {
        Some(Found::Report(r)) => r.pc,
        other => panic!("{other:x?}"),
    }
}

#[test]
fn nothing_is_read_before_the_firmware_signs_the_wayfinder() {
    for l0 in [0, 0x5441_4343, u32::MAX] {
        let mut core = Core::new(2);
        core.regs.insert(WAYFINDER, l0);
        assert_eq!(Reader::default().next(&mut core), None);
    }
}

/// The firmware writes the location of the ring after its signature: 0 is asked again.
#[test]
fn a_ring_whose_place_is_not_written_yet_is_found_later() {
    let mut core = Core::new(2);
    core.regs.insert(0x300, 0);
    let mut r = Reader::default();
    assert_eq!(r.next(&mut core), None);
    core.put(0, &report(LIBOS3, 4, 0, 0x300));
    core.regs.extend([(0x300, L1), (0x308, 64)]);
    assert_eq!(pc_of(r.next(&mut core)), 0x300);
}

/// A ring at the end of the 64-bit address space wraps instead of panicking.
#[test]
fn a_ring_at_the_top_of_the_address_space_does_not_overflow() {
    struct Top;
    impl Io for Top {
        fn rd(&mut self, reg: u32) -> u32 {
            match reg {
                WAYFINDER => 0xdead | 1 << 16 | 2 << 20,
                0x300 => 0xffff_fc00 | 0xf << 6 | 3 << 3 | aperture::DMEM,
                0x304 => u32::MAX,
                0x308 => 0xf_0000,
                _ => 0xe_0000,
            }
        }
        fn wr(&mut self, _: u32, _: u32) {}
        fn word(&mut self, _: u32, at: u64) -> Option<u64> {
            assert!(at < 0x10_0000, "behind the wrap");
            Some(0)
        }
    }
    assert_eq!(Reader::default().next(&mut Top), Some(Found::Skipped(0)));
}

#[test]
fn reports_are_taken_one_by_one_with_their_packets_and_around_the_end() {
    let mut core = Core::new(3);
    // two reports from word 120: the first with a register packet behind it, which wraps
    core.put(120, &report(LIBOS3, 0xf, 2, 0x100));
    core.put(0, &[header(1, 3), 1, 2, 3]);
    core.put(4, &report(LIBOS3, 3, 0, 0x200));
    core.regs.extend([(0x318, 12 * 8), (0x31c, 120 * 8)]);
    let mut r = Reader::default();
    let Some(Found::Report(first)) = r.next(&mut core) else {
        panic!()
    };
    assert_eq!(
        (first.pc, first.data, first.source_id, first.cause()),
        (0x100, 0xd, 0x0502_0001, 2)
    );
    assert!(first.impacts_firmware() && !first.is_watchdog());
    assert_eq!(core.regs[&0x31c], 4 * 8);
    let Some(Found::Report(second)) = r.next(&mut core) else {
        panic!()
    };
    assert_eq!(second.pc, 0x200);
    assert!(!second.impacts_firmware()); // contained in user mode
    assert_eq!((core.regs[&0x31c], r.next(&mut core)), (12 * 8, None));
}

#[test]
fn only_libos3_says_how_far_a_crash_reaches() {
    for (containment, bad) in [
        (0, false),
        (1, true),
        (2, false),
        (3, false),
        (4, true),
        (0xf, true),
    ] {
        let of = |implementer| Report {
            implementer,
            source_id: 0,
            source_cause: containment << 4,
            pc: 0,
            data: 0,
        };
        assert_eq!(of(LIBOS3).impacts_firmware(), bad);
        assert!(!of(0x4c49_424f_5332_2e30).impacts_firmware()); // "LIBOS2.0"
    }
}

/// With the mailboxes as the group, they become put and get, and the firmware is told by the cleared location.
#[test]
fn a_group_of_two_registers_is_handed_back_for_the_pointers() {
    let mut core = Core::new(1);
    let mut r = Reader::default();
    assert_eq!(r.next(&mut core), None);
    assert_eq!(
        (core.regs[&0x40], core.regs[&0x44], core.regs[&WAYFINDER]),
        (0, 0, 0x1_dead)
    );
    core.put(0, &report(LIBOS3, 4, 0, 0x300));
    core.regs.insert(0x40, 64);
    assert_eq!(pc_of(r.next(&mut core)), 0x300);
    assert_eq!(core.regs[&0x44], 64);
}

#[test]
fn a_ring_without_a_report_is_skipped_and_a_bad_one_said_once() {
    let mut core = Core::new(2);
    core.put(0, &[0x1234; 9]);
    core.regs.insert(0x308, 72);
    let mut r = Reader::default();
    assert_eq!(r.next(&mut core), Some(Found::Skipped(0x1234)));
    assert_eq!((core.regs[&0x30c], r.next(&mut core)), (72, None));
    // pointers outside the ring (a GPU off the bus reads all ones)
    core.regs.insert(0x308, u32::MAX);
    assert_eq!(r.next(&mut core), None);

    for (reg, value) in [
        (WAYFINDER, 0x2dead | 2 << 20),
        (WAYFINDER, 0x1dead | 7 << 20),
        (0x300, 0x2402),
    ] {
        let mut core = Core::new(2);
        core.regs.insert(reg, value);
        let mut r = Reader::default();
        assert!(matches!(r.next(&mut core), Some(Found::NoRing(..))));
        assert_eq!(r.next(&mut core), None);
    }
    // a word that cannot be read is no value: not of the header, and not of a field
    for readable in [0, 1, 4, 7] {
        let mut core = Core::new(2);
        core.put(0, &report(LIBOS3, 4, 1, 0x1234));
        (core.readable, _) = (readable, core.regs.insert(0x308, 64));
        let mut r = Reader::default();
        assert!(matches!(r.next(&mut core), Some(Found::NoRing(..))));
        assert_eq!(r.next(&mut core), None);
        assert!(!core.regs.contains_key(&0x30c), "not consumed");
    }
}

/// Whatever the ring and the registers hold, the reader ends and never leaves the ring.
#[test]
fn junk_never_panics_or_loops() {
    let mut x = 0x9e37_79b9_7f4a_7c15u64;
    let mut rnd = || {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        x
    };
    for _ in 0..4000 {
        let mut core = Core::new(2);
        for w in core.ring.iter_mut() {
            *w = if rnd() % 3 == 0 {
                rnd()
            } else {
                header(rnd() % 6, rnd() % 20 + 1)
            };
        }
        core.regs
            .extend([(0x308, rnd() as u32 % 1100), (0x30c, rnd() as u32 % 1100)]);
        let mut r = Reader::default();
        assert!((0..200).any(|_| r.next(&mut core).is_none()));
    }
}

#[test]
fn the_xid_text_is_the_original_drivers_first_line() {
    let text = |r: Report, r615| {
        let mut b = [0u8; 0x100];
        let n = r.text(&mut b, r615);
        std::string::String::from_utf8(b[..n].to_vec()).unwrap()
    };
    let r = Report {
        implementer: LIBOS3,
        source_id: 2 << 32 | 5 << 24 | 3 << 16 | 2 << 8 | 1,
        source_cause: 1 << 4,
        pc: 0x1234,
        data: 5,
    };
    assert_eq!(
        text(r, true),
        "GSP task exception: load access fault (cause:0x5) @ pc:0x1234, partition:1#2, task:5, gfid: 2"
    );
    let panic = Report {
        source_id: 0xff << 24 | 2 << 16,
        source_cause: 0xb << 32 | 2,
        ..r
    };
    assert_eq!(
        text(panic, false),
        "GSP kernel panic: condition failed (11) @ pc:0x1234, aux:0x5, partition:0#0"
    );
    let old = Report {
        implementer: LIBOS2,
        source_cause: 1,
        ..r
    };
    assert_eq!(text(old, false), "GSP task timeout @ pc:0x1234, task:5");
    // every number at its longest, for every cause, panic reason and exception
    for (cause, reason, code) in
        (0..5).flat_map(|c| (0..14).flat_map(move |r| (0..32).map(move |x| (c, r, x))))
    {
        let long = Report {
            implementer: LIBOS3,
            source_id: 0xff << 32 | 0xfe00_ffff,
            source_cause: reason << 32 | cause,
            pc: u64::MAX,
            data: 1 << 63 | code,
        };
        assert!(text(long, true).len() <= TEXT_BYTES);
    }
}
