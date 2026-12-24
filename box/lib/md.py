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
"""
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


COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
OPENS = re.compile(r"^ {0,3}<!--(?!-*>)")
TAG = re.compile(r"~~~|<[A-Za-z/!?]")
MASK = "\0!--"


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


def mask_code(body):
    """body with each `<!--` that a host surely shows as code written as MASK. The reading stops at
    the first line that could be something else, so what follows it is left as it is: a fence that
    lines() does not read exactly; outside a fence, a backtick or `<` of a tag that is left over
    beside the code spans of its line; a `<!--` in a line whose code spans hold a `|`, which may
    end a table cell; anything after a comment on its last line."""
    raw, comment = raw_lines(body), False
    for n, (_, _, line, fenced, problem) in enumerate(lines(body)):
        if problem or comment and fenced:
            break
        if comment or not fenced and OPENS.match(line):
            if "-->" in line.rstrip(" \t")[:-3]:
                break
            comment = "-->" not in line
            continue
        if not fenced:
            rest = beside_code(line)
            if rest is None or TAG.search(rest) or (
                    "<!--" in line and rest.count("|") != line.count("|")):
                break
        raw[n] = raw[n].replace("<!--", MASK)
    return "".join(raw)


def without_comments(body):
    """body without HTML comments. One left open hides the rest, and so does a `<!--` in code when
    mask_code() is not sure of it."""
    return COMMENT.sub("", mask_code(body)).replace(MASK, "<!--")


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
