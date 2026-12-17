#!/usr/bin/env python3
"""Fail when an error path in the C shims completes without being reported.

Heuristic, C-aware enough: comments, strings and preprocessor lines are blanked,
brace blocks are tracked.  Rules:
  R1  a statement returning or assigning -ETIMEDOUT, or a branch that tests a
      wait_event*_timeout / wait_for_completion*_timeout / dma_fence_wait_timeout /
      schedule_timeout* / read(x)_poll_timeout* result for expiry, has no reporting
      call in its block (nested child blocks excluded; a braceless if/while body is
      its own block), unless the wait is wrapped by NV_RS_WAIT_TIMEOUT.
  R2  (void) cast of an RM status helper (`*_status`, `kms_rm_*`, `nv_rs_rmapi_*`,
      `*_rm_control`, `*_rm_free*`).
  R3  a function whose whole body is `(void)x(...);` (a status-discarding wrapper).
  R4  (warning; fatal with --strict) a Rust `nv_rs_*` FFI export returning i32 that hands
      back an error status not routed through `ffi_status(`: a literal negative errno, a
      named errno constant (`EINVAL`, `-EIO`, `nvkms::EINVAL`), or a Result's error passed
      through unchanged (`Err(e) => e`, `map_or_else(|e| e, ..)`, `unwrap_or_else(|e| e)`).
A comment `silent-ok: <reason>` on the finding's line or the line before suppresses
one finding.  Usage: check_silent_errors.py [--strict] [--baseline F] [--write-baseline F] [paths...]
"""
import argparse
import bisect
import collections
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C_GLOBS = ("kernel-open/nvidia/*.c", "kernel-open/nvidia-modeset/*.c", "kernel-open/nvidia-drm/*.c")
RS_GLOBS = ("src/nvidia/kernel/**/*.rs",)
EXCLUDE = {"kernel-open/nvidia/nv_rs_trace.c"}  # the reporting implementation itself
FATAL = {"R1", "R2", "R3"}

REPORT_RE = re.compile(
    r"\b(?:NV_RS_FAIL|NV_RS_CHECK|NV_RS_WAIT_TIMEOUT|kms_fail|nv_rs_trace_fail|"
    r"pr_(?:warn|err|info)\w*|dev_(?:warn|err)\w*|drm_(?:warn|err|WARN)\w*|WARN\w*)\s*\(")
WAIT_RE = re.compile(
    r"\b(?:wait_event\w*_timeout|wait_for_completion\w*_timeout|dma_fence_wait_timeout|"
    r"schedule_timeout\w*|readx?_poll_timeout\w*)\s*\(")
VOID_CALL_RE = re.compile(r"\(\s*void\s*\)\s*([A-Za-z_]\w*)\s*\(")
STATUS_NAME_RE = re.compile(r"(?:\w*_status|kms_rm_\w*|nv_rs_rmapi_\w*|\w*_rm_control|\w*_rm_free\w*)")
SILENT_OK_RE = re.compile(r"silent-ok:(.*?)(?:\*/|$)")


class ParseError(Exception):
    pass


def blank(text, start, end):
    return text[:start] + "".join(c if c == "\n" else " " for c in text[start:end]) + text[end:]


def strip_c(src):
    """Blank comments, string/char literals and preprocessor directives, keeping offsets.

    Of each #if/#elif/#else group only the first branch is kept as code, so the
    braces stay balanced.
    shortcut: #elif/#else branches are never scanned (today they hold only stubs and
    (void)param casts), scan each branch separately if real error paths land there.
    """
    code = _strip_c_lexical(src)
    out, stack = [], []  # stack: True when that group already chose a branch
    lines = code.split("\n")
    k = 0
    while k < len(lines):
        line = lines[k]
        d = re.match(r"\s*#\s*(\w*)", line)
        if d:
            group = [line]
            while group[-1].endswith("\\") and k + 1 < len(lines):
                k += 1
                group.append(lines[k])
            word = d.group(1)
            if word.startswith("if"):
                stack.append(False)
            elif word in ("elif", "else") and stack:
                stack[-1] = True
            elif word == "endif" and stack:
                stack.pop()
            out.extend(" " * len(g) for g in group)
        elif any(stack):
            out.append(" " * len(line))
        else:
            out.append(line)
        k += 1
    return "\n".join(out)


def _strip_c_lexical(src):
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            j = src.find("\n", i)
            a, j = i, (n if j < 0 else j)
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            a, j = i, (n if j < 0 else j + 2)
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            a, j = i + 1, min(j, n)  # keep the quotes, blank the contents
        else:
            i += 1
            continue
        for k in range(a, j):
            if out[k] != "\n":
                out[k] = " "
        i = j + 1 if c in "\"'" and a == i + 1 else j
    return "".join(out)


RAW_STR_RE = re.compile(r'b?r(#*)"')
CHAR_RE = re.compile(r"'(?:\\[^']{1,10}|[^\\'\n])'")


def strip_rust(src):
    """Blank Rust comments, strings and char literals (lifetimes stay)."""
    out = list(src)
    i, n = 0, len(src)

    def wipe(a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            wipe(i, j)
            i = j
        elif src.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif src.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            wipe(i, j)
            i = j
        else:
            m = RAW_STR_RE.match(src, i) if src[i] in "br" else None
            if m and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
                end = src.find('"' + m.group(1), m.end())
                end = n if end < 0 else end
                wipe(m.end(), end)
                i = end + 1 + len(m.group(1))
            elif src[i] == '"':
                j = i + 1
                while j < n and src[j] != '"':
                    j += 2 if src[j] == "\\" else 1
                wipe(i + 1, min(j, n))
                i = j + 1
            else:
                m = CHAR_RE.match(src, i) if src[i] == "'" else None
                if m:
                    wipe(i + 1, m.end() - 1)
                    i = m.end()
                else:
                    i += 1
    return "".join(out)


def match_pairs(code, open_ch, close_ch):
    """Return ({open: close}, {close: open}) or raise ParseError when unbalanced."""
    fwd, back, stack = {}, {}, []
    for i, c in enumerate(code):
        if c == open_ch:
            stack.append(i)
        elif c == close_ch:
            if not stack:
                raise ParseError(f"unbalanced '{close_ch}' at offset {i}")
            o = stack.pop()
            fwd[o], back[i] = i, o
    if stack:
        raise ParseError(f"unclosed '{open_ch}' at offset {stack[-1]}")
    return fwd, back


class CFile:
    def __init__(self, src):
        self.src = src
        self.code = strip_c(src)
        self.braces, _ = match_pairs(self.code, "{", "}")
        self.parens, self.paren_back = match_pairs(self.code, "(", ")")
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", src)]
        opens = self.opens = sorted(self.braces)
        self.parent, stack = {}, []
        for o in opens:
            while stack and self.braces[stack[-1]] < o:
                stack.pop()
            self.parent[o] = stack[-1] if stack else None
            stack.append(o)
        self.children = collections.defaultdict(list)
        for o, p in self.parent.items():
            self.children[p].append(o)

    def line(self, pos):
        lo, hi = 0, len(self.line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def block_of(self, pos):
        k = bisect.bisect_left(self.opens, pos) - 1
        o = self.opens[k] if k >= 0 else None
        while o is not None and self.braces[o] < pos:
            o = self.parent[o]
        return o

    def enclosing_parens(self, pos):
        """Unclosed '(' before pos, innermost first, up to the enclosing brace."""
        found, i = [], pos - 1
        while i >= 0 and self.code[i] not in "{}":
            if self.code[i] == ")":
                i = self.paren_back[i]
            elif self.code[i] == "(":
                found.append(i)
            i -= 1
        return found

    def block_text(self, o):
        """Contents of the block opened at o with its child blocks blanked."""
        text = self.code[o + 1:self.braces[o]]
        for ch in self.children[o]:
            text = blank(text, ch - o - 1, self.braces[ch] - o)
        return text

    def top_block(self, pos):
        o = self.block_of(pos)
        while o is not None and self.parent[o] is not None:
            o = self.parent[o]
        return o

    def stmt_start(self, pos):
        depth = 0
        i = pos - 1
        while i >= 0:
            c = self.code[i]
            if c == ")":
                depth += 1
            elif c == "(":
                depth -= 1
            elif depth <= 0 and c in ";{}":
                return i + 1
            i -= 1
        return 0

    def stmt_end(self, pos):
        depth = 0
        for i in range(pos, len(self.code)):
            c = self.code[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif depth <= 0 and c in ";}":
                return i + 1
        return len(self.code)

    def region(self, pos):
        """Text a report for the statement at pos must appear in."""
        s = self.stmt_start(pos)
        if re.match(r"\s*(?:if|while|for|else|do)\b", self.code[s:pos]):
            return self.code[s:self.stmt_end(pos)]  # braceless body: its own block
        o = self.block_of(pos)
        return self.block_text(o) if o is not None else self.code[s:self.stmt_end(pos)]

    def branch_end(self, cond_open):
        body = re.compile(r"\s*").match(self.code, self.parens[cond_open] + 1).end()
        return self.braces[body] if self.code[body:body + 1] == "{" else self.stmt_end(body)

    def branch_region(self, cond_open):
        """Condition plus the body controlled by the if/while whose '(' is at cond_open."""
        close = self.parens[cond_open]
        m = re.compile(r"\s*").match(self.code, close + 1)
        body = m.end()
        if self.code[body:body + 1] == "{":
            return self.code[cond_open:close + 1] + self.block_text(body)
        return self.code[cond_open:self.stmt_end(body)]

    def controlling_paren(self, pos):
        """'(' of the if/while whose condition contains pos, else None."""
        for o in self.enclosing_parens(pos):
            if re.search(r"\b(?:if|while)\s*$", self.code[max(0, o - 16):o]):
                return o
        return None

    def inside_call(self, pos, name):
        return any(re.search(r"\b" + name + r"\s*$", self.code[max(0, o - 64):o])
                   for o in self.enclosing_parens(pos))


EXPIRY = r"(?:!\s*{x}\b(?!\s*[-.\[(])|\b{x}\s*(?:==|<=)\s*0\b|\b0\s*(?:==|>=)\s*{x}\b)"


def scan_c(path, src):
    f = CFile(src)
    code = f.code
    findings = []  # (line, rule, message)

    timeout_sites = []
    for m in re.finditer(r"-\s*ETIMEDOUT\b", code):
        before = code[max(0, m.start() - 64):m.start()].rstrip()
        if re.search(r"\breturn$", before):
            what = "returns -ETIMEDOUT"
        elif before.endswith("=") and not re.search(r"[=!<>]=$", before):
            what = "assigns -ETIMEDOUT"
        else:
            continue
        if not REPORT_RE.search(f.region(m.start())):
            timeout_sites.append((m.start(), (f.line(m.start()), "R1", f"{what} without a report in its block")))
    branches = []  # (start, end) of reported expiry branches; a -ETIMEDOUT inside is the same site

    for m in WAIT_RE.finditer(code):
        name_end = code.index("(", m.start())
        call_end = f.parens[name_end] + 1
        if f.inside_call(m.start(), "NV_RS_WAIT_TIMEOUT"):
            continue
        cond = f.controlling_paren(m.start())
        if cond is not None:
            text = blank(code, m.start(), call_end)[cond + 1:f.parens[cond]]
            text = text[:m.start() - cond - 1] + "X" + text[m.start() - cond:]
            if re.search(EXPIRY.format(x="X"), text) and not REPORT_RE.search(f.branch_region(cond)):
                branches.append((cond, f.branch_end(cond)))
                findings.append((f.line(cond), "R1",
                                 f"{m.group(0).rstrip('( ')} expiry branch without a report"))
            continue
        a = re.search(r"\b([A-Za-z_]\w*)\s*=\s*$", code[f.stmt_start(m.start()):m.start()])
        if not a:
            continue
        var = a.group(1)
        top = f.top_block(m.start())
        limit = f.braces[top] if top is not None else len(code)
        for c in re.compile(r"\b(?:if|while)\s*\(").finditer(code, f.stmt_end(call_end), limit):
            o = c.end() - 1
            text = code[o + 1:f.parens[o]]
            if not re.search(r"\b" + re.escape(var) + r"\b", text):
                continue
            if re.search(EXPIRY.format(x=re.escape(var)), text) and not REPORT_RE.search(f.branch_region(o)):
                branches.append((o, f.branch_end(o)))
                findings.append((f.line(c.start()), "R1",
                                 f"'{var}' from {m.group(0).rstrip('( ')} tested for expiry without a report"))
            break

    findings += [fd for pos, fd in timeout_sites if not any(a < pos < b for a, b in branches)]

    wrapper_bodies = []
    for o in sorted(f.braces):
        if f.parent[o] is not None:
            continue
        before = code[:o].rstrip()
        if not before.endswith(")"):
            continue
        po = f.paren_back[len(before) - 1]
        nm = re.search(r"([A-Za-z_]\w*)\s*$", code[max(0, po - 256):po])
        if not nm or nm.group(1) in ("if", "while", "for", "switch"):
            continue
        body = code[o + 1:f.braces[o]]
        w = re.fullmatch(r"\s*\(\s*void\s*\)\s*([A-Za-z_]\w*)\s*\([^;{}]*\)\s*;\s*", body)
        if w:
            wrapper_bodies.append((o, f.braces[o]))
            findings.append((f.line(max(0, po - 256) + nm.start(1)), "R3",
                             f"{nm.group(1)}() only discards the status of {w.group(1)}()"))

    for m in VOID_CALL_RE.finditer(code):
        if not STATUS_NAME_RE.fullmatch(m.group(1)):
            continue
        if any(o < m.start() < c for o, c in wrapper_bodies):
            continue  # reported once, as R3 at the wrapper
        findings.append((f.line(m.start()), "R2", f"status of {m.group(1)}() dropped by (void) cast"))
    return findings


EXPORT_RE = re.compile(
    r"#\[(?:unsafe\()?no_mangle\)?\]\s*(?:#\[[^\]]*\]\s*)*pub\s+(?:unsafe\s+)?extern\s+\"[^\"]*\"\s+fn\s+"
    r"(nv_rs_\w+)\s*\(")
NEG_LITERAL_RE = re.compile(r"(?:\breturn\s+|=>\s*|\{\s*|^\s*)-\s*\d+\b(?!\s*[-+*/%.])", re.M)
NAMED_ERRNO_RE = re.compile(
    r"(?:\breturn\s+|=>\s*|\{\s*|^\s*)-?\s*(?:\w+::)*E[A-Z][A-Z0-9]+\b(?!\s*[-+*/%.(\[{]|\s*::)", re.M)
ERR_PASS_RE = re.compile(
    r"\bErr\s*\(\s*(\w+)\s*\)\s*=>\s*(?:\{\s*)?(?:return\s+)?\1\b(?!\s*[-+*/%.(\[]|\s*::)"
    r"|\b(?:map_or_else|unwrap_or_else)\s*\(\s*\|\s*(\w+)\s*\|\s*\2\s*[,)]")


def scan_rust(path, src):
    code = strip_rust(src)
    braces, _ = match_pairs(code, "{", "}")
    parens, _ = match_pairs(code, "(", ")")
    lines = src.split("\n")
    findings = []
    for m in EXPORT_RE.finditer(code):
        tail = re.compile(r"\s*->\s*i32\s*\{").match(code, parens[m.end() - 1] + 1)
        if not tail:
            continue
        body_open = tail.end() - 1
        for rx, what in ((NEG_LITERAL_RE, "a literal errno"), (NAMED_ERRNO_RE, "a named errno"),
                         (ERR_PASS_RE, "a Result's error")):
            for n in rx.finditer(code, body_open + 1, braces[body_open]):
                ln = code.count("\n", 0, n.end()) + 1
                if "ffi_status(" not in lines[ln - 1]:
                    findings.append((ln, "R4", f"{m.group(1)} returns {what} not through ffi_status()"))
    return findings


def silent_ok_lines(src):
    ok = collections.Counter()
    for i, line in enumerate(src.split("\n"), 1):
        m = SILENT_OK_RE.search(line)
        if m and m.group(1).strip():
            ok[i] += 1
    return ok


def default_paths():
    paths = []
    for g in C_GLOBS + RS_GLOBS:
        for p in sorted(glob.glob(os.path.join(ROOT, g), recursive=True)):
            rel = os.path.relpath(p, ROOT)
            if not rel.endswith(".mod.c") and rel not in EXCLUDE:
                paths.append(p)
    return paths


def display(path):
    rel = os.path.relpath(os.path.abspath(path), ROOT)
    return path if rel.startswith("..") else rel


def normalize(text):
    return " ".join(text.split())


def scan(paths):
    """Return [(file, line, rule, message, text)] after silent-ok suppression."""
    out = []
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        try:
            found = scan_rust(path, src) if path.endswith(".rs") else scan_c(path, src)
        except ParseError as e:
            raise ParseError(f"{display(path)}: cannot parse: {e}") from None
        ok = silent_ok_lines(src)
        lines = src.split("\n")
        for ln, rule, msg in sorted(found):
            hit = next((k for k in (ln, ln - 1) if ok[k] > 0), None)
            if hit is not None:
                ok[hit] -= 1
                continue
            out.append((display(path), ln, rule, msg, normalize(lines[ln - 1])))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="*", help="files to scan (default: the C shims and Rust FFI exports)")
    ap.add_argument("--strict", action="store_true", help="make R4 fatal")
    ap.add_argument("--baseline", help="accept findings listed in this JSON file")
    ap.add_argument("--write-baseline", help="write the current findings to this JSON file and exit 0")
    args = ap.parse_args(argv)

    try:
        findings = scan(args.paths or default_paths())
    except ParseError as e:
        print(e, file=sys.stderr)
        return 2

    if args.write_baseline:
        with open(args.write_baseline, "w", encoding="utf-8") as fh:
            json.dump([{"file": f, "rule": r, "text": t} for f, _, r, _, t in findings], fh, indent=1)
            fh.write("\n")
        print(f"wrote {len(findings)} findings to {args.write_baseline}")
        return 0

    accepted = collections.Counter()
    if args.baseline:
        with open(args.baseline, encoding="utf-8") as fh:
            accepted.update((e["file"], e["rule"], e["text"]) for e in json.load(fh))
    fatal_rules = FATAL | ({"R4"} if args.strict else set())
    counts, baselined = collections.Counter(), 0
    for f, ln, rule, msg, text in findings:
        if accepted[(f, rule, text)] > 0:
            accepted[(f, rule, text)] -= 1
            baselined += 1
            continue
        counts[rule] += 1
        level = "" if rule in fatal_rules else " (warning)"
        print(f"{f}:{ln}: {rule}{level} {msg}")
    fatal = sum(n for r, n in counts.items() if r in fatal_rules)
    summary = ", ".join(f"{r}={counts[r]}" for r in ("R1", "R2", "R3", "R4"))
    extra = f", {baselined} baselined, {sum(accepted.values())} stale baseline entries" if args.baseline else ""
    print(f"silent errors: {summary}; {fatal} fatal{extra}")
    return 1 if fatal else 0


if __name__ == "__main__":
    sys.exit(main())
