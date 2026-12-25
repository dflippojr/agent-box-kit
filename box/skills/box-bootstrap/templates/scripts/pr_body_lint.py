#!/usr/bin/env python3
"""PR-body lint: the change description must carry its proof. Stdlib only; Python 3.8+.

Usage:
  python scripts/pr_body_lint.py FILE     Read the description from FILE, or stdin for `-`.

The description passes when it has, outside HTML comments, with no `<placeholder>` left in
these parts (a link in <>, a common HTML tag such as <br>, and code in backticks or in a fenced
block are not one):
  - a `## Proof` section holding a table with at least one row: criterion, how verified,
    evidence, each filled in (a table in a fenced block is code, not proof);
  - a `### Not verified` section that is not empty (say what you did not check and why);
  - a `### Gate changes` section that is not empty (`none` when there are none);
    a closing-reference line inside either section does not count as its content;
  - a closing reference: a line starting `Closes`, `Fixes` or `Resolves` and naming the issue
    (`#12`, `owner/repo#12`, `PROJ-12` or the issue's URL). An HTML tag is no reference, nor is a
    line in a code block; what follows the reference on its line is not looked at.

A `<!--` that is not closed on its own line hides the rest, also where a host may show it, but for
two cases that are certain. It starts at column 0 and a later line closes it: a comment over
several lines. Or it is code: in a fence at column 0, or in a code span on one line, with no tag
or leftover backtick before it. Neither is certain after a line that starts with a tag, or after a
fence elsewhere (indented, or in a list item, a quote or a comment) or with whitespace on its line
other than spaces and tabs.

Exit codes: 0 the description passes; 1 it does not (a verdict; each problem is printed);
2 usage error, or FILE unreadable.
"""
import re
import sys

PLACEHOLDER = re.compile(r"<[^<>\n]+>")
# What GitHub renders, so not a placeholder: a link in <>, or a tag from this list. The names are
# listed because `<criterion>` looks like a tag too, and an attribute needs its value because
# `<a link to the run>` would otherwise be one.
MARKUP = re.compile(r"<(?:(?:https?|mailto):[^\s<>]+|"
                    r"/?(?:a|b|br|code|del|details|em|hr|i|img|ins|kbd|li|ol|p|pre|s|strong|sub|"
                    r"summary|sup|ul)"
                    r"(?:\s+[a-z-]+=(?:\"[^\"<>]*\"|'[^'<>]*'|[^\s\"'<>=]+))*\s*/?)>", re.I)
# Closes #12, Closes owner/repo#12, Closes PROJ-12 or Closes <issue URL>.
CLOSING = re.compile(r"^[ \t]*(closes|fixes|resolves):?[ \t]+([\w./-]*#\d+|[A-Z][A-Z0-9]+-\d+|"
                     r"https?://\S+|#?<[^<>\n]+>)", re.I | re.M)
# A code fence's run and the rest of its line. It may open in a list item or a quote.
FENCE = re.compile(r"[ \t>]*((?:[-*+]|\d{1,9}[.)])[ \t]+)*(`{3,}|~{3,})(.*)")
# What starts a block that is no paragraph text: a list marker (1) and the spaces after it (2), a
# code fence (3), a heading, or a thematic break.
BLOCK = re.compile(r"(?!(?:(?:- *){3,}|(?:\* *){3,})$)([-*+]|\d{1,9}[.)])( +|$)|"
                   r"(`{3,}(?=[^`]*$)|~{3,})|#{1,6}(?: |$)|"
                   r"(?:(?:- *){3,}|(?:\* *){3,}|(?:_ *){3,})$")
QUOTE = re.compile(r" {0,3}> ?")
# What a line in a list item or a quote may start with, and what may start an HTML block.
MARKERS = " \t>-*+.)0123456789"
HTML = re.compile(r"<(?!!--)(?:[!?]|/?[A-Za-z][A-Za-z0-9-]*(?:[ \t/>]|$))")


def fenced(text):
    """(line, whether it opens, closes or is in a fenced code block) for each line."""
    fence = ""  # the run that opened the block this line is in
    for line in text.split("\n"):
        before = fence
        m = FENCE.match(line)
        if m and fence:
            if not m.group(1) and m.group(2).startswith(fence) and not m.group(3).strip(" \t"):
                fence = ""
        elif m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            fence = m.group(2)
        yield line, bool(before or fence)


def unquoted(line, most=99):
    """(how many quote markers the line starts with, `most` at most, the rest of the line)."""
    depth = 0
    while depth < most:
        m = QUOTE.match(line)
        if not m:
            break
        depth, line = depth + 1, line[m.end():]
    return depth, line


def outside_code(text):
    """text with each line of a code block, fenced or indented, emptied, also in a list item or a
    quote. Every other line stays. A line outside the list item or quote ends its fence, as on a
    host; a bare fence line after it is still read as the end of that one, and opens none."""
    out, fence, cut, items, para, depth = [], None, "", [], False, 0
    for line in text.split("\n"):
        wide = line.expandtabs(4)
        if fence:
            run, quotes, base = fence
            found, body = unquoted(wide, quotes)
            n = len(body) - len(body.lstrip(" "))
            if found == quotes and (not body.strip() or n >= base):
                end = body.strip()
                if n - base < 4 and len(end) >= len(run) and not end.strip(run[0]):
                    fence = None
                out.append("")
                continue
            fence, cut = None, run  # its list item or quote ended
        found, body = unquoted(wide)
        if found != depth:
            items, para, depth = [], para and found < depth, found
        text_at = body.lstrip(" ")
        if not text_at:
            para = False
            out.append(line)
            continue
        n = len(body) - len(text_at)
        if not para or BLOCK.match(text_at):
            while items and n < items[-1]:
                items.pop()
        if n - (items[-1] if items else 0) >= 4 and not para:
            out.append("")
            continue
        m = None if para and n - (items[-1] if items else 0) >= 4 else BLOCK.match(text_at)
        # List markers: what follows one is in its item. At most 99, so that a long line of them
        # is read in linear time.
        while m and m.group(1) and len(items) < 99:
            n += len(m.group(1)) + (len(m.group(2)) if 0 < len(m.group(2)) < 5 else 1)
            items.append(n)
            text_at = body[n:]
            m = BLOCK.match(text_at)
        if m and m.group(3):
            bare = cut and text_at.startswith(cut) and not text_at.strip(cut[0] + " ")
            fence, cut = None if bare else (m.group(3), found, items[-1] if items else 0), ""
        para = not m and bool(text_at.strip())
        out.append("" if fence else line)
    return "\n".join(out)


def section(text, heading):
    """The text under a heading, up to the next heading of the same or a higher level. A line in
    a fenced code block is no heading."""
    higher = re.compile(r"#{1,%d} " % (len(heading) - len(heading.lstrip("#"))))
    found = None
    for line, in_code in fenced(text):
        if found is None:
            if not in_code and line.rstrip().lower() == heading.lower():
                found = []
        elif not in_code and higher.match(line):
            break
        else:
            found.append(line)
    return None if found is None else "\n".join(found)


def table_rows(text):
    """Data rows of the first markdown table in text, each as a list of cell strings. A line in a
    fenced code block is no row, and ends a table."""
    rows = []
    for line, in_code in fenced(text):
        if not in_code and line.strip().startswith("|"):
            rows.append(line.strip())
        elif rows:
            break
    cells = [[c.strip() for c in r.strip("|").split("|")] for r in rows]
    if len(cells) < 2 or not all(re.match(r"^:?-+:?$", c) for c in cells[1]):
        return []
    return cells[2:]


def without_code(line):
    """One line with each code span emptied: a run of backticks up to the next run as long."""
    parts = re.split(r"(`+)", line)  # every odd part is a run of backticks
    closing, ends = {}, {}
    for i in range(len(parts) - 2, 0, -2):
        ends[i] = closing.get(parts[i])
        closing[parts[i]] = i
    out, i = [], 0
    while i < len(parts):
        end = ends.get(i)
        out.append("``" if end else parts[i])
        i = (end or i) + 1
    return "".join(out)


def certain_code(line):
    """Whether every `<!--` in a line outside fences is in a code span: nothing beside the spans
    is a backtick, a fence or the start of a tag, and beside a `<!--` no span holds a `|`, which
    may end a cell."""
    parts, rest, i = re.split(r"(`+)", line), "", 0  # every odd part is a run of backticks
    while i < len(parts):
        rest += parts[i]
        i += 1
        if i < len(parts):  # a span, up to the next run as long
            if parts[i] not in parts[i + 2::2] or rest.endswith("\\"):
                return False
            i = parts.index(parts[i], i + 1) + 1
    return not (re.search(r"~~~|<[A-Za-z/!?]", rest)
                or "<!--" in line and rest.count("|") != line.count("|"))


def is_comment(line):
    """Whether the line is one comment and nothing else."""
    text = line.strip(" \t")
    return text.startswith("<!--") and text.find("-->", 4) == len(text) - 3


def fence_after(line, fence, comment):
    """The code fence that is open after this line ("" for none), or None when that is not certain:
    at a fence in a list item, a quote or a comment, indented, or with whitespace other than spaces
    and tabs; or at HTML other than a comment, outside a fence. `fence` is the one open before the
    line."""
    start = re.sub(r"[^\S \t]", " ", line).lstrip(MARKERS)  # so it differs from such a line
    run = re.match(r"(?:`{3,}|~{3,})?", start).group()
    if not run:
        html = not (fence or comment) and HTML.match(line.lstrip(MARKERS))
        return None if html else fence
    rest = start[len(run):]
    if comment or start != line or not fence and run[0] == "`" and "`" in rest:
        return None
    if not fence:
        return run
    return "" if run.startswith(fence) and not rest.strip(" \t") else fence


def marked(text):
    """text with a NUL for the `<` of each `<!--` that is certainly code, and a NUL before each one
    that certainly starts a comment over several lines: at column 0, outside a fence. The reading
    stops where fence_after() is not certain; what follows is left as it is. Code spans are read up
    to the first line that is not a comment or certain_code()."""
    read, fence, comment, spans = text.split("\n"), "", False, True
    for i, line in enumerate(read):
        before, fence = fence, fence_after(line, fence, comment)
        if fence is None:
            break
        if comment:
            comment = "-->" not in line
            spans = spans and not line.partition("-->")[2].strip(" \t")
        elif before or fence:
            read[i] = line.replace("<!--", "\0!--")
        elif line.startswith("<!--") and "-->" not in line:
            read[i], comment = "\0" + line, True
        elif not is_comment(line):
            spans = spans and certain_code(line)
            if spans:
                read[i] = line.replace("<!--", "\0!--")
    return "\n".join(read)


def left_open(line):
    """Where the first `<!--` is that the line does not close, or -1."""
    at = line.find("<!--")
    while at >= 0:
        end = line.find("-->", at + 4)
        if end < 0:
            break
        at = line.find("<!--", end + 3)
    return at


def without_comments(text):
    """(text without comments, the number of the line whose `<!--` hides everything after it, or
    None). A `<!--` that its line does not close hides the rest, unless marked() is certain that it
    is code or that a later `-->` closes it. The lines keep their numbers. A NUL in the text becomes
    U+FFFD, as on a host: marked() has its own use for it."""
    text = text.replace("\0", "\ufffd")
    text = re.sub(r"\0<!--.*?-->", lambda m: "\n" * m.group().count("\n"), marked(text), flags=re.S)
    read, hidden = text.replace("\0<!--", "<!--").split("\n"), None
    for i, line in enumerate(read):
        at = left_open(line)
        if at >= 0:
            read[i:], hidden = [line[:at]], i + 1
            break
    return re.sub(r"<!--.*?-->", "", "\n".join(read)).replace("\0!--", "<!--"), hidden


def problems(body):
    text, hidden = without_comments(body)
    found, checked = [], []
    proof = section(text, "## Proof")
    if proof is None:
        found.append("no `## Proof` section")
    else:
        rows = table_rows(proof)
        if not rows:
            found.append("`## Proof` has no table with a row per acceptance criterion")
        for row in rows:
            if len(row) < 3 or not all(row[:3]):
                found.append("proof row has an empty cell: | %s |" % " | ".join(row))
            checked += row
    for heading in ("### Not verified", "### Gate changes"):
        part = section(text, heading)
        if part is None:
            found.append("no `%s` section" % heading)
        elif not "".join(l for l in part.splitlines() if not CLOSING.match(l)).strip():
            found.append("`%s` is empty" % heading)
        else:
            checked += [line for line, in_code in fenced(part) if not in_code]
    closing = [m.group(2) for m in CLOSING.finditer(outside_code(text))]
    if not any("<" not in ref or re.match("<https?:", ref, re.I) for ref in closing):
        found.append("no closing reference (`Closes ISSUE`)")
    filled = "\n".join(map(without_code, "\n".join(checked + closing).split("\n")))
    for left in sorted(p for p in set(PLACEHOLDER.findall(filled)) if not MARKUP.fullmatch(p)):
        found.append("template placeholder left in: %s" % left)
    if found and hidden:
        found.append("the `<!--` on line %d counts as a comment that hides everything after it; "
                     "close it on the same line, or remove it" % hidden)
    return found


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: pr_body_lint.py FILE (or - for stdin)", file=sys.stderr)
        return 2
    try:
        if argv[0] == "-":
            body = sys.stdin.read()
        else:
            with open(argv[0], encoding="utf-8") as f:
                body = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("pr_body_lint.py: cannot read %s: %s" % (argv[0], exc), file=sys.stderr)
        return 2
    found = problems(body)
    for line in found:
        print("PR BODY: %s" % line)
    print("PR_BODY_FAIL" if found else "PR_BODY_PASS")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
