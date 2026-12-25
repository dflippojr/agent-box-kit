#!/usr/bin/env python3
"""Secret and sensitive-data guard for git repositories. Stdlib only. CI runs it on Python 3.10 (Linux, macOS, Windows) and 3.8 (Linux); other versions and distributions are not verified.

Modes
  --staged        Scan the added lines of the staged diff (default). Exit 1 on findings.
                  This is what the pre-commit hook runs.
  --tree          Scan every git-tracked file in the working tree. Exit 1 on findings.
  --install-hook  Install a git pre-commit hook that runs --staged. Refuses to overwrite a
                  hook this script did not write unless --force is given.

Exit codes: 0 clean, 1 findings, 2 usage or environment error.

Design notes
  * Findings never print the full secret: only the file, line, label and the first four
    characters. The tool must not leak into the transcript it is protecting.
  * The placeholder allowlist is applied to the MATCHED VALUE, never the whole line, so a real
    secret on a line that also says "example" is still caught.
  * Suppress a single line with the marker  secret-guard: allow  (add a reason next to it).
  * Optional repo config `.secret-guard.json`:
      {"extra_patterns": [{"label": "SSN-shaped", "regex": "\\b\\d{3}-\\d{2}-\\d{4}\\b"}],
       "allow_substrings": ["000-00-0000"],
       "ignore_paths": ["tests/fixtures/*"]}
    A value of any other shape, an empty string in a list too, is an error (exit 2).
    A pattern's value is its first group, or the whole match when that group took no part.
  * Both modes read every file as text, whatever its size, its content, its git attributes or
    the user's git config. A line that holds NUL bytes is matched as it is and again as
    UTF-16 and UTF-32 text, where a NUL character ends a string. Lines are counted by LF, as git
    does.
  * Files are read in pieces of 1 MB: memory grows with the number of matches on a line, not
    with its length. On a line longer than that, matches of up to 65,536 characters are covered.
    Running out of memory is an error (exit 2).
  * A tracked path that was not read is named on stderr, and the "clean" line gives their
    number: for --tree a link, a submodule, a missing or unreadable file; for --staged a path
    with a merge conflict. The exit code stays 0, so read that line where it matters.
  * The modes read different copies: --staged what git will commit, --tree the files on disk.
    They differ after an unstaged edit and under a clean/smudge filter. --staged reads added
    lines only; a moved or copied file counts as added in full. Where the user's git config has
    a textconv driver, --staged scans the converted text too, with its line numbers.
  * --dir is the repository root. Given a subfolder, --staged still scans the whole index, with
    paths from the root, and --tree scans that subfolder, with paths from there.
  * Covered are values written out on one line, in text of one width on that line (plain, UTF-16
    or UTF-32), and set apart by a character such as a space, a quote or `=`. In UTF-16 and
    UTF-32 text any character that is not ASCII sets a value apart too, and a name is read with
    its value where all between them is ASCII. Not covered: compressed, encrypted or encoded
    (base64) data, values split over lines, file names, commit messages, a submodule's
    own files, and any shape that no pattern describes.
  * A pre-commit hook is a safety net, not enforcement: `git commit --no-verify` skips it.
    Back it with a CI check (run `--tree`) if the repo matters.
  * The repository is untrusted input. --tree skips a tracked file that is a link, or sits in a
    folder that is one, and a config that is a link is an error (exit 2): a link can point at a
    file outside the repo, and a one-character extra pattern would print it in full. Files are
    opened folder by folder with links refused (POSIX), or opened and then checked for where
    the handle really is (Windows). A platform with neither is refused (exit 2), since a link
    swapped in after a check would otherwise be followed.
"""
import argparse
import bisect
import codecs
import copy
import errno
import fnmatch
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

HOOK_MARKER = "installed by secret_guard.py"
ALLOW_MARKER = "secret-guard: allow"
CONFIG_NAME = ".secret-guard.json"
MAX_FILE_BYTES = 1_000_000  # of the config
PIECE = 1 << 20  # bytes read at a time from a record, however long it is
OVERLAP = 1 << 16  # characters of a piece read again with the next: the longest match to rely on



class Wide:
    """A way to read UTF-16 text (width 2) or UTF-32 text (width 4) from its UTF-8 decoding. A NUL
    character next to the zero bytes of an ASCII one makes at least width NULs in a row. An ASCII
    character has all its zero bytes on one side: after it (little-endian) or before it. With
    zeros given, any other character that is not NUL is a byte of a character that is not ASCII. A
    sign that no pattern takes for a letter, a digit or a space stands in for it, one for one."""
    # What ends a line for splitlines(). These stay, so that all ways agree on the rows.
    ENDS = r"\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029"

    def __init__(self, width, zeros=None):
        self.width, self.after = width, zeros == "after"
        nuls = r"\0{%d}" % (width - 1)
        byte = r"[^\0%s]" % self.ENDS
        self.other = zeros and re.compile(r"(?![\0-\x7f])%s|%s" % (byte, {
            "after": "%s(?!%s)" % (byte, nuls), "before": "(?<!%s)%s" % (nuls, byte)}[zeros]))
        self.end = re.compile(r"\0{%d,}" % width)

    def read(self, text):
        if self.other:
            text = self.other.sub("\ufffd", text)
        return self.end.sub("\n", text).replace("\0", "")


WIDE = [Wide(2), Wide(4), Wide(2, "before"), Wide(2, "after"), Wide(4, "before"), Wide(4, "after")]


class PerRun:
    """The regex start + rest, for a rest that begins with a run of any length. How a try ends
    depends on what follows the run, so it is the same for each start in that run: one try per run
    is enough, and the time for a line grows with its length. finditer() gives what the regex's
    own gives."""
    LONGEST = len("access")  # the part before the hyphen of a start that goes over the run's end

    def __init__(self, start, run, rest):
        self.start, self.run = re.compile(start), re.compile(run)
        self.whole = re.compile(start + rest)

    def finditer(self, text, at=0):
        first = self.start.search(text, at)
        return self.matches(text, first) if first else ()  # most lines have no start at all

    def matches(self, text, first):
        while first:
            m = self.whole.match(text, first.start())
            if m:
                yield m
                at = m.end()
            else:
                run_end = self.run.match(text, first.end()).end()
                at = max(first.start() + 1, run_end - self.LONGEST)
            first = self.start.search(text, at)


# (label, regex). Group 1, if present, is the value to inspect; otherwise the whole match.
PATTERNS = [
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("AWS secret access key", re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*['\"]?(\S{20,})")),
    ("Private key block",
     re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP |DSA )?PRIVATE KEY-----")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{40,})")),
    ("JWT", PerRun(r"\beyJ", r"[A-Za-z0-9_-]*",
                   r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("API key (sk-/pa- prefix)", re.compile(r"\b(?:sk|pa)-[A-Za-z0-9_-]{32,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])")),
    ("Hugging Face token", re.compile(r"\bhf_[0-9A-Za-z]{34}\b")),
    ("npm token", re.compile(r"\bnpm_[0-9A-Za-z]{36}\b")),
    ("Live payment key", re.compile(r"\b[sr]k_live_[0-9A-Za-z]{24,}\b")),
    ("Assigned secret",
     PerRun(r"(?i)(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)", r"\w*",
            r"\w*[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9/+_.\-]{12,})")),
]

# A matched value containing any of these is treated as a placeholder.
PLACEHOLDER_HINTS = [
    "example", "placeholder", "your", "changeme", "change-me", "redacted", "xxxx", "dummy",
    "fake", "notreal", "environ", "getenv", "process.env", "secret_here", "<", "${", "{{",
]


class Finding:
    def __init__(self, path, line, label, value):
        self.path = path
        self.line = line
        self.label = label
        self.value = value

    def render(self):
        return "%s:%s: %s: %s... (%d chars)" % (
            shown(self.path), self.line, shown(self.label), shown(self.value[:4]),
            len(self.value))


def shown(text):
    """text from the repository, safe to print: a line break, an escape sequence or a byte that
    is not UTF-8 in a file name must not shape the output."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii")
                   for c in text)


def die(message):
    """Environment or usage error: exit 2, never 1 (1 means 'findings')."""
    print(message, file=sys.stderr)
    sys.exit(2)


class Refused(Exception):
    """A path in the repo that is not read: a link, under a link, not a plain file, or a config
    that is too large."""


def is_link(st):
    """A symlink, or on Windows any reparse point (a junction too)."""
    attrs = getattr(st, "st_file_attributes", 0)
    return stat.S_ISLNK(st.st_mode) or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
WALK_FDS = bool(NOFOLLOW) and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd


def handle_path(fd):
    """Where open file fd really is, after every link, or None where the platform cannot say.
    Only Windows is asked (GetFinalPathNameByHandleW); elsewhere the descriptor walk is used."""
    if os.name != "nt":
        return None
    import ctypes
    import msvcrt
    buf = ctypes.create_unicode_buffer(32768)  # the longest path Windows has
    n = ctypes.WinDLL("kernel32").GetFinalPathNameByHandleW(
        ctypes.c_void_p(msvcrt.get_osfhandle(fd)), buf, len(buf), 0)
    if not 0 < n < len(buf):
        raise OSError("cannot tell where an open file is")
    unc = buf.value.startswith("\\\\?\\UNC\\")  # \\?\UNC\server\share\...
    return "\\" + buf.value[7:] if unc else buf.value[4:]


def open_inside(root, parts):
    """Open root/parts... for reading, never through a link, even one swapped in after the
    checks. Where the platform allows, walk the folders by descriptor and refuse links at open.
    Otherwise open the path, then ask where the handle really is and refuse it unless that is
    root/parts. Where neither works, refuse to scan at all (exit 2)."""
    flags = os.O_RDONLY | NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    if not WALK_FDS:
        path = os.path.join(str(root), *parts)
        fd = os.open(path, flags)
        try:
            final = handle_path(fd)
            if final is None:
                die("secret_guard: this platform cannot open a file without following links, "
                    "so the repository cannot be read safely; refusing to scan")
            if os.path.normcase(final) != os.path.normcase(path):
                raise Refused("%s is reached through a link" % "/".join(parts))
        except BaseException:
            os.close(fd)
            raise
        return fd
    folder = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
        return os.open(parts[-1], flags, dir_fd=folder)
    finally:
        os.close(folder)


def open_plain(root, rel, limit=None):
    """rel, a `/`-separated path under root, as a file open for reading bytes. Raises Refused if
    rel or a folder on the way to it is a link, or rel is not a plain file (of at most limit
    bytes, if given); OSError if it is missing or unreadable."""
    parts = rel.split("/")
    path = str(root)
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        st = os.lstat(path)
        if is_link(st):
            raise Refused("%s is a link" % "/".join(parts[:i + 1]))
    if not stat.S_ISREG(st.st_mode):
        raise Refused("%s is not a plain file" % rel)
    if limit is not None and st.st_size > limit:
        raise Refused("%s is larger than %d bytes" % (rel, limit))
    f = os.fdopen(open_inside(root, parts), "rb")
    if not os.path.samestat(st, os.fstat(f.fileno())):
        f.close()
        raise Refused("%s changed while it was read" % rel)
    return f


def read_inside(root, rel, limit):
    """The bytes of rel, at most limit of them. Raises as open_plain does."""
    with open_plain(root, rel, limit) as f:
        return f.read(limit)


def is_pattern(p):
    return (isinstance(p, dict) and isinstance(p.get("label"), str)
            and isinstance(p.get("regex"), str))


def is_text(s):
    """Non-empty: every value contains the empty string, so allowing it would allow everything."""
    return isinstance(s, str) and s != ""


# What each config key must be a list of: (check of one item, how the error says it).
CONFIG_SHAPES = {
    "extra_patterns": (is_pattern, "objects with a string `label` and a string `regex`"),
    "allow_substrings": (is_text, "non-empty strings"),
    "ignore_paths": (is_text, "non-empty strings"),
}


def load_config(root):
    cfg = {"extra_patterns": [], "allow_substrings": [], "ignore_paths": []}
    try:
        raw = json.loads(read_inside(root, CONFIG_NAME, MAX_FILE_BYTES).decode("utf-8"))
    except FileNotFoundError:
        return cfg
    except Refused as exc:
        die("secret_guard: refusing to read %s: %s" % (CONFIG_NAME, exc))
    except (OSError, ValueError) as exc:
        die("secret_guard: cannot read %s: %s" % (CONFIG_NAME, exc))
    except RecursionError:
        die("secret_guard: cannot read %s: nested too deeply" % CONFIG_NAME)
    if not isinstance(raw, dict):
        die("secret_guard: %s must be a JSON object" % CONFIG_NAME)
    for key, (item_ok, items) in CONFIG_SHAPES.items():
        cfg[key] = raw.get(key, [])
        if not isinstance(cfg[key], list) or not all(item_ok(i) for i in cfg[key]):
            die("secret_guard: `%s` in %s must be a list of %s" % (key, CONFIG_NAME, items))
    try:
        cfg["extra_patterns"] = [(p["label"], re.compile(p["regex"]))
                                 for p in cfg["extra_patterns"]]
    except Exception as exc:  # re.compile also raises OverflowError, RecursionError, ...
        die("secret_guard: bad extra_patterns in %s: %s" % (CONFIG_NAME, shown(str(exc))))
    return cfg


def looks_like_placeholder(value, cfg):
    low = value.lower()
    if any(h in low for h in PLACEHOLDER_HINTS):
        return True
    return any(s.lower() in low for s in cfg["allow_substrings"])


def is_plausible_assigned_secret(value):
    """Reduce noise: an identifier like `token = some_function_name` has no digit."""
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def value_of(label, m, cfg):
    """The value that match m of a pattern found, or None if it is no finding."""
    value = m.group(1) if m.groups() else None
    if value is None:  # no group, or one that took no part, as in (a)|(k)
        value = m.group(0)
    if label == "Assigned secret" and not is_plausible_assigned_secret(value):
        return None
    return None if looks_like_placeholder(value, cfg) else value


def scan_line(text, cfg):
    """Yield (label, value) for each finding on one line."""
    if ALLOW_MARKER in text:
        return
    for label, rx in PATTERNS + cfg["extra_patterns"]:
        for m in rx.finditer(text):
            value = value_of(label, m, cfg)
            if value is not None:
                yield label, value


def scan_lines(text, cfg):
    return [hit for line in text.splitlines() for hit in scan_line(line, cfg)]


def places(text, start, end):
    """How many characters of text[start:end] are neither NUL nor LF. A place in a record is
    counted this way, since it is then the same in every Reading of the record."""
    return end - start - text.count("\0", start, end) - text.count("\n", start, end)


class Reading:
    """One way to read a record that comes in pieces, with the findings scan_line() would have on
    each of its lines. wide is None for the text as it is, or one of WIDE. Only the part of a line
    that a match can still reach is kept."""

    def __init__(self, cfg):
        self.cfg, self.wide, self.held = cfg, None, ""
        self.patterns = PATTERNS + cfg["extra_patterns"]
        self.place = 0  # of the first character of self.line in the record
        self.hits = [[] for _ in self.patterns]  # (start, end, label, value, row) by pattern
        self.row = 0  # of the line in the record; a string that ends at a NUL stays on its row
        self.allowed = set()  # rows with an allow marker
        self.start_line()

    def going_on(self, wide):
        """This reading so far, to go on as wide text from the first NUL. The text before it is
        what a way without zeros reads there. For one with zeros it is no ASCII character, but for
        the last one, which the NUL may belong to."""
        other = copy.copy(self)
        other.wide, other.allowed = wide, set(self.allowed)
        other.hits = [list(hits) for hits in self.hits]
        other.search_from = list(self.search_from)
        if wide.other:
            if wide.after:
                other.held, other.line = self.line[-1:], self.line[:-1]
            other.line = wide.read(other.line)
            other.search_from = [0] * len(self.patterns)
            other.hits = [[] for _ in self.patterns]
        return other

    def start_line(self):
        self.line = ""
        self.search_from = [0] * len(self.patterns)

    def feed(self, text, last):
        if self.wide:
            text = self.held + text
            if not last:
                # NUL bytes at the end may go on in the next piece, and say what the character
                # before them is. More than width of them say no more.
                body = text.rstrip("\0")
                body = body[:-1] if self.wide.after else body
                self.held = text[len(body):len(body) + self.wide.width + 1]
                text = body
            text = self.wide.read(text)
        for part in text.splitlines(True):
            self.line += part
            text = part.splitlines()[0]
            if text != part:
                self.end_line()
                self.row += part != text + "\n"  # an LF is the end of a string, or of the record
            elif len(self.line) > 2 * OVERLAP:
                self.scan_so_far()

    def scan_so_far(self):
        """Take the matches that start before the last OVERLAP characters, and forget the text
        before them but for OVERLAP characters, which a pattern may look back at."""
        stop = len(self.line) - OVERLAP
        self.match(self.line, stop)
        cut = stop - OVERLAP
        self.place += places(self.line, 0, cut)
        self.line = self.line[cut:]
        self.search_from = [max(at, stop) - cut for at in self.search_from]

    def end_line(self):
        if self.line:
            text = self.line.splitlines()[0]
            self.match(text, len(text) + 1)
            self.place += places(self.line, 0, len(self.line))
        self.start_line()

    def match(self, text, stop):
        if ALLOW_MARKER in text:
            self.allowed.add(self.row)
        for n, (label, rx) in enumerate(self.patterns):
            at, place = 0, self.place
            for m in rx.finditer(text, self.search_from[n]):
                if m.start() >= stop:
                    break
                self.search_from[n] = m.end()
                value = value_of(label, m, self.cfg)
                if value is not None:
                    place += places(text, at, m.start())
                    at = m.start()
                    end = place + places(text, at, m.end())
                    self.hits[n].append((place, end, label, value, self.row))


def merge(readings):
    """The (label, value) findings of all readings of a record. A finding of a later reading that
    shares characters with one of an earlier reading, by the same pattern, is the same finding.
    An allow marker that any reading saw counts for its row in all of them."""
    allowed = set().union(*(reading.allowed for reading in readings))
    merged = []
    for by_pattern in zip(*(reading.hits for reading in readings)):
        kept = []  # sorted, and no two share a character
        for hits in by_pattern:
            starts = [hit[0] for hit in kept]
            new = []
            for hit in hits:
                if hit[4] in allowed:
                    continue
                i = bisect.bisect_right(starts, hit[0])
                before = i > 0 and kept[i - 1][1] > hit[0]
                after = i < len(kept) and kept[i][0] < hit[1]
                if not before and not after:
                    new.append(hit)
            kept = sorted(kept + new)
        merged += kept
    return [hit[2:4] for hit in sorted(merged)]


def scan_record(raw, stream, cfg):
    """The (label, value) findings in one LF-ended record of a file. raw is its first piece, as
    bytes, and the rest is read from stream, at most PIECE bytes at a time. The text is split on
    CR, U+2028 and the rest too, so that a pattern's `$` matches before each of them."""
    more = b"" if raw.endswith(b"\n") else stream.readline(PIECE)
    if not more:
        text = raw.decode("utf-8", "replace")
        found = scan_lines(text, cfg)
        # Most records with NUL bytes hold nothing in any reading. That is quick to see here.
        if "\0" not in text or not (found or any(
                scan_lines(read, cfg) for read in {wide.read(text) for wide in WIDE})):
            return found
    readings = [Reading(cfg)]
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    while raw:
        text = decoder.decode(raw, final=not more)
        if len(readings) == 1 and "\0" in text:
            readings += [readings[0].going_on(wide) for wide in WIDE]
        for reading in readings:
            reading.feed(text, last=not more)
        raw, more = more, b"" if more.endswith(b"\n") or not more else stream.readline(PIECE)
    for reading in readings:
        reading.end_line()
    return merge(readings) if any(map(any, (r.hits for r in readings))) else []


def skip_record(raw, stream):
    """Read on to the end of the record that starts with raw."""
    while raw and not raw.endswith(b"\n"):
        raw = stream.readline(PIECE)


def first_pieces(stream):
    """The first piece of each LF-ended record. The caller reads the rest of a long one."""
    return iter(lambda: stream.readline(PIECE), b"")


def path_ignored(path, cfg):
    return any(fnmatch.fnmatch(path, pat) for pat in cfg["ignore_paths"])


def file_name(raw):
    """A path git printed, as this platform's file functions take it. Any bytes are accepted:
    on Windows os.fsdecode() raises for a name that is not UTF-8."""
    return raw.decode("utf-8", "surrogateescape") if os.name == "nt" else os.fsdecode(raw)


def git_command(root, *args):
    return ["git", "--no-replace-objects", "-C", str(root), "-c", "core.quotepath=off"] + list(args)


def no_git(exc):
    """git could not be started: exit 2, unless memory ran out, which main() says."""
    if exc.errno == errno.ENOMEM:
        raise exc
    die("secret_guard: cannot run git: %s" % (exc.strerror or exc))


def git(root, *args):
    try:
        return subprocess.run(git_command(root, *args), capture_output=True)
    except OSError as exc:
        no_git(exc)


C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f",
             b"r": b"\r"}


def header_path(raw):
    """The path in a "+++ " line of a diff, or None for /dev/null. git ends a name that holds a
    space with a tab, and quotes one that holds a quote, a backslash or a control character."""
    name = raw[4:].rstrip(b"\n")
    if name.endswith(b"\t"):
        name = name[:-1]
    if name.startswith(b'"'):
        name = re.sub(rb"\\([0-7]{3}|.)",
                      lambda m: bytes([int(m.group(1), 8)]) if len(m.group(1)) == 3
                      else C_ESCAPES.get(m.group(1), m.group(1)), name[1:-1])
    return None if name == b"/dev/null" else file_name(name[len(b"b/"):])


def scan_diff(stream, cfg):
    """(findings, unread) from a diff, given as a stream of bytes."""
    # File headers run from "diff --git" to the first "@@". Only read "+++ " there: an added
    # line whose text starts with "++ " is content, not a header. The records end at LF only, as
    # git's do: a CR or U+2028 inside added text is content, and could otherwise forge a header.
    findings, unread, path, lineno, in_header = [], [], None, 0, False
    for raw in first_pieces(stream):
        in_hunk = path is not None and not in_header
        if in_hunk and raw.startswith(b"+"):
            findings += [Finding(path, lineno, *hit) for hit in scan_record(raw[1:], stream, cfg)]
            lineno += 1
            continue
        skip_record(raw, stream)
        if raw.startswith(b"diff --git "):
            path, in_header = None, True
        elif raw.startswith(b"* Unmerged path "):
            path = None
            name = file_name(raw[len(b"* Unmerged path "):].rstrip(b"\n"))
            if not path_ignored(name, cfg):
                unread.append((name, "it has a merge conflict"))
        elif in_header and raw.startswith(b"+++ "):
            path = header_path(raw)
            if path is not None and path_ignored(path, cfg):
                path = None
        elif raw.startswith(b"@@"):
            in_header = False
            m = re.search(rb"\+(\d+)", raw)
            lineno = int(m.group(1)) if m else 0
        elif in_hunk and raw[:1] not in (b"-", b"\\"):
            lineno += 1
    return findings, unread


def scan_staged_as(root, cfg, *how):
    # Fixed here, whatever the user's git config or a .gitattributes file says: the prefixes and
    # the folder that paths start from, which the parsing relies on, and that a moved file is
    # shown with its lines.
    # The output is read as it comes, so a large diff is never held in memory whole. What git has
    # to say goes to stderr.
    command = git_command(root, "-c", "diff.relative=false", "diff", "--cached", "--unified=0",
                          "--no-color", "--no-ext-diff", "--no-renames",
                          "--src-prefix=a/", "--dst-prefix=b/", *how)
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE)
    except OSError as exc:
        no_git(exc)
    with proc:
        findings, unread = scan_diff(proc.stdout, cfg)
    if proc.returncode != 0:
        die("secret_guard: git diff failed (exit %d)" % proc.returncode)
    return findings, unread


def scan_staged(root, cfg):
    # Every file as it is: not as "binary", not converted.
    findings, unread = scan_staged_as(root, cfg, "--text", "--no-textconv")
    if git(root, "config", "--get-regexp", r"^diff\..*\.textconv$").returncode == 0:
        # And what the user's converters make of it: the text of a compressed document, say.
        seen = {(f.path, f.label, f.value) for f in findings}
        converted, _ = scan_staged_as(root, cfg, "--textconv")
        findings += [f for f in converted if (f.path, f.label, f.value) not in seen]
    return findings, unread


def scan_tree(root, cfg):
    proc = git(root, "ls-files", "-z")
    if proc.returncode != 0:
        die("secret_guard: git ls-files failed: %s"
            % proc.stderr.decode("utf-8", "replace").strip())
    findings, unread = [], []
    for name in map(file_name, proc.stdout.split(b"\0")):
        if not name or path_ignored(name, cfg):
            continue
        try:
            with open_plain(root, name) as f:
                for lineno, raw in enumerate(first_pieces(f), start=1):
                    findings += [Finding(name, lineno, *hit) for hit in scan_record(raw, f, cfg)]
        except Refused as exc:
            unread.append((name, str(exc)))
        except OSError as exc:
            if exc.errno == errno.ENOMEM:
                raise
            unread.append((name, exc.strerror or "cannot be read"))
    return findings, unread


def install_hook(root, force):
    proc = git(root, "rev-parse", "--git-path", "hooks")
    if proc.returncode != 0:
        print("secret_guard: %s is not a git repository" % root, file=sys.stderr)
        return 2
    hooks = Path(proc.stdout.decode().strip())
    if not hooks.is_absolute():
        hooks = Path(root) / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-commit"
    if hook.exists() and HOOK_MARKER not in hook.read_text(encoding="utf-8", errors="replace") \
            and not force:
        print("secret_guard: %s already exists and was not written by this script; "
              "use --force to replace it" % hook, file=sys.stderr)
        return 2
    script = Path(__file__).resolve().as_posix()
    if "'" in script:
        print("secret_guard: script path contains a single quote; move it", file=sys.stderr)
        return 2
    body = (
        "#!/bin/sh\n"
        "# %s. Blocks commits that add secret-shaped content.\n"
        "PY=\n"
        "for c in python3 python py; do\n"
        "  if \"$c\" -c 'import sys' >/dev/null 2>&1; then PY=$c; break; fi\n"
        "done\n"
        "if [ -z \"$PY\" ]; then\n"
        "  echo 'secret_guard: no working python found; commit blocked' >&2\n"
        "  exit 1\n"
        "fi\n"
        "exec \"$PY\" '%s' --staged\n" % (HOOK_MARKER, script)
    )
    hook.write_bytes(body.encode("utf-8"))
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    print("secret_guard: installed %s" % hook)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="scan the staged diff (default)")
    mode.add_argument("--tree", action="store_true", help="scan all tracked files")
    mode.add_argument("--install-hook", action="store_true", help="install the pre-commit hook")
    ap.add_argument("--dir", default=".", help="repository root (default: current directory)")
    ap.add_argument("--force", action="store_true", help="with --install-hook: replace a foreign hook")
    args = ap.parse_args(argv)
    root = Path(args.dir).resolve()

    if args.install_hook:
        return install_hook(root, args.force)

    code = None
    try:
        code = scan_and_report(root, args.tree)
    except MemoryError:
        pass
    except OSError as exc:
        if exc.errno != errno.ENOMEM:
            raise
    if code is None:  # said here, when the memory that the scan held is free again
        die("secret_guard: out of memory; the scan did not finish")
    return code


def scan_and_report(root, tree):
    cfg = load_config(root)
    for stream in (sys.stdout, sys.stderr):  # a name the console cannot show is no error
        stream.reconfigure(errors="backslashreplace")
    findings, unread = scan_tree(root, cfg) if tree else scan_staged(root, cfg)
    for name, why in unread:
        print("secret_guard: not scanned: %s: %s" % (shown(name), shown(why)), file=sys.stderr)
    if not findings:
        print("secret_guard: clean" + (", but %d tracked path(s) not scanned, named on stderr"
                                       % len(unread) if unread else ""))
        return 0
    for f in findings:
        print(f.render())
    print("secret_guard: %d potential secret(s) found. Remove them, use an environment "
          "variable or placeholder, or mark a false positive with '%s <reason>'. "
          "Do not bypass with --no-verify." % (len(findings), ALLOW_MARKER), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
