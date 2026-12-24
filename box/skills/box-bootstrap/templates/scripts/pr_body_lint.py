#!/usr/bin/env python3
"""PR-body lint: the change description must carry its proof. Stdlib only; Python 3.8+.

Usage:
  python scripts/pr_body_lint.py FILE     Read the description from FILE, or stdin for `-`.

The description passes when it has, outside HTML comments, with no `<placeholder>` left in
these parts (a link in <>, a common HTML tag such as <br>, and code in backticks are not one):
  - a `## Proof` section holding a table with at least one row: criterion, how verified,
    evidence, each filled in;
  - a `### Not verified` section that is not empty (say what you did not check and why);
  - a `### Gate changes` section that is not empty (`none` when there are none);
    a closing-reference line inside either section does not count as its content;
  - a closing reference: a line starting `Closes`, `Fixes` or `Resolves` and naming the issue
    (`#12`, `owner/repo#12`, `PROJ-12` or the issue's URL).

A comment left open hides the rest. `<!--` in code is no comment, but only where that is certain:
in a fence at column 0, or in a code span on one line, with no unread HTML, backtick or fence
before it. Everywhere else it counts as a comment, though a host may show it.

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



def section(text, heading):
    """The text under a heading, up to the next heading of the same or a higher level. A line in
    a fenced code block is no heading."""
    higher = re.compile(r"#{1,%d} " % (len(heading) - len(heading.lstrip("#"))))
    found, fence = None, ""  # fence: the run that opened the block this line is in
    for line in text.split("\n"):
        in_code = bool(fence)
        m = FENCE.match(line)
        if m and fence:
            if not m.group(1) and m.group(2).startswith(fence) and not m.group(3).strip():
                fence = ""
        elif m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            fence = m.group(2)
        if found is None:
            if not in_code and line.rstrip().lower() == heading.lower():
                found = []
        elif not in_code and higher.match(line):
            break
        else:
            found.append(line)
    return None if found is None else "\n".join(found)


def table_rows(text):
    """Data rows of the first markdown table in text, each as a list of cell strings."""
    rows = []
    for line in text.splitlines():
        if line.strip().startswith("|"):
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
    """Whether every `<!--` in a line outside fences is in a code span: nothing beside the spans is
    a backtick, a fence or the start of a tag, and beside a `<!--` no span holds a `|`, which may end a
    cell."""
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


def without_comments(text):
    """The text without its comments. It is read from the top for `<!--` in code, up to the first
    line that is not certain; from there on each one is a comment."""
    read, fence, comment = text.split("\n"), "", False
    for i, line in enumerate(read):
        m = FENCE.match(line)
        if m:
            run, rest = m.group(2), m.group(3)
            if comment or not line.startswith(run) or not fence and run[0] == "`" and "`" in rest:
                break
            if not fence:
                fence = run
            elif run.startswith(fence) and not rest.strip(" \t"):
                fence = ""
        elif comment or not fence and re.match(r" {0,3}<!--(?!-*>)", line):
            if "-->" in line.rstrip(" \t")[:-3]:
                break  # more follows the comment on its last line
            comment = "-->" not in line
            continue
        elif not fence and not certain_code(line):
            break
        read[i] = line.replace("<!--", "\0!--")
    return re.sub(r"<!--.*?(?:-->|\Z)", "", "\n".join(read), flags=re.S).replace("\0!--", "<!--")


def problems(body):
    text = without_comments(body)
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
            checked.append(part)
    closing = [m.group(0) for m in CLOSING.finditer(text)]
    if not closing:
        found.append("no closing reference (`Closes ISSUE`)")
    filled = "\n".join(map(without_code, "\n".join(checked + closing).split("\n")))
    for left in sorted(p for p in set(PLACEHOLDER.findall(filled)) if not MARKUP.fullmatch(p)):
        found.append("template placeholder left in: %s" % left)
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
