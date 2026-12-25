#!/usr/bin/env python3
"""Build the repo-level box items a Python repo is missing, on a new branch, until box-audit's
collectors find them all. Stdlib only. CI runs it on Python 3.10 (Linux, macOS, Windows) and
3.8 (Linux).

Usage:
  python -B bootstrap.py REPO [--profile NAME] [--stack python] [--base BRANCH]
                         [--branch NAME] [--rounds N]

  REPO          The top of a git checkout with at least one commit and no uncommitted changes
                to tracked files.
  --profile     The box profile (box/profiles/). Default: the one REPO's `.box-profile` names.
                With neither, it stops (exit 2): it never guesses. When given and REPO has no
                `.box-profile`, the file is written on the branch; a different name in it is
                an error.
  --stack       The stack. Only `python` is supported. Default: detected from tracked files;
                any other stack, or none found, stops it (exit 2).
  --base        The default branch, a local one (default: main, master, trunk or the branch
                origin/HEAD names, else the only branch besides --branch; with several to
                choose from it stops, exit 2). It is never written to.
  --branch      The branch the work goes on (default: box-bootstrap). It is created from
                --base if missing, else checked out and added to.
  --rounds N    Build-audit rounds, 1 to 3 (default 3).

Each round runs box-audit's collectors (collect.py, no host), then writes the template files
for each missing item and commits them on the branch. A file that already exists is never
overwritten; only AGENTS.md is added to, with a proof section, when it has none. It never
pushes, merges, changes protection settings or applies labels: those are printed as owner
steps. A mechanism the profile sets to `github` gets the GitHub variant (workflows); `elsewhere`
or `none` gets the host-neutral variant (steps in scripts/ready.py), and `elsewhere` adds the
host-side setting as an owner step.

Before a round writes anything it checks every file it will write: a target behind a link, in a
submodule or another repository, under a file where a folder is needed, or one that resolves
outside REPO, refuses the round (exit 3) with nothing written. If writing, `git add` or
`git commit` fails, the round's files are removed again and unstaged; one that could not be put
back is named, with the git command that does it. An AGENTS.md that git does not track (untracked
or ignored), that is a link, read-only or has other hard links is left alone and its item reported
missing. So is an item whose file exists under a name that differs only in case. An AGENTS.md that
is not UTF-8 stops the round (exit 3) with nothing written. The section added to it uses the
file's own line endings.

It prints the git commands that undo its work. It refuses (exit 3) a checkout whose tracked files
are not all on disk (a sparse checkout). A script or workflow that was there under the name of one
of its own is kept and named, since box-audit goes by the name.

Exit codes: 0 every item bootstrap can create is present; 1 items still missing after the
last round (a verdict; each is printed with the reason); 2 usage error, including no profile or
an unsupported stack; 3 git or I/O error, including a refused target.
"""
import sys
# Before any other import: box/lib sits in the kit, which may be the repo being built.
sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

# box/lib, in the checkout this file sits in, holds the helpers box scripts share (issue #36).
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib"))

import argparse  # noqa: E402
import functools  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402

import profiles  # noqa: E402
from git_env import IDENTITY, git_env  # noqa: E402
from paths import is_link, linked  # noqa: E402

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
TEMPLATES = SKILL / "templates"
BOX = SKILL.parent.parent
# box-audit's collectors, run as a script (python -B, JSON on stdout) as the owner runs them: the
# evidence is the auditor's own, and nothing of box-audit is imported.
COLLECT = BOX / "skills" / "box-audit" / "scripts" / "collect.py"
COLLECT_SECONDS = 600
# Where box-audit stops reading: a file at this many bytes, a command at this many characters.
AUDIT_FILE, AUDIT_COMMAND = 200000, 200
MENTIONS = 20  # of a script in one workflow; those after them are not judged
TOO_LONG = "its line is longer than the audit reads"

SUPPORTED = ["python"]
STACK_MARKERS = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "requirements.txt"),
    "javascript": ("package.json",),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "ruby": ("Gemfile",),
    "dotnet": (".csproj", ".sln"),
}
MAX_ROUNDS = 3
DOCS = ["docs/README.md", "docs/architecture.md", "docs/data-model.md", "docs/runtime.md",
        "docs/testing.md"]
GATE = "scripts/check.py"
TRACK_RECORD = [
    "D: bug-hunt history. D's 9 needs a dated bug-hunt pass on the default branch and every "
    "escaped defect traced to its PR with a class-level check; a new box has no passes yet.",
    "P: deploy signals. Health and errors an agent can fetch, a silence alarm, vendored-copy "
    "freshness and installer smoke tests come from what the repo deploys or ships, not from "
    "templates (P is n/a for an undeployed library).",
]


class Failure(Exception):
    """An error with its exit code."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code


# ----- git ----------------------------------------------------------------------------------

def run_git(repo, *args):
    try:
        return subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=git_env(keep=IDENTITY))
    except OSError as exc:
        raise Failure(3, "cannot run git: %s" % exc)


def git(repo, *args, check=True):
    p = run_git(repo, *args)
    if check and p.returncode != 0:
        # Not every argument: a round's file list would bury git's reason.
        raise Failure(3, "git %s failed: %s" % (args[0], p.stderr.strip()))
    # Only the line ending: a path or the first of several lines may begin or end in a space.
    return p.stdout.rstrip("\n") if p.returncode == 0 else None


def tracked_changes(repo):
    return [l for l in (git(repo, "status", "--porcelain", "--untracked-files=no") or "")
            .splitlines() if l.strip()]


def check_top(repo, given):
    """Refuse a folder that is not the top of a checkout, with git's own reason if git finds none:
    it also refuses a checkout that another user owns."""
    p = run_git(repo, "rev-parse", "--show-toplevel")
    top = p.stdout.rstrip("\n")
    if p.returncode or not top:
        raise Failure(2, "cannot use %s as a git checkout; git says: %s" % (
            given, p.stderr.strip()))
    if Path(top).resolve() != repo:
        raise Failure(2, "%s is not the top of a git checkout; the top is %s" % (
            given, Path(top).resolve()))


def tracked_files(repo):
    return sorted(f for f in (git(repo, "ls-files", "-z", check=False) or "").split("\0") if f)


def branches(repo):
    """The names of the local branches."""
    return [ref[len("refs/heads/"):] for ref in
            git(repo, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()]


def read(repo, rel, as_is=False):
    """Text of a file in REPO, or None if it is missing, unreadable or behind a link. Unless it is
    wanted as it is, a byte order mark is dropped and line ends read as LF."""
    if linked(repo, rel):
        return None
    try:
        text = (Path(repo) / rel).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None
    return text if as_is else re.sub("(?:^\ufeff)|(?:\r(?=\n))", "", text).replace("\r", "\n")


def evidence(repo):
    """box-audit's collector evidence for REPO, with no host."""
    try:
        p = subprocess.run([sys.executable, "-B", str(COLLECT), str(repo), "--no-remote"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=COLLECT_SECONDS)
    except OSError as exc:
        raise Failure(3, "cannot run box-audit's collect.py: %s" % exc)
    except subprocess.TimeoutExpired:
        raise Failure(3, "box-audit's collect.py did not end within %d seconds: the files of %s "
                         "count as not read, and nothing is proven" % (COLLECT_SECONDS, repo))
    try:
        found = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise Failure(3, "box-audit's collect.py failed (exit %d): %s"
                      % (p.returncode, p.stderr.strip()[-500:]))
    return found


# ----- inputs -------------------------------------------------------------------------------

def detect_stacks(files):
    found = set()
    for f in files:
        base = f.rsplit("/", 1)[-1]
        for stack, markers in STACK_MARKERS.items():
            if base in markers or any(m.startswith(".") and base.endswith(m) for m in markers):
                found.add(stack)
        if base.endswith(".py"):
            found.add("python")
    return found


def resolve_stack(arg, files):
    if arg:
        if arg.lower() not in SUPPORTED:
            raise Failure(2, "stack %r is not supported; supported stacks: %s"
                          % (arg, ", ".join(SUPPORTED)))
        return arg.lower()
    found = detect_stacks(files)
    if not found:
        raise Failure(2, "cannot tell the stack from the tracked files; pass --stack (supported "
                         "stacks: %s)" % ", ".join(SUPPORTED))
    if found != {"python"}:
        raise Failure(2, "detected stack(s) %s; supported stacks: %s%s" % (
            ", ".join(sorted(found)), ", ".join(SUPPORTED),
            ". A mixed repo whose gate is Python can pass --stack python" if "python" in found
            else ""))
    return "python"


def resolve_profile(repo, arg):
    """(profile dict, whether .box-profile must be written)."""
    try:
        chosen = profiles.chosen(repo)
        if arg:
            if chosen and chosen != arg:
                raise Failure(2, ".box-profile names %r but --profile is %r; settle on one"
                              % (chosen, arg))
            return profiles.load_profile(arg), chosen is None
    except profiles.ProfileError as exc:
        raise Failure(2, str(exc))
    if chosen is None:
        raise Failure(2, "no profile: REPO has no .box-profile and no --profile was given "
                         "(known: %s). Bootstrap never guesses" % ", ".join(profiles.names()))
    return profiles.load_profile(chosen), False


def pasted(names):
    """Names as a shell reads them back: a branch may be called `a;b` or hold `$(...)`."""
    return [shlex.quote(name) for name in names]


def resolve_base(repo, arg, branch):
    """The default branch's name: --base, or the auditor's guess unless that only follows HEAD,
    which says nothing when there are several branches. Always a local branch: its name goes into
    the gate's triggers, where a commit, a tag or `origin/main` would match no push."""
    local = branches(repo)
    if arg:
        base = arg
    else:
        found = evidence(repo)
        base = found["default_branch"]
        if "local HEAD" in found["default_branch_source"]:
            others = [b for b in local if b != branch]
            if len(others) > 1:
                raise Failure(2, "cannot tell which branch is the default (%s); pass --base"
                              % ", ".join(pasted(others[:8])))
            base = others[0] if others else base
    if base not in local:
        remote = git(repo, "rev-parse", "--verify", "-q", "refs/remotes/origin/%s" % base,
                     check=False)
        raise Failure(2, "default branch %r is not a local branch; %s" % (
            base, "create it with `git branch %s %s`" % tuple(pasted([base, "origin/" + base]))
            if remote else "pass --base with one of: %s" % ", ".join(pasted(local[:8]))))
    return base


# ----- what to build ------------------------------------------------------------------------

def variant(profile, mechanism):
    return "github" if profile["mechanisms"][mechanism] == "github" else "neutral"


def plan(profile):
    """Each item: (key, dimension, description, files it needs). Files map a repo path to a
    template path under templates/. Which files depends on the profile's variants."""
    gate, checks = variant(profile, "required_checks"), variant(profile, "tamper_guard_lint")
    scripts = {GATE: "scripts/check.py", "scripts/tamper_guard.py": "scripts/tamper_guard.py",
               "scripts/pr_body_lint.py": "scripts/pr_body_lint.py"}
    ready = dict(scripts, **{"scripts/ready.py": "neutral/ready.py"})
    pr_template = (".github/pull_request_template.md" if checks == "github" else
                   "docs/pull_request_template.md")
    items = [
        ("gate", "G", "CI gate: the one-command gate runs on every change" +
         (", default-branch runs never cancelled" if gate == "github" else
          " through scripts/ready.py"),
         dict({GATE: "scripts/check.py"}, **{".github/workflows/gate.yml": "github/gate.yml"})
         if gate == "github" else ready),
        ("tamper_guard", "G", "Tamper guard on every change" +
         (" (pr-checks workflow)" if checks == "github" else " (step in scripts/ready.py)"),
         dict(scripts, **{".github/workflows/pr-checks.yml": "github/pr-checks.yml"})
         if checks == "github" else ready),
        ("local_gate", "W", "One command runs the whole gate locally (%s)" % GATE,
         {GATE: "scripts/check.py"}),
        ("agents_proof", "W", "AGENTS.md says how to prove a change and names the gate",
         {"AGENTS.md": "AGENTS.md"}),
        ("docs", "W", "Docs layer: index, architecture, data model, runtime, testing",
         dict((d, d) for d in DOCS)),
        ("verify", "W", "Verify skill (stub to fill in)",
         {".agents/skills/verify/SKILL.md": "verify-skill.md"}),
        ("instance", "W", "Disposable-instance contract (stub to fill in)",
         {"docs/disposable-instance.md": "docs/disposable-instance.md"}),
        ("pr_template", "W", "PR template with Proof, Not verified, Gate changes, Closes",
         {pr_template: "pull_request_template.md"}),
        ("pr_body_lint", "W", "PR-body lint on every change" +
         (" (pr-checks workflow)" if checks == "github" else " (step in scripts/ready.py)"),
         dict(scripts, **{".github/workflows/pr-checks.yml": "github/pr-checks.yml"})
         if checks == "github" else ready),
    ]
    return items, pr_template


PLAIN = re.compile(r"[A-Za-z_][\w./-]*$")
YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n"}


def quoted(text):
    """text as a double-quoted string, read the same by YAML and by Python."""
    return json.dumps(text, ensure_ascii=False)


def render(template, values):
    """The template with its values. Where one is data in YAML or Python, and not only prose, it
    is quoted if it needs that: a branch `1.10` is a number to YAML and ` #` starts a comment."""
    text = (TEMPLATES / template).read_text(encoding="utf-8").replace("\r\n", "\n")
    base, project = values.get("DEFAULT_BRANCH", ""), values.get("PROJECT", "")
    if not PLAIN.match(base) or base.lower() in YAML_WORDS:
        text = text.replace("[@@DEFAULT_BRANCH@@]", "[%s]" % quoted(base))
        text = text.replace('"@@DEFAULT_BRANCH@@"', quoted(base))
    if text.startswith("---\n") and re.search(r"[:#\"\\]", project):
        text = re.sub(r"^description: (.*)$", lambda m: "description: " + quoted(
            m.group(1).replace("@@PROJECT@@", project)), text, count=1, flags=re.M)
    for key, value in values.items():
        text = text.replace("@@%s@@" % key, value)
    left = re.search(r"@@[A-Z_]+@@", text)
    if left:
        raise Failure(3, "template %s has an unfilled value %s" % (template, left.group(0)))
    return text


def values(profile, base, project, pr_template):
    gate, checks = variant(profile, "required_checks"), variant(profile, "tamper_guard_lint")
    out = {"DEFAULT_BRANCH": base, "PROJECT": project, "PR_TEMPLATE": pr_template}
    out["MERGE_GATE"] = render("%s/merge-gate.md" % gate, out).strip()
    out["PR_CHECKS"] = render("%s/pr-checks.md" % checks, out).strip()
    out["PROVING"] = render("proving.md", out)
    return out


# ----- what the collectors find -------------------------------------------------------------

class NotRead(ValueError):
    """A line, by its number, in a form that read_yaml does not read."""

    def __str__(self):
        return "line %s is in a form that is not read" % self.args


class NotKnown:
    """A value that is not read, only seen to end on its line. It equals nothing."""

    def __init__(self, text):
        self.text = text


class Script(str):
    """A text that knows its first line in the file."""
    line = 0


ENTRY = re.compile(r"([A-Za-z_][\w.-]*|\"on\"|'on'):(?: +((?:[^ \n].*)?))?$", re.A)
IN_QUOTES = r"\"(?:[^\"\\]|\\[\"\\])*\"|'[^']*'"
ONE = r"(?: *(?:" + IN_QUOTES + r") *|[^\[\]{}#\"',?]*)"
LIST = re.compile(r"\[(" + ONE + "(?:," + ONE + r")*)\](?: +#.*)?$")
MAPPING = re.compile(r"\{(?:" + IN_QUOTES + r"|[^\[\]{}#\"'&*!|>%@`?])*\}(?: +#.*)?$")
TEXT = re.compile(r"(?:[^\s\"'#{}\[\],&*!|>%@`?:-]|-(?=[^\s-]))(?:[^:]|:(?=[^ ]))*$")


def uncommented(text):
    """A line without the comment that a space and a # begin, and the spaces before it."""
    held, begun, _ = text.partition(" #")
    return held.rstrip(" ") if begun else text


def scalar(text, n, entry=False):
    """The value that `text` holds on line n. A plain entry of a list that YAML may take for a
    number or a truth value is not known: a branch `1.10` has to be quoted."""
    if re.match("(?:" + IN_QUOTES + ")(?: +#.*)?$", text):
        held = re.match(IN_QUOTES, text).group()
        return re.sub(r"\\(.)", r"\1", held[1:-1]) if held[0] == '"' else held[1:-1]
    flow = LIST.match(text)
    if flow:
        held = flow.group(1).strip(" ")
        if not held:
            return []
        inside = re.findall("(?:" + IN_QUOTES + r"|[^,\"'])+|(?<=,)(?=,)|^(?=,)|(?<=,)$",
                            held[:-1] if held[-1] == "," else held)  # one may stand at the end
        return [scalar(part.strip(" "), n, True) for part in inside or [""]]
    if MAPPING.match(text):
        return NotKnown(text)
    text = uncommented(text)
    if not TEXT.match(text) or "\t" in text:
        raise NotRead(n)
    if entry and (not PLAIN.match(text) or text.lower() in YAML_WORDS):
        return NotKnown(text)
    return text


def script_block(lines, i, column, header):
    """(the text of a `|` or `>` block below line i of a key at `column`, the line after it)."""
    end = i + 1
    while end < len(lines) and (not lines[end].strip(" ") or lines[end][:column + 1].isspace()):
        end += 1
    body = lines[i + 1:end]
    first = next((held for held in body if held.strip(" ")), "")
    deep = len(first) - len(first.lstrip(" "))
    for k, held in enumerate(body):
        if held[:deep].strip(" ") or "\t" in held[:deep + 1] or \
                len(held) > deep and not any(b.strip(" ") for b in body[:k + 1]):
            raise NotRead(i + k + 2)
    body = [held[deep:] for held in body]
    while body and not body[-1]:
        body.pop()
    text = Script("\n".join(body) + ("\n" if body and "-" not in header else ""))
    text.line = i + 2
    return (NotKnown(header) if header[0] == ">" else text), end


def block(lines, i, column):
    """(the mapping or list that begins on line i at `column`, the line after it)."""
    out = None
    while i < len(lines):
        text = lines[i].strip(" ")
        at = len(lines[i]) - len(lines[i].lstrip(" "))
        if not text or text[0] == "#":
            i += 1
            continue
        if at < column or isinstance(out, list) and at == column and not text.startswith("- "):
            break
        dash, entry = re.match(r"- +", text), ENTRY.match(text)
        if at > column or not (dash and not isinstance(out, dict) or
                               entry and entry.group(1).strip("\"'") not in (out or {})):
            raise NotRead(i + 1)
        if dash:
            out = [] if out is None else out
            rest = text[dash.end():]
            if ENTRY.match(rest):
                lines[i] = " " * (at + dash.end()) + rest
                value, i = block(lines, i, at + dash.end())
            else:
                value, i = scalar(rest, i + 1, True), i + 1
            out.append(value)
            continue
        out = {} if out is None else out
        key, held = entry.group(1).strip("\"'"), (entry.group(2) or "").strip(" ")
        if held and held[0] != "#":
            header = uncommented(held)
            if header in ("|", "|-", ">", ">-"):
                out[key], i = script_block(lines, i, column, header)
                continue
            value = scalar(held, i + 1)
            if isinstance(value, str):
                value = Script(value)
                value.line = i + 1
            out[key], i = value, i + 1
            continue
        i += 1
        below = next((k for k in range(i, len(lines)) if re.match(r" *[^ #]", lines[k])), None)
        deep = len(lines[below]) - len(lines[below].lstrip(" ")) if below is not None else -1
        if deep > column or deep == column and lines[below].startswith("- ", deep):
            out[key], i = block(lines, below, deep)
        else:
            out[key] = ""
    return out, i


def read_yaml(text):
    """A workflow as mappings, lists and texts. Read are block mappings with plain keys, lists,
    `|` blocks, texts on one line, and one-line lists of those; an odd value on one line is
    NotKnown. Anything else raises NotRead: no part of such a file proves anything."""
    lines = text.split("\n")
    first = next((k for k, held in enumerate(lines) if re.match(r" *[^ #]", held)), 0)
    if lines[first].rstrip(" ") == "---":
        lines[first] = ""
    try:
        tree, end = block(lines, 0, 0)
    except RecursionError:
        raise NotRead(first + 1)
    if not isinstance(tree, dict) or end < len(lines):
        raise NotRead(end + 1)
    return tree


# A command that runs a script, and what may stand on the lines before it: options that keep a
# failure a failure, the step into the repo, and the same scripts.
RUNS = r"(?:python3?(?:\.\d+)?(?: -[BEIPSsu]+)* +|\./)?%s"
SET = r"set -(?:[eux]+|[eux]*o pipefail)"
INTO_REPO = r'cd "\$\(dirname "\$0"\)/\.\."'
NAMED = "named, but not run"


def command_doubt(command, before, script, behind):
    """Why `command`, after the lines `before`, does not run the script so that its failure is
    the failure of the whole, or None. `behind` maps each script to its known arguments."""
    found = re.search(r"(?:^|[;&|(] *)(%s)(?![\w./-])" % (RUNS % re.escape(script)), command)
    if not found:
        return NAMED
    known = "|".join([SET, INTO_REPO] + [RUNS % re.escape(s) + a for s, a in behind.items()])
    for held in before:
        held = held.strip(" \t")
        if held and held[0] != "#" and not re.match(r"(?:%s)(?: +#.*)?$" % known, held):
            return "`%s` before it may change what it does or hide its failure" % held[:60]
    lead, rest = command[:found.start(1)].strip(" \t"), command[found.end(1):]
    if lead or not re.match(r"(?:%s)$" % behind[script], rest):
        return "`%s` %s it may change what it does or hide its failure" % (
            (lead or rest.strip(" \t"))[:60], "before" if lead else "behind")
    return None


def shown(key, value):
    """A setting as the output names it: with its value if that is short."""
    texts = [v.text if isinstance(v, NotKnown) else v for v in
             (value if isinstance(value, list) else [value])]
    if not all(isinstance(v, str) and "\n" not in v for v in texts) or texts == [""]:
        return "`%s`" % key
    return "`%s: %s`" % (key, ("[%s]" if isinstance(value, list) else "%s") %
                         ", ".join(texts)[:60])


def only(held, *keys):
    """Whether `held` is a mapping with no other keys than these."""
    return isinstance(held, dict) and set(held) <= set(keys)


# What gives each run on the default branch a group of its own, in the name of the group.
OWN_GROUPS = {"%s%s" % (first, last) for last in ("github.sha", "github.run_id") for first in (
    "", "github.event.pull_request.number || ",
    "github.event_name == 'pull_request' && github.ref || ",
    "github.event_name == 'pull_request' && github.event.pull_request.number || ")}


def expressions(text):
    """What stands in each ${{ }} of a text, without the spaces around it. Nothing if a ${{ or }}
    is left over: then one may be text inside another."""
    parts = re.split(r"\$\{\{([^{}]*)\}\}", text)
    left = any("${{" in part or "}}" in part for part in parts[::2])
    return [] if left else [held.strip(" ") for held in parts[1::2]]


def spares(value, base):
    """Whether this `concurrency` never cancels a run on the default branch, in progress or, since
    a run that waits in a group is replaced by the next one, pending."""
    held = {"group": value} if isinstance(value, str) else value
    if not only(held, "group", "cancel-in-progress") or not isinstance(held.get("group"), str):
        return False
    cancel = held.get("cancel-in-progress", "false")
    return bool(OWN_GROUPS & set(expressions(held["group"]))) and isinstance(cancel, str) and (
        cancel == "false" or expressions(cancel) in (
            [["github.event_name == 'pull_request'"], ["github.ref != 'refs/heads/%s'" % base]])
        and cancel.startswith("${{") and cancel.endswith("}}"))


def fixed_group(value):
    """Whether this `concurrency` has a name without ${{ }}, which no group of a gate has."""
    group = value.get("group") if isinstance(value, dict) else value
    return isinstance(group, str) and "${{" not in group


# The settings that may stand around a gate, on each level, and what the value of some must be,
# given the default branch. The audit judges `if`, `shell` and `runs-on`.
SETTINGS = {
    "its step": {"name", "id", "run", "env", "shell", "if", "timeout-minutes", "continue-on-error"},
    "its job": {"name", "runs-on", "steps", "permissions", "env", "defaults", "concurrency", "if",
                "strategy", "outputs", "timeout-minutes", "continue-on-error"},
    "the workflow": {"name", "run-name", "on", "permissions", "env", "defaults", "concurrency",
                     "jobs"},
}
VALUES = {
    "env": lambda v, base: isinstance(v, dict) and set(v) <= VARIABLES,
    "defaults": lambda v, base: only(v, "run") and only(v.get("run"), "shell"),
    "concurrency": spares,
    "strategy": lambda v, base: only(v, "matrix", "fail-fast", "max-parallel") and isinstance(
        v.get("matrix"), dict) and "exclude" not in v["matrix"] and all(
            held and isinstance(held, list) for held in v["matrix"].values()),
    "continue-on-error": lambda v, base: v == "false",
}
# The variables that may be set around a gate: none of them changes which command runs. Any other
# might.
VARIABLES = {"APPROVED", "BASE_SHA", "CI", "DATABASE_URL", "FORCE_COLOR", "GH_TOKEN",
             "GITHUB_TOKEN", "NO_COLOR", "PIP_CACHE_DIR", "PIP_DISABLE_PIP_VERSION_CHECK",
             "PR_BODY", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED", "PYTHON_VERSION",
             "UV_CACHE_DIR"}


def steps(tree):
    """(job, step) for each step of a workflow that is read."""
    jobs = tree.get("jobs")
    for job in jobs.values() if isinstance(jobs, dict) else []:
        held = job.get("steps") if isinstance(job, dict) else None
        for step in held if isinstance(held, list) else []:
            if isinstance(step, dict):
                yield job, step


def left_out(tree, facts, script):
    """[(line, why it is no proof)] for each line of a step that names the script, is no comment,
    and is not in the audit's list of commands, or not to its end."""
    listed = {n: cmd for n, _, cmd in facts["runs"]}
    runs = [step.get("run") for _, step in steps(tree)] if isinstance(tree, dict) else []
    return [(n, TOO_LONG if n in listed else "its `if: false` never lets it run")
            for run in runs if isinstance(run, Script)
            for n, held in enumerate(run.split("\n"), run.line)
            if script in held and not held.lstrip(" \t").startswith("#") and (
                n not in listed or len(listed[n]) >= AUDIT_COMMAND and script not in listed[n])]


def step_at(tree, line):
    """(job, step) whose script has this line, or (None, None)."""
    return next(((job, step) for job, step in steps(tree) if isinstance(step.get("run"), Script)
                 and 0 <= line - step["run"].line <= step["run"].count("\n")), (None, None))


def cause(tree, line, command, script, base):
    """Why the audit is not sure that the command on this line runs, as far as the file tells."""
    doubt = not_proven(tree, line, command, script, base)
    if doubt:
        return doubt
    job, step = step_at(tree, line)
    for held, where in ((step, "its step"), (job, "its job")):
        if "if" in held:
            return "%s on %s" % (shown("if", held["if"]), where)
    return "a line before it or a setting around it is not certain"


@functools.lru_cache(maxsize=None)
def kits_checks(base):
    """The kit's own pr-checks workflow, read."""
    return read_yaml(render("github/pr-checks.yml", {"DEFAULT_BRANCH": base}))


def event_doubt(tree, base, *names):
    """Why the workflow does not run on each change through one of these events, or None."""
    events = tree.get("on")
    if not isinstance(events, dict):
        events = dict.fromkeys([e for e in (events if isinstance(events, list) else [events])
                                if isinstance(e, str)], "")
    types = kits_checks(base)["on"]["pull_request"]
    known = {"push": {"branches": [base]}, "pull_request": types, "pull_request_target": types}
    doubts = []
    for name in [name for name in names if name in events]:
        held = events[name] or {}
        odd = [shown(k, v) for k, v in held.items() if known[name].get(k) != v] if isinstance(
            held, dict) else [shown(name, held)]
        if not odd:
            return None
        doubts.append("%s on `%s` is not known to let every change through" % (odd[0], name))
    return doubts[0] if doubts else "no %s" % " or ".join("`%s`" % name for name in names)


def not_proven(tree, line, command, script, base):
    """Why the command on this line of a workflow is no proof that the script gates each change,
    or None if it is. This is the whole rule. All of it must hold, and what it does not name is not
    proof:
      1. Every line of the workflow is in a form that read_yaml reads, and the audit reads the file
         and the command to their end.
      2. The workflow runs on each change: the gate on `pull_request` and `push`, the other scripts
         on `pull_request` or `pull_request_target`, with no filter but those that the kit's own
         templates write.
      3. The workflow, the job and the step have no settings but the SETTINGS, with these VALUES,
         and set no variables but the VARIABLES: so a failure fails the job, and no newer run of
         this file for another commit cancels one on the default branch. Whether GitHub accepts the
         file is not checked in full, nor whether another file uses the same group.
      4. The step runs the script: the gate as a command of its own, without arguments, after no
         other lines than options that keep a failure a failure; the other scripts with the very
         `run` and `env` of the kit's pr-checks.yml.
      5. box-audit says that the command surely runs (the caller asks that first).
    What the script does, and what the steps before it do, is not judged."""
    if isinstance(tree, str):
        return tree
    if len(command) >= AUDIT_COMMAND:
        return TOO_LONG
    job, step = step_at(tree, line)
    if not step:
        return "its step is in a form that is not read"
    at = line - step["run"].line
    doubt = command_doubt(command, step["run"].split("\n")[:at], script, {GATE: ""}
                          if script == GATE else {script: ".*"})
    if script != GATE and doubt != NAMED:
        kits = next(s for _, s in steps(kits_checks(base)) if script in s.get("run", ""))
        doubt = None if [step.get(k) for k in ("run", "env")] == [
            kits[k] for k in ("run", "env")] else (
                "its `env` and `run` are not those of the kit's pr-checks.yml")
    if doubt:
        return doubt
    for held, where in ((step, "its step"), (job, "its job"), (tree, "the workflow")):
        for key, value in held.items():
            if key not in SETTINGS[where] or key in VALUES and not VALUES[key](value, base):
                odd = sorted(set(value) - VARIABLES) if key == "env" and isinstance(
                    value, dict) else []
                return "%s on %s is not known to keep it a gate%s" % (
                    "`%s` in `env`" % odd[0] if odd else shown(key, value), where,
                    "; its group needs `${{ github.sha }}` in its name, and only pull requests may "
                    "cancel" if key == "concurrency" else "")
    if not all(isinstance(j, dict) and (j.get("runs-on") or j.get("uses"))
               for j in tree["jobs"].values()):
        return "a job without `runs-on` keeps the workflow from starting"
    if "concurrency" in tree or "concurrency" in job:
        if not all(j is job or "concurrency" not in j or fixed_group(j["concurrency"])
                   for j in tree["jobs"].values()):
            return "the `concurrency` of another job may have the group that the gate runs in"
    if script == GATE:
        return event_doubt(tree, base, "pull_request") or event_doubt(tree, base, "push")
    return event_doubt(tree, base, "pull_request", "pull_request_target")


def ready_doubts(rel, text, script, base):
    """[(line, why it is no proof, or None)] for each line of a ready script that names the script,
    or None for a file of another type, which is not read. Known are the kit's own ready.py, and
    a shell script that runs the script on a line of its own after `set -e`."""
    if rel.endswith(".py"):
        text = text.replace("\r\n", "\n")
        own = rel == "scripts/ready.py" and text == render(
            "neutral/ready.py", {"DEFAULT_BRANCH": base})
        name = script.rsplit("/", 1)[-1]
        return [(n, None if own else "not the kit's own scripts/ready.py; add steps to %s instead" %
                 GATE)
                for n, held in enumerate(text.split("\n"), 1) if name in held][:1]
    lines = text.split("\n")
    shell = re.match(r"#!(?:/usr)?/bin/(?:env )?(?:ba|da)?sh(?: -[eux]+)? *$", lines[0])
    if not shell and (lines[0].startswith("#!") or not rel.endswith(".sh")):
        return None
    behind = {GATE: "", "scripts/tamper_guard.py": " --base " + re.escape(shlex.quote(base)),
              "scripts/pr_body_lint.py": r' "\$1"'}
    out = []
    for n, held in enumerate(lines, 1):
        if script in held and not held.lstrip(" \t").startswith("#"):
            command = re.split(r"[ \t]#", held, maxsplit=1)[0].strip(" \t")
            if script not in command:
                continue
            doubt = "the file has carriage returns, which a shell takes for text" if "\r" in text \
                else command_doubt(command, lines[:n - 1], script, behind)
            if not doubt and not any(re.match(r" *set -[ux]*e", b) for b in lines[:n - 1]):
                doubt = "no `set -e` before it"
            out.append((n, doubt))
    return out


def present(repo, profile, evidence, base):
    """Map item key to (present?, reason), from box-audit's collector evidence. What proves a gate
    is said in not_proven() and ready_doubts(); the reason names each place that does not."""
    by_name = dict((c["name"], c) for c in evidence["collectors"])
    ci, proof = by_name["ci_config"]["data"], by_name["proof_rules"]["data"]
    workflows, trees = ci["workflows"], {}
    for wf in workflows:
        try:
            trees[wf] = read_yaml(read(repo, wf) or "") if len((read(
                repo, wf, as_is=True) or "").encode("utf-8")) <= AUDIT_FILE else (
                    "the file is longer than %d bytes, where the audit stops" % AUDIT_FILE)
        except NotRead as exc:
            trees[wf] = str(exc)

    def in_workflows(script):
        maybe, doubts = [], []
        for wf, facts in sorted(workflows.items()):
            named = [(n, cmd) for n, _, cmd in facts["runs"] if script in cmd]
            for n, cmd in named[:MENTIONS]:
                if n in facts["unclear"]:
                    maybe.append("%s:%d (%s)" % (
                        wf, n, "shell not known to be bash or sh; a bash script needs "
                               "`shell: bash`" if n in facts["no_shell"] else
                        cause(trees[wf], n, cmd, script, base)))
                    continue
                doubt = not_proven(trees[wf], n, cmd, script, base)
                if not doubt:
                    return True, ""
                doubts.append("%s:%d (%s)" % (wf, n, doubt))
            doubts += ["%s:%d (%s)" % (wf, n, doubt) for n, doubt in
                       left_out(trees[wf], facts, script)[:MENTIONS] + [
                           (n, "only the first %d mentions are judged" % MENTIONS)
                           for n, _ in named[MENTIONS:MENTIONS + 1]]]
        return False, ("; found, but it may not run: %s" % ", ".join(maybe) if maybe else "") + (
            "; not proven: %s" % ", ".join(doubts) if doubts else "")

    def in_ready(script):
        unread, doubts = [], []
        for rel in sorted(by_name["protection"]["data"]["ready_scripts"]):
            found = ready_doubts(rel, read(repo, rel, as_is=True) or "", script, base)
            if found is None:
                unread.append(rel)
            for n, doubt in found or []:
                if not doubt:
                    return True, ""
                doubts.append("%s:%d (%s)" % (rel, n, doubt))
        return False, ("; not proven: %s" % ", ".join(doubts) if doubts else "") + (
            "; not read: %s" % ", ".join(unread) if unread else "")

    agents = read(repo, "AGENTS.md") or ""
    docs = set(proof.get("docs", []))
    out = {}
    for key, script, mechanism in (
            ("gate", GATE, "required_checks"),
            ("tamper_guard", "scripts/tamper_guard.py", "tamper_guard_lint"),
            ("pr_body_lint", "scripts/pr_body_lint.py", "tamper_guard_lint")):
        github = variant(profile, mechanism) == "github"
        ok, why = (in_workflows if github else in_ready)(script)
        out[key] = (ok, "no %s runs %s%s%s" % (
            "workflow" if github else "ready script", script, "" if not github else
            " on pull_request and push without cancelling default-branch runs" if key == "gate"
            else " on pull_request", why))
    out["local_gate"] = (any(target == GATE for _, target in ci["local_gate"]),
                         "box-audit finds no local gate at %s" % GATE)
    out["agents_proof"] = (bool(proof.get("proof_excerpt")) and GATE in agents,
                           "AGENTS.md has no proof section naming %s" % GATE)
    out["docs"] = (all(d in docs for d in DOCS), "docs layer lacks %s" % ", ".join(
        d for d in DOCS if d not in docs))
    out["verify"] = (bool(proof.get("verify")), "no verify skill or UI-testing contract")
    out["instance"] = (bool(proof.get("instance_contract")),
                       "no disposable-instance contract")
    full = ["Proof", "Not verified", "Gate changes", "Closes"]
    out["pr_template"] = (any(m == full for m in proof.get("pr_templates", {}).values()),
                          "no PR template mentions %s" % ", ".join(full))
    return out


# What a failed round says about a file it could not put back. A round adds only to a tracked
# AGENTS.md and otherwise creates files, so git has every old version and tracks no new file.
RESTORE = "{0} may be incomplete, restore it with `git checkout HEAD -- {0}`"
REMOVE = "{0} could not be removed, remove it with `git clean -f -- {0}`"
UNSTAGE = "the round's files are still staged, unstage them with `git reset -q`"


# ----- building -----------------------------------------------------------------------------

def in_line_endings_of(text, section):
    """`section`, which has LF line endings, as it goes after `text`: past one blank line, and
    with CRLF if most of text's lines end in it."""
    crlf = text.count("\r\n")
    plain = text.replace("\r\n", "\n")
    sep = "" if plain.endswith("\n\n") else "\n" if plain.endswith("\n") else "\n\n"
    out = sep + section
    return out.replace("\n", "\r\n") if crlf * 2 > text.count("\n") else out


def not_added_to(repo):
    """Why bootstrap does not add its section to the AGENTS.md that is there, or None."""
    path = repo / "AGENTS.md"
    if is_link(path):
        return "AGENTS.md is a link, which box-audit does not read; make it a file of its own"
    if git(repo, "ls-files", "--error-unmatch", "--", "AGENTS.md", check=False) is None:
        return "AGENTS.md is untracked or ignored; bootstrap does not commit it"
    st = path.stat()
    if st.st_nlink > 1:
        return ("AGENTS.md has other hard links, and adding to it would change those files too; "
                "add the section by hand")
    if not st.st_mode & stat.S_IWUSR:
        return "AGENTS.md is read-only; make it writable or add the section by hand"
    return None


def build(repo, items, found, vals):
    """Plan the files of each missing item that do not exist yet, writing nothing. Returns
    ({repo path: text to write}, {item key: why it could not be built})."""
    writes, stuck = {}, {}
    tracked = tracked_files(repo)
    by_case = {f.lower(): f for f in tracked}
    for key, _, _, files in items:
        if found[key][0]:
            continue
        wrote = False
        for rel, template in sorted(files.items()):
            path = repo / rel
            if rel in writes:
                wrote = True
                continue
            # Before any look at the disk, which may ignore case and find that file under rel.
            if rel not in tracked and rel.lower() in by_case:
                stuck[key] = ("%s exists, and %s would be a second one; box-audit does not accept "
                              "it: %s; fix by hand" % (by_case[rel.lower()], rel, found[key][1]))
                continue
            if rel == "AGENTS.md" and path.is_file():
                if not_added_to(repo):
                    stuck[key] = not_added_to(repo)
                    continue
                try:
                    text = path.read_bytes().decode("utf-8")  # read_text would turn CRLF into LF
                except UnicodeDecodeError:
                    raise Failure(3, "AGENTS.md is not UTF-8, so bootstrap cannot add the proof "
                                     "section. Convert it, or add the section by hand. Nothing "
                                     "was written this round")
                if GATE not in text:
                    writes[rel] = text + in_line_endings_of(text, vals["PROVING"])
                    wrote = True
                continue
            if os.path.lexists(str(path)):
                continue
            if git(repo, "check-ignore", "-q", "--", rel, check=False) is not None:
                stuck[key] = "%s is ignored by git; bootstrap does not force-add it" % rel
                continue
            writes[rel] = render(template, vals)
            wrote = True
        if not wrote and key not in stuck:
            stuck[key] = ("its files exist (%s) but box-audit does not find it: %s; fix by hand"
                          % (", ".join(sorted(files)), found[key][1]))
    return writes, stuck


def bad_folder(repo, rel, inner):
    """Why the folders on the way to rel cannot take a file of this repo, or None. `inner` holds
    the submodules, which need not be checked out and so may look like an empty folder."""
    for folder in reversed(list(Path(rel).parents)[:-1]):
        name, path = folder.as_posix(), repo / folder
        if name in inner or os.path.lexists(str(path / ".git")):
            return "%s is another repository" % name
        if os.path.lexists(str(path)) and not path.is_dir():
            return "%s is a file, and a folder is needed there" % name
    return None


def check_targets(repo, rels):
    """Refuse the round, before anything is written, if a target sits behind a link, in another
    repository or under a file, or resolves outside REPO: writing there would land outside the
    repo or where git cannot add it."""
    refused = []
    inner = {e.split("\t", 1)[1] for e in git(repo, "ls-files", "-s", "-z").split("\0")
             if e.startswith("160000 ")}
    for rel in sorted(rels):
        path = repo / rel
        if linked(repo, rel):
            refused.append("%s (a folder on the way to it is a link)" % rel)
            continue
        if bad_folder(repo, rel, inner):
            refused.append("%s (%s)" % (rel, bad_folder(repo, rel, inner)))
            continue
        try:
            path.resolve().relative_to(repo)
        except ValueError:
            refused.append("%s (it resolves outside the repo)" % rel)
    if refused:
        raise Failure(3, "refusing to write outside the repo or through a link: %s. Nothing was "
                         "written; clear the way or create the files by hand"
                      % "; ".join(refused))


def put_back(path, old):
    """Give path its `old` bytes again, or remove it if `old` is None. Returns whether it is now
    as it was, which it also is when a refused write never changed it."""
    try:
        if old is None:
            path.unlink()
        else:
            path.write_bytes(old)
        return True
    except OSError:
        try:
            return path.read_bytes() == old if old is not None else not os.path.lexists(str(path))
        except OSError:
            return False


def commit_round(repo, writes, message):
    """Write, add and commit the round's files. If any step fails, put every file and folder
    back as it was and unstage them, so a failed round leaves nothing behind. A file that could
    not be put back is named in the Failure, with the git command that does it."""
    before, made, left = [], [], []
    try:
        for rel, text in sorted(writes.items()):
            path = repo / rel
            before.append((path, path.read_bytes() if path.is_file() else None))
            missing, parent = [], path.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            path.parent.mkdir(parents=True, exist_ok=True)
            made += missing
            path.write_bytes(text.encode("utf-8"))
        git(repo, "add", "--", *sorted(writes))
        git(repo, "commit", "-q", "-m", message)
    except (Failure, OSError) as exc:
        if git(repo, "reset", "-q", "--", *sorted(writes), check=False) is None and \
                git(repo, "diff", "--cached", "--quiet", check=False) is None:
            left.append(UNSTAGE)
        for path, old in reversed(before):
            if not put_back(path, old):
                left.append((REMOVE if old is None else RESTORE).format(
                    shlex.quote(path.relative_to(repo).as_posix())))
        for folder in sorted(made, key=lambda f: len(f.parts), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass
        if left:
            raise Failure(3, "%s; the round was not fully undone (run these in the repo): %s"
                          % (exc, "; ".join(left)))
        raise Failure(3, "%s; the round's files were removed again" % exc)


def switch_branch(repo, base, branch):
    """Put the checkout on `branch`. Returns (what was done, the git commands that undo the
    run), which hold wherever the run stops."""
    # Not --short, which says heads/main when a tag is called main too.
    start = (git(repo, "symbolic-ref", "-q", "HEAD", check=False) or "")[len("refs/heads/"):]
    back = ("git switch %s" % shlex.quote(start) if start else
            "git switch --detach %s" % git(repo, "rev-parse", "HEAD"))
    was = "it was on %s" % start if start else "HEAD was detached"
    old = git(repo, "rev-parse", "--verify", "-q", "refs/heads/%s" % branch, check=False)
    name = shlex.quote(branch)
    if start == branch:
        return "on %s" % branch, ["git reset --keep %s" % old]
    if old:
        git(repo, "checkout", "-q", branch)
        return "checked out existing %s (%s)" % (branch, was), [
            back, "git branch -f %s %s" % (name, old)]
    # The full name: a tag may be called like the default branch.
    git(repo, "checkout", "-q", "-b", branch, "refs/heads/%s" % base)
    return "created %s from %s (%s)" % (branch, base, was), [back, "git branch -D %s" % name]


def kept(repo, items, vals):
    """The scripts and workflows under bootstrap's names that do not hold what it writes."""
    out = []
    for rel, template in sorted({f for i in items for f in i[3].items()}):
        if rel.endswith((".py", ".yml")):
            text = read(repo, rel)
            if text is not None and text != render(template, vals):
                out.append(rel)
    return out


def owner_steps(profile, base):
    m = profile["mechanisms"]
    steps = ["Review the branch and merge it into %s yourself; bootstrap never merges or pushes."
             % base]
    if m["required_checks"] == "github":
        steps.append("Require the checks `gate`%s on %s (a ruleset or branch protection), "
                     "with the branch up to date, so the head commit is what is judged."
                     % (", `tamper-guard` and `pr-body`" if m["tamper_guard_lint"] == "github"
                        else "", base))
    else:
        if m["required_checks"] == "elsewhere":
            steps.append("In the host, run `python scripts/check.py` in a pipeline on every "
                         "change and require it before merging into %s (protected branch with "
                         "passing pipelines, merge checks or a build-validation policy)." % base)
        steps.append("Until the host enforces it, merge into %s only on `python scripts/ready.py "
                     "--body FILE` exit 0, and write down that merges go through it." % base)
    if m["tamper_guard_lint"] == "github":
        steps.append("Create the label `gate-change-approved` and apply it yourself, only after "
                     "reading a flagged gate change; workers never apply it.")
    else:
        if m["tamper_guard_lint"] == "elsewhere":
            steps.append("In the host, add required pipeline jobs that run "
                         "`python scripts/tamper_guard.py --base <target>` and "
                         "`python scripts/pr_body_lint.py <description file>`.")
        steps.append("Approve a flagged gate change by tagging its head commit yourself: "
                     "`git tag gate-change-approved/<full commit id> <commit>` (sign it with "
                     "`-s` where you can). Workers never create that tag.")
    if m["judge_protection"] == "github":
        steps.append("For G's 10: run pr-checks from the base branch (pull_request_target or a "
                     "required workflow) so a PR cannot rewrite its own judge.")
    elif m["judge_protection"] == "none":
        steps.append("For G's 10: keep a copy of scripts/ready.py, check.py, tamper_guard.py "
                     "and pr_body_lint.py together in one folder outside the repo, and run that "
                     "ready.py from the checkout, so a change cannot rewrite its own judge. "
                     "check.py's test steps still run the checkout's tests.")
    else:
        steps.append("For G's 10: keep the gate's pipeline definition in a protected project "
                     "or path the change cannot edit.")
    steps.append("Workers act under their own identity (%s), never yours."
                 % {"github": "a GitHub App", "elsewhere": "a bot user or service principal",
                    "none": "a separate OS user and git identity"}[m["worker_identity"]])
    return steps


# ----- main ---------------------------------------------------------------------------------

def run(args):
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        raise Failure(2, "%s is not a directory" % args.repo)
    check_top(repo, args.repo)
    if not 1 <= args.rounds <= MAX_ROUNDS:
        raise Failure(2, "--rounds must be 1 to %d" % MAX_ROUNDS)
    profile = resolve_profile(repo, args.profile)[0]
    # Before the stack: with nothing committed, no tracked file can tell it.
    if not git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False):
        raise Failure(3, "%s has no commits; commit the project first" % repo)
    resolve_stack(args.stack, tracked_files(repo))
    base = resolve_base(repo, args.base, args.branch)
    base_ref = "refs/heads/%s" % base
    base_commit = git(repo, "rev-parse", base_ref)
    if args.branch == base:
        raise Failure(2, "--branch must differ from the default branch %s" % base)
    if tracked_changes(repo):
        raise Failure(3, "uncommitted changes to tracked files; commit or stash them first:\n%s"
                      % "\n".join(tracked_changes(repo)))
    absent = [f for f in tracked_files(repo) if not os.path.lexists(str(repo / f))]
    if absent:  # and git calls none of them changed: a sparse checkout
        raise Failure(3, "%d tracked files are not on disk (a sparse checkout?), such as %s; run "
                         "`git sparse-checkout disable` first" % (len(absent), absent[0]))

    print("box-bootstrap: %s, profile %s (%s), stack python" % (
        repo.name, profile["name"], ", ".join("%s %s" % kv
                                              for kv in profile["mechanisms"].items())))
    switched, undo = switch_branch(repo, base, args.branch)
    print("Branch: %s; %s stays at %s" % (switched, base, base_commit[:12]))
    print("To undo: %s" % ", then ".join("`%s`" % command for command in undo))
    resolve_profile(repo, profile["name"])  # an existing branch may record another profile
    write_choice = profiles.chosen(repo) is None
    if write_choice and git(repo, "check-ignore", "-q", "--", profiles.CHOICE,
                            check=False) is not None:
        write_choice = False
        print("%s is ignored by git, so the profile is not recorded: pass --profile each time"
              % profiles.CHOICE)
    items, pr_template = plan(profile)
    vals = values(profile, base, repo.name, pr_template)
    stuck = {}
    for n in range(1, args.rounds + 1):
        found = present(repo, profile, evidence(repo), base)
        missing = [i for i in items if not found[i[0]][0]]
        if not missing and (not write_choice or profiles.chosen(repo)):
            print("Round %d: box-audit finds every item" % n)
            break
        writes, stuck = build(repo, items, found, vals)
        if write_choice and not profiles.chosen(repo):
            writes[profiles.CHOICE] = profile["name"] + "\n"
        written = sorted(writes)
        if not written:
            print("Round %d: nothing left that bootstrap can write" % n)
            break
        check_targets(repo, written)
        commit_round(repo, writes, "box-bootstrap round %d: %s\n\n%s" % (
            n, ", ".join(i[0] for i in missing) or "record the profile",
            "\n".join("- %s" % w for w in written)))
        print("Round %d: missing %s; wrote %s; committed %s" % (
            n, ", ".join(i[0] for i in missing) or "nothing", ", ".join(written),
            git(repo, "rev-parse", "--short=12", "HEAD")))
        for key in [i[0] for i in missing if "; " in found[i[0]][1]]:  # it names what was there
            print("  %s: %s" % (key, found[key][1]))
    found = present(repo, profile, evidence(repo), base)
    if git(repo, "rev-parse", base_ref) != base_commit:
        raise Failure(3, "the default branch %s moved during the run" % base)

    print("\nItems, as box-audit's collectors find them:")
    for key, dim, text, _ in items:
        ok, why = found[key]
        print("  [%s] %s  %s%s" % ("x" if ok else " ", dim, text,
                                   "" if ok else "  -- MISSING: %s" % stuck.get(key, why)))
    for rel in kept(repo, items, vals):
        print("Kept, not bootstrap's: %s (box-audit goes by its name; read what it does)" % rel)
    print("\nFill in before relying on them: AGENTS.md, docs/, .agents/skills/verify/SKILL.md "
          "and docs/disposable-instance.md hold `<...>` placeholders where bootstrap created "
          "them.")
    print("\nTrack record bootstrap cannot create:")
    for line in TRACK_RECORD:
        print("  - %s" % line)
    print("\nOwner steps (bootstrap does none of these):")
    for line in owner_steps(profile, base):
        print("  - %s" % line)
    missing = [key for key, _, _, _ in items if not found[key][0]]
    if missing:
        print("\nBOOTSTRAP_INCOMPLETE: %s" % ", ".join(missing))
        return 1
    print("\nBOOTSTRAP_DONE: every repo-level item bootstrap can create is present on %s"
          % args.branch)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a Python repo's missing box items on a "
                                             "branch.")
    ap.add_argument("repo")
    ap.add_argument("--profile")
    ap.add_argument("--stack")
    ap.add_argument("--base")
    ap.add_argument("--branch", default="box-bootstrap")
    ap.add_argument("--rounds", type=int, default=MAX_ROUNDS)
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # a repo's name may not fit the terminal's encoding
    try:
        return run(args)
    except Failure as exc:
        print("bootstrap.py: %s" % exc, file=sys.stderr)
        return exc.code
    except OSError as exc:
        print("bootstrap.py: %s" % exc, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
