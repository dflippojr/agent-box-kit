"""Markdown sections, read one way for every box script (issue #36). Stdlib only; Python 3.8+.
Not a script: box/lib's issue_shape.py and scorecard.py, queue-fill's hunt.py and refine.py,
box-audit's collect.py and orchestrate's handoff_check.py import it.

A heading is `#` to `######` after at most three spaces, outside fenced code. A fence is read
only at column 0, as CommonMark reads it there: three or more backticks (with no backtick after
them) or tildes, closed by a run of the same character at least as long with nothing but spaces
or tabs after it. A line that looks like a fence but is not one read exactly (indented, in a list
item or quote, with non-ASCII whitespace, or with a backtick after its opening run) is reported
by lines() and opens nothing, so a fenced example of a heading is never read as the section.

lines(body) yields (start, line number, line, fenced, problem) per line. headings(body) lists the
headings with their sections. section(text, heading, level) is the text under the first `level`
heading named `heading` (case-insensitive), or None. unread(text, end) lists the lines before
`end` that may render otherwise than they are read here: odd fences and HTML blocks.
code_lines(body) says of each line whether it is in a code block, also in a list item or a quote,
and without_spans(line) empties the code spans of a line: a host links no issue from code.
"""
import bisect
import re

# Only the marker: headings() strips the closing `#`s in Python. A lazy `(.*?)[ \t#]*$` here
# rescanned the rest of the line for each character it took.
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]")

# Anything that looks like a fence: a run of three after whitespace, list or quote markers.
FENCE_LIKE = re.compile(r"^[\s>]*(?:(?:[-*+]|\d{1,9}[.)])\s[\s>]*)*(?:`{3}|~{3})")
# An HTML block's first line. A comment that closes on its own line, such as a tool's marker,
# hides nothing: CommonMark ends that HTML block on the same line.
HTML = re.compile(r"^ {0,3}<(?:!--|[!?]|/?[A-Za-z][A-Za-z0-9-]*(?:[ \t/>]|$))")
# One line and its ending, in a single linear pass: text then an optional ending, or a bare ending.
LINE = re.compile(r"[^\r\n]+(?:\r\n|\r|\n)?|\r\n|\r|\n")
ONE_LINE_COMMENT = re.compile(r"^ {0,3}<!--(?:(?!-->).)*-->[ \t]*$")


def fence_line(line):
    """(run, rest) for a fence line the lint reads: at column 0, three or more backticks (with
    no backtick after them) or tildes; else None. A closer has only ASCII spaces or tabs after
    its run. Scanned without a regex: a lookahead after a backtick run read as backtracking."""
    for mark in "`~":
        run = len(line) - len(line.lstrip(mark))
        if run >= 3:
            rest = line[run:]
            return None if mark == "`" and "`" in rest else (line[:run], rest)
    return None


def raw_lines(body):
    """body's lines with their endings. A line ends only at LF, CR or CRLF, as on a host, not at
    the other separators str.splitlines() knows."""
    return LINE.findall(body)


def lines(body):
    """(start, line number, line, fenced, problem) for each line. `fenced`: the line opens,
    closes or sits in a fence. `problem`: why a line that looks like a fence is not one the lint
    reads exactly; such a line leaves the fence as it was."""
    fence, pos = None, 0
    for n, raw in enumerate(raw_lines(body), 1):
        line, problem = raw.rstrip("\r\n"), None
        f = fence_line(line)
        if FENCE_LIKE.match(line):
            if any(c.isspace() and c not in " \t" for c in line):
                problem = "non-ASCII whitespace on a code fence line; use plain spaces"
            elif not line.startswith(("`", "~")):
                problem = "a code fence in a list item, a quote or indented; start it at column 0"
            elif fence is None and not f:
                problem = "a code fence with a backtick after its opening run"
        fenced = fence is not None
        if problem is None and f:
            if fence is None:
                fence, fenced = f[0], True
            # CommonMark: the closing fence repeats the opening character at least as many
            # times and has nothing but spaces or tabs after it.
            elif f[0][0] == fence[0] and len(f[0]) >= len(fence) and not f[1].strip(" \t"):
                fence = None
        yield pos, n, line, fenced, problem
        pos += len(raw)


COMMENT = re.compile(r"<!--.*?-->")
LONG_COMMENT = re.compile(r"\0<!--.*?-->", re.S)
TAG = re.compile(r"~~~|<[A-Za-z/!?]")
MARKERS = " \t>-*+.)0123456789"  # what a line in a list item or a quote may start with
MASK = "\0!--"
HIDES = ("the `<!--` on line %d counts as a comment that hides everything after it; close it on "
         "the same line, or remove it")


def beside_code(line):
    """A line without its code spans, or None when a run of backticks is left over or follows a
    backslash. A span runs up to the next run as long."""
    runs, out, at, i = [m.span() for m in re.finditer("`+", line)], "", 0, 0
    while i < len(runs):
        start, end = runs[i]
        close = next((k for k in range(i + 1, len(runs))
                      if runs[k][1] - runs[k][0] == end - start), None)
        if close is None or line[start - 1:start] == "\\":
            return None
        out += line[at:start]
        at, i = runs[close][1], close + 1
    return out + line[at:]


def certain_code(line):
    """Whether every `<!--` in a line outside fences is in a code span: nothing beside the spans
    is a backtick, a fence or the start of a tag, and beside a `<!--` no span holds a `|`, which
    may end a table cell."""
    rest = beside_code(line)
    return not (rest is None or TAG.search(rest)
                or "<!--" in line and rest.count("|") != line.count("|"))


def is_comment(line):
    """Whether the line is one comment and nothing else."""
    text = line.strip(" \t")
    return text.startswith("<!--") and text.find("-->", 4) == len(text) - 3


def odd_start(line, fenced, comment):
    """Whether a block that lines() does not know may start here: at a fence in a list item, a
    quote or a comment, indented, or with whitespace other than spaces and tabs; or at HTML other
    than a comment, outside a fence."""
    start = re.sub(r"[^\S \t]", " ", line).lstrip(MARKERS)  # so it differs from such a line
    if start.startswith(("```", "~~~")):
        return comment or start != line
    start = line.lstrip(MARKERS)
    return not (fenced or comment or start.startswith("<!--")) and bool(HTML.match(start))


def marked(body):
    """body with MASK for each `<!--` that a host surely shows as code, and a NUL before each one
    that surely starts a comment over several lines: at column 0, outside a fence. The reading
    stops at the first line that is not read exactly or is an odd_start(); what follows it is left
    as it is. Code spans are read up to the first line that is not a comment or certain_code()."""
    raw, comment, spans = raw_lines(body), False, True
    for n, (_, _, line, fenced, problem) in enumerate(lines(body)):
        if problem or odd_start(line, fenced, comment):
            break
        if comment:
            comment = "-->" not in line
            spans = spans and not line.partition("-->")[2].strip(" \t")
        elif fenced:
            raw[n] = raw[n].replace("<!--", MASK)
        elif line.startswith("<!--") and "-->" not in line:
            raw[n], comment = "\0" + raw[n], True
        elif not is_comment(line):
            spans = spans and certain_code(line)
            if spans:
                raw[n] = raw[n].replace("<!--", MASK)
    return "".join(raw)


def left_open(line):
    """Where the first `<!--` is that the line does not close, or -1."""
    at = line.find("<!--")
    while at >= 0:
        end = line.find("-->", at + 4)
        if end < 0:
            break
        at = line.find("<!--", end + 3)
    return at


def without_comments(body):
    """(body without HTML comments, the number of the line whose `<!--` hides everything after it,
    or None). A `<!--` that its line does not close hides the rest, unless marked() is sure that
    it is code or that a later `-->` closes it. The lines keep their numbers. A NUL in the body
    becomes U+FFFD, as on a host: marked() has its own use for it."""
    body = body.replace("\0", "\ufffd")
    text = LONG_COMMENT.sub(lambda m: re.sub(r"[^\r\n]+", "", m.group()), marked(body))
    read, hidden = raw_lines(text.replace("\0<!--", "<!--")), None
    for n, line in enumerate(read):
        at = left_open(line)
        if at >= 0:
            read[n:], hidden = [line[:at]], n + 1
            break
    return COMMENT.sub("", "".join(read)).replace(MASK, "<!--"), hidden


LIST_MARK = re.compile(r"(?:[-*+]|\d{1,9}[.)])(?= |$)")
BREAK = re.compile(r"(?:(?:- *){3,}|(?:\* *){3,}|(?:_ *){3,})$")
NESTED = 99  # list items in one another, or quotes, that are read, so that a long line is cheap


def past_quotes(line, most=NESTED):
    """(the line after its quote markers, `most` at most, how many there were)."""
    for n in range(most):
        text = line.lstrip(" ")
        if not text.startswith(">") or len(line) - len(text) > 3:
            return line, n
        line = text[2:] if text.startswith("> ") else text[1:]
    return line, most


def past_markers(text, at, items):
    """What follows the list markers that `text`, at column `at`, starts with. The column where the
    text of each such item starts is added to `items`."""
    while len(items) < NESTED:
        mark = LIST_MARK.match(text)
        if not mark or BREAK.match(text):
            break
        rest = text[mark.end():].lstrip(" ")
        gap = len(text) - mark.end() - len(rest)
        gap = gap if rest and gap < 5 else 1
        at += mark.end() + gap
        items.append(at)
        text = text[mark.end() + gap:]
        if text.startswith(" "):  # code in the item
            break
    return text


def code_lines(body):
    """(line, whether it is in a code block, fenced or indented) for each line, read by columns as
    CommonMark does, in list items and quotes too. A line outside the list item or quote ends its
    fence; a bare fence line after it is still read as the end of that one, and opens none."""
    fence, cut, base = None, None, 0  # the open fence, one its container cut off, its column
    items, quotes, para = [], 0, False  # the open list items' columns; whether in a paragraph
    for raw in raw_lines(body):
        line = raw.rstrip("\r\n")
        text, depth = past_quotes(line.expandtabs(4), quotes if fence else NESTED)
        at = len(text) - len(text.lstrip(" "))
        text = text.strip(" ")
        if fence and depth == quotes and (at >= base or not text):
            end = fence_line(text)
            if end and at - base < 4 and end[0].startswith(fence) and not end[1].strip():
                fence = None
            yield line, True
            continue
        if fence:
            fence, cut = None, fence
            text, depth = past_quotes(line.expandtabs(4))
            at, text = len(text) - len(text.lstrip(" ")), text.strip(" ")
        if depth != quotes:
            items, para, quotes = [], para and depth < quotes, depth
        starts = (LIST_MARK.match(text) or fence_line(text) or BREAK.match(text)
                  or HEADING.match(text + " "))
        if text and (starts or not para):
            items = [column for column in items if column <= at]
        base = items[-1] if items else 0
        deep = bool(text) and at - base >= 4
        if deep and not para:
            yield line, True
            continue
        if not deep:
            text = past_markers(text, at, items)
            opens = fence_line(text)
            if opens and not (cut and opens[0].startswith(cut) and not opens[1].strip()):
                fence, base = opens[0], items[-1] if items else 0
            cut = None if opens else cut
            para = bool(text) and not (opens or BREAK.match(text) or HEADING.match(text + " "))
        yield line, bool(fence)


def without_spans(line):
    """One line with each code span emptied. A backtick after a backslash opens none."""
    runs = [m.span() for m in re.finditer("`+", line)]
    out, at, by_length = [], 0, {}
    for i, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(i)
    for i, (start, end) in enumerate(runs):
        if start < at:  # in the span before it
            continue
        before = line[max(at, runs[i - 1][1] if i else 0):start]
        start += (len(before) - len(before.rstrip("\\"))) % 2
        same = by_length.get(end - start, [])
        later = bisect.bisect_right(same, i)
        if later < len(same):
            out.append(line[at:start] + "``")
            at = runs[same[later]][1]
    return "".join(out) + line[at:]


def heading_text(rest):
    """A heading line's text after its marker. As in CommonMark, a closing run of `#` is dropped
    only after a space or tab, or when there is nothing else: `C#` keeps its `#`."""
    text = rest.rstrip(" \t")
    cut = text.rstrip("#")
    return (cut if not cut or cut[-1] in " \t" else text).strip()


def headings(body):
    """(level, text, start of the heading line, its section's text, stripped) for each heading
    outside fenced code. A section runs to the next such heading of the same or a higher
    level."""
    found = []
    for pos, _, line, fenced, problem in lines(body):
        m = not fenced and not problem and HEADING.match(line)
        if m:
            found.append([len(m.group(1)), heading_text(line[m.end():]), pos, pos + len(line) + 1])
    out = []
    for i, (level, text, start, after) in enumerate(found):
        end = next((h[2] for h in found[i + 1:] if h[0] <= level), len(body))
        out.append((level, text, start, body[after:end].strip()))
    return out


def section(text, heading, level):
    for found_level, title, _, body in headings(text):
        if found_level == level and title.lower() == heading.lower():
            return body
    return None


def unread(text, end=None):
    """(line number, why) for each line before position `end` (default: all) that this module
    does not read the way a host renders it: a line that looks like a fence but is not one read
    exactly, or the first line of an HTML block outside fenced code (a comment closed on its own
    line excepted). What follows such a line may render as code or raw HTML though it is read
    here as Markdown, so a caller that must read what the host shows fails closed on it."""
    out = []
    for pos, n, line, fenced, problem in lines(text):
        if end is not None and pos >= end:
            break
        if problem:
            out.append((n, problem))
        elif not fenced and HTML.match(line) and not ONE_LINE_COMMENT.match(line):
            out.append((n, "an HTML block, which the host renders as HTML, not Markdown"))
    return out
