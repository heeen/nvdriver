#!/usr/bin/env python3
"""Field-by-field diff of two GSP-RM boot-input dumps (stock 620.73.04 vs ours, Turing).

Both drivers print the boot inputs to dmesg, one tag per structure:

    <PREFIX> <tag> <byte-offset> <16 hex bytes>     (blob, 16 bytes per line)
    <PREFIX> <tag> = 0x...                          (scalar)

The stock build (stock620-bootdump/bootdump.patch) uses `NVRS-STOCKDUMP`, ours uses
`NVRS-OURDUMP`. This tool reassembles the bytes of each tag in each capture and prints a
field-by-field diff of WPRMETA (GspFwWprMetaV1, 256 B), GSPARGS (GSP_ARGUMENTS_CACHED,
200 B) and LIBOSARGS (LibosMemoryRegionInitArgument[], 32 B each, up to the all-zero
terminator). Field offsets are the x86_64 620.73.04 ones from
nv620-spike/stock620-bootdump/README.md.

Fields that hold addresses (sysmem pointers, physical addresses, FB layout offsets) are
expected to differ between boots and drivers: they are shown and marked `addr`, and do not
count as mismatches. Every other field (sizes, flags, constants) should match; a difference
there is marked `DIFF` and counted in the summary.

A tag printed several times (a second boot in the same log) is taken from its last dump:
a line with byte offset 0 starts a new buffer for that tag.

Usage:
    python3 tools/bootdump_diff.py STOCK_DMESG OUR_DMESG
        [--prefix-stock NVRS-STOCKDUMP] [--prefix-ours NVRS-OURDUMP] [--scalars]

Exit status: 0 after a successful parse (differences are informational), 2 on bad
arguments or an unreadable file.
"""
import argparse
import re
import sys

DEFAULT_PREFIX_STOCK = "NVRS-STOCKDUMP"
DEFAULT_PREFIX_OURS = "NVRS-OURDUMP"

# Field tables: (offset, name, size in bytes, is_addr). A size above 8 prints as hex bytes.
WPRMETA_SIZE = 256
WPRMETA_FIELDS = [
    (0, "magic", 8, False), (8, "revision", 8, False),
    (16, "sysmemAddrOfRadix3Elf", 8, True), (24, "sizeOfRadix3Elf", 8, False),
    (32, "sysmemAddrOfBootloader", 8, True), (40, "sizeOfBootloader", 8, False),
    (48, "bootloaderCodeOffset", 8, False), (56, "bootloaderDataOffset", 8, False),
    (64, "bootloaderManifestOffset", 8, False),
    (72, "sysmemAddrOfSignature", 8, True), (80, "sizeOfSignature", 8, False),
    (88, "gspFwRsvdStart", 8, True), (96, "nonWprHeapOffset", 8, True),
    (104, "nonWprHeapSize", 8, False), (112, "gspFwWprStart", 8, True),
    (120, "gspFwHeapOffset", 8, True), (128, "gspFwHeapSize", 8, False),
    (136, "gspFwOffset", 8, True), (144, "bootBinOffset", 8, True),
    (152, "frtsOffset", 8, True), (160, "frtsSize", 8, False),
    (168, "gspFwWprEnd", 8, True), (176, "fbSize", 8, True),
    (184, "vgaWorkspaceOffset", 8, True), (192, "vgaWorkspaceSize", 8, False),
    (200, "bootCount", 8, False), (208, "reserved1[16]", 16, False),
    (224, "sysmemAddrOfCrashReportQueue", 8, True), (232, "sizeOfCrashReportQueue", 4, False),
    (236, "reserved2", 4, False), (240, "gspFwHeapVfPartitionCount", 1, False),
    (241, "flags", 1, False), (242, "pagingConfig", 2, False), (244, "reserved3", 4, False),
    (248, "verified", 8, False),
]

# GSP_ARGUMENTS_CACHED. The {pa,size} argument pairs are split into two fields. The layouts
# of srInitArguments (16 B) are not named in the README, so it is compared as raw bytes;
# vbiosOverrideArgs and ctxswDumpArgs are assumed to be {pa,size} like their neighbours.
GSPARGS_SIZE = 200
MSGQ_BASE = 16
GSPARGS_FIELDS = [
    (0, "magic", 4, False), (4, "size", 2, False), (6, "reserved[2]", 2, False),
    (8, "flags", 8, False),
    (MSGQ_BASE + 0, "msgq.flags", 8, False),
    (MSGQ_BASE + 8, "msgq.sharedMemPhysAddr", 8, True),
    (MSGQ_BASE + 16, "msgq.cmdQueueOffset", 8, False),
    (MSGQ_BASE + 24, "msgq.statQueueOffset", 8, False),
    (MSGQ_BASE + 32, "msgq.queueElementHdrSize", 4, False),
    (MSGQ_BASE + 36, "msgq.queueElementSizeMin", 4, False),
    (MSGQ_BASE + 40, "msgq.queueElementSizeMax", 4, False),
    (MSGQ_BASE + 44, "msgq.queueHeaderAlign", 4, False),
    (MSGQ_BASE + 48, "msgq.queueElementAlign", 4, False),
    (MSGQ_BASE + 52, "msgq.pageTableEntryCount", 4, False),
    (MSGQ_BASE + 56, "msgq.(pad)", 8, False),
    (80, "srInitArguments", 16, False), (96, "reserved2[4]", 4, False),
    (100, "gpuInstance", 4, False),
    (104, "profilerArgs.pa", 8, True), (112, "profilerArgs.size", 8, False),
    (120, "sysmemHeapArgs.pa", 8, True), (128, "sysmemHeapArgs.size", 8, False),
    (136, "rmStateMonitorBufferArgs.pa", 8, True),
    (144, "rmStateMonitorBufferArgs.size", 8, False),
    (152, "bindataArgs.radix3", 8, True), (160, "bindataArgs.size", 8, False),
    (168, "vbiosOverrideArgs.pa", 8, True), (176, "vbiosOverrideArgs.size", 8, False),
    (184, "ctxswDumpArgs.pa", 8, True), (192, "ctxswDumpArgs.size", 8, False),
]

# LibosMemoryRegionInitArgument, repeated every LIBOS_ENTRY_SIZE bytes.
LIBOS_ENTRY_SIZE = 32
LIBOS_FIELDS = [
    (0, "id8", 8, False), (8, "pa", 8, True), (16, "size", 8, False),
    (24, "kind", 1, False), (25, "loc", 1, False),
]

# <prefix> <tag> <offset> <hex byte tokens>; the prefix may follow a dmesg timestamp.
_SCALAR_TAIL = re.compile(r"^=\s*(0[xX][0-9a-fA-F]+|[0-9]+)\s*$")
_BLOB_TAIL = re.compile(r"^(0[xX][0-9a-fA-F]+|[0-9]+)\s+((?:[0-9a-fA-F]{2}(?:\s+|$))+)\s*$")


class Dump:
    """The blobs and scalars of one capture, keyed by tag."""

    def __init__(self):
        self.blobs = {}    # tag -> {byte index: value}
        self.scalars = {}  # tag -> int

    def blob(self, tag):
        """Return (bytes list with None for missing bytes) of `tag`, or None if absent."""
        data = self.blobs.get(tag)
        if data is None:
            return None
        return [data.get(i) for i in range(max(data) + 1)] if data else []


def parse_dump(lines, prefix):
    """Reassemble the blobs and scalars printed with `prefix` in `lines`."""
    dump = Dump()
    pattern = re.compile(re.escape(prefix) + r"\s+(\S+)\s+(.*?)\s*$")
    for line in lines:
        m = pattern.search(line)
        if not m:
            continue
        tag, tail = m.groups()
        s = _SCALAR_TAIL.match(tail)
        if s:
            dump.scalars[tag] = int(s.group(1), 0)
            continue
        b = _BLOB_TAIL.match(tail)
        if not b:
            continue
        offset = int(b.group(1), 0)
        values = [int(tok, 16) for tok in b.group(2).split()]
        if offset == 0:
            dump.blobs[tag] = {}
        buf = dump.blobs.setdefault(tag, {})
        for i, v in enumerate(values):
            buf[offset + i] = v
    return dump


def field_bytes(blob, base, off, size):
    """Bytes [base+off, base+off+size) of `blob`, or None if any is missing."""
    lo = base + off
    if blob is None or lo + size > len(blob):
        return None
    chunk = blob[lo:lo + size]
    return None if any(v is None for v in chunk) else chunk


def render(chunk):
    """Hex text of a field: little-endian integer for up to 8 bytes, byte string above."""
    if chunk is None:
        return "n/a"
    if len(chunk) <= 8:
        return "0x%0*x" % (2 * len(chunk), int.from_bytes(bytes(chunk), "little"))
    return " ".join("%02x" % v for v in chunk)


def ascii_hint(chunk):
    """The text of an 8-byte id field when it is printable, else ''."""
    if chunk is None:
        return ""
    raw = bytes(chunk).rstrip(b"\0")
    if raw and all(0x20 <= c < 0x7f for c in raw):
        return ' "%s"' % raw.decode("ascii")
    return ""


class Tally:
    """Counts of matches, expected address differences and real mismatches."""

    def __init__(self):
        self.match = self.addr = self.diff = self.missing = 0

    def add(self, other):
        self.match += other.match
        self.addr += other.addr
        self.diff += other.diff
        self.missing += other.missing


def diff_fields(out, fields, stock, ours, tally, base=0, indent="  ", hints=()):
    """Print one line per field of `fields` read from the `stock` and `ours` byte lists."""
    for off, name, size, is_addr in fields:
        a = field_bytes(stock, base, off, size)
        b = field_bytes(ours, base, off, size)
        if a is None or b is None:
            status = "MISSING"
            tally.missing += 1
        elif a == b:
            status = "addr (same)" if is_addr else "match"
            tally.match += 1
        elif is_addr:
            status = "addr (differs, expected)"
            tally.addr += 1
        else:
            status = "DIFF"
            tally.diff += 1
        hint = ""
        if name in hints:
            hint = " [%s | %s ]" % (ascii_hint(a).strip() or "-", ascii_hint(b).strip() or "-")
        out.append("%s+%-4d %-31s stock=%-20s ours=%-20s %s%s"
                   % (indent, base + off, name, render(a), render(b), status, hint))


def section_fixed(out, title, tag, fields, size, stock, ours):
    """Diff a fixed-size structure; returns its Tally."""
    tally = Tally()
    a, b = stock.blob(tag), ours.blob(tag)
    out.append("== %s (%s, %d bytes) ==" % (title, tag, size))
    for who, blob in (("stock", a), ("ours", b)):
        if blob is None:
            out.append("  %s: tag %s not found" % (who, tag))
        elif len(blob) != size or None in blob:
            out.append("  %s: %d bytes reassembled%s (expected %d)"
                       % (who, len(blob), ", with gaps" if None in blob else "", size))
    if a is None and b is None:
        tally.missing += 1
        return tally
    diff_fields(out, fields, a, b, tally)
    return tally


def libos_entries(blob):
    """Split `blob` into 32-byte entries up to (excluding) the all-zero terminator."""
    entries = []
    pos = 0
    while blob is not None and pos + LIBOS_ENTRY_SIZE <= len(blob):
        chunk = blob[pos:pos + LIBOS_ENTRY_SIZE]
        if all(v == 0 for v in chunk):
            break
        entries.append(blob[pos:pos + LIBOS_ENTRY_SIZE])
        pos += LIBOS_ENTRY_SIZE
    return entries


def section_libos(out, stock, ours):
    """Diff LIBOSARGS entry by entry; returns its Tally."""
    tally = Tally()
    out.append("== LibosMemoryRegionInitArgument[] (LIBOSARGS, %d bytes each) ==" % LIBOS_ENTRY_SIZE)
    a, b = stock.blob("LIBOSARGS"), ours.blob("LIBOSARGS")
    for who, blob in (("stock", a), ("ours", b)):
        if blob is None:
            out.append("  %s: tag LIBOSARGS not found" % who)
    if a is None and b is None:
        tally.missing += 1
        return tally
    ea, eb = libos_entries(a), libos_entries(b)
    for who, entries, d in (("stock", ea, stock), ("ours", eb, ours)):
        count = d.scalars.get("LIBOSARGS.count")
        if count is not None and count != len(entries):
            out.append("  %s: LIBOSARGS.count = %d but %d entries reassembled"
                       % (who, count, len(entries)))
    if len(ea) == len(eb):
        out.append("  entry count: %d (match)" % len(ea))
    else:
        out.append("  entry count: stock=%d ours=%d DIFF" % (len(ea), len(eb)))
        tally.diff += 1
    for i in range(max(len(ea), len(eb))):
        out.append("  entry %d:" % i)
        diff_fields(out, LIBOS_FIELDS, ea[i] if i < len(ea) else None,
                    eb[i] if i < len(eb) else None, tally, indent="    ", hints=("id8",))
    return tally


def section_scalars(out, stock, ours):
    """Print every scalar tag of either capture (informational, never counted)."""
    out.append("== scalars (informational) ==")
    for tag in sorted(set(stock.scalars) | set(ours.scalars)):
        a, b = stock.scalars.get(tag), ours.scalars.get(tag)
        status = "n/a" if a is None or b is None else ("same" if a == b else "differs")
        out.append("  %-34s stock=%-20s ours=%-20s %s" % (
            tag, "n/a" if a is None else "0x%x" % a, "n/a" if b is None else "0x%x" % b, status))


def build_report(stock, ours, show_scalars=False):
    """Return (report lines, total Tally) for two parsed dumps."""
    out, total = [], Tally()
    total.add(section_fixed(out, "GspFwWprMetaV1", "WPRMETA", WPRMETA_FIELDS, WPRMETA_SIZE,
                            stock, ours))
    out.append("")
    total.add(section_fixed(out, "GSP_ARGUMENTS_CACHED", "GSPARGS", GSPARGS_FIELDS,
                            GSPARGS_SIZE, stock, ours))
    out.append("")
    total.add(section_libos(out, stock, ours))
    if show_scalars:
        out.append("")
        section_scalars(out, stock, ours)
    out.append("")
    out.append("summary: %d match, %d addr differences (expected), %d DIFF, %d missing"
               % (total.match, total.addr, total.diff, total.missing))
    return out, total


def read_lines(path):
    """The lines of `path`; raises OSError if it cannot be read."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("stock", help="dmesg capture with the stock dump lines")
    ap.add_argument("ours", help="dmesg capture with our dump lines")
    ap.add_argument("--prefix-stock", default=DEFAULT_PREFIX_STOCK)
    ap.add_argument("--prefix-ours", default=DEFAULT_PREFIX_OURS)
    ap.add_argument("--scalars", action="store_true", help="also list the scalar tags")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        stock = parse_dump(read_lines(args.stock), args.prefix_stock)
        ours = parse_dump(read_lines(args.ours), args.prefix_ours)
    except OSError as e:
        print("bootdump_diff: %s" % e, file=sys.stderr)
        return 2
    report, _ = build_report(stock, ours, args.scalars)
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
