"""Run one agent session for skill-eval: isolated, in a scratch workspace, with one version of the
skill installed, under a cost cap; then read what it did and grade the deterministic checks.
Stdlib only. Imported by skill_eval.py; it has no command line of its own.

Isolation is box-audit's (../../box-audit/scripts/judge.py): the session gets a new empty home
holding only the skill under test and any --copy-home login, a new working directory holding only
the task's fixture files, and an environment reduced to judge.py's allowlist plus --keep-env.
Both are deleted afterwards. It isolates startup context; it is not a filesystem sandbox.

A profile (JSON, see ../profiles/) says how to drive one agent CLI:
  command      argv (a list of strings) for a non-interactive session that reads the prompt on
               stdin
  budget_args  argv appended with {budget} filled in: the CLI's own per-session spend cap
               (required)
  model_args   appended with {model} when a model is given
  allow_args   appended with {allow}, the task's allowed tools joined by allow_join (default ",")
  default_allow  tools allowed when a task names none
  judge_args   appended for judge sessions (for example, no tools)
  skills_dir   where the CLI looks for user skills, relative to its home
  result       {"match": {...}, "field": "a.b"}: the event holding the final reply, or "stdout"
  cost         the event holding the session's spend in USD (required); a value that is not a
               finite, nonnegative number counts as unreadable
  commands     list of event specs whose field is a shell command the agent asked to run, each
               with "id": the field holding the request's ID
  command_results  {"match", "id", "output", "error", "denied"}: the event holding a request's
               result, joined to it by ID. A true "error" field means the command ran and failed;
               output matching the "denied" regex means it never ran. Required with commands: a
               request is not an execution.
  command_denials  list of event specs whose field is the ID of a request that was refused
  skill_used   list of event specs that show the skill was picked; "contains" (default "{skill}")
               must appear in the field

load_profile reports a profile that is not a JSON object, lacks a required field, gives
`command` or `budget_args` as anything but a list of strings, or holds a lone surrogate, which
UTF-8 cannot encode, in any text or key; skill_eval.py then exits 2 before any session starts.

Events are the JSON objects in the CLI's stdout (one document, or one per line), searched at any
depth; a document nested more than JSON_DEPTH (100) levels deep is not read. When several match,
the last one wins for result and cost.

Each command in a record has a status: "ran", "failed" (ran, and its result was an error), "denied"
(refused, never ran) or "no result". command_run counts only commands that ran (or ran and
failed); command_not_run fails on any request, refused or not.

The run folder and the workspace are opened as folder handles before the session. Every read
after it goes through those handles, one folder at a time with no link followed: the file
checks, the snapshot and the fixture diffs. exit_zero starts inside the workspace from its
handle (fchdir), never by its path. The agent runs in its own process group, ended when it
returns or times out, or when the run is stopped (box/lib/live.py). The snapshot walks folders
without recursion, down to MAX_DEPTH (64) levels: a folder below that is named as "(too deep, not
read)" and no file check under it passes. It holds one handle per level of the path it is on, so
at most MAX_DEPTH besides the workspace's.
A name that is not valid UTF-8 is shown with the bad bytes escaped (\\xff).

Every read is capped by the file's size (fstat) before it starts, and never reads more than one
byte past the cap. A file check reads up to CHECK_LIMIT (1 MiB): a larger file fails the check
with "is too large", as a folder too deep does. The snapshot reads up to SNAPSHOT_LIMIT
(FILE_LIMIT * 4 + 1 bytes, or a fixture's own length if longer) and names a larger file as
"(too large, not read)"; the fixture diffs name a fixture over CHECK_LIMIT the same way.

The snapshot for the judge reads only regular files. A link, named pipe, socket or device the
session left is listed by name as "(link, not read)" or "(special file, not read)", never opened
or followed; so is a link to a folder, and a folder it cannot list is named as "(folder, could
not be listed)". Only an OSError with errno EMFILE, ENFILE or ENOMEM (no file handle or memory
left) raised while grading the checks or taking the snapshot, at any open, listing or exit_zero
start, makes the record infra (see report.py), unless the session had already failed or the
harness's limits are found lowered (below); after one while grading, every check is undecided.
Any other error there (MemoryError, ValueError, KeyError, RecursionError, another OSError)
counts against the version: the check it was grading fails with "grading error: <type>" (every
check, if it left grade() itself), and one in the snapshot adds a failed check "snapshot" with
"snapshot error: <type>". Of the agent's own process, only an OSError from starting it (Popen)
is infra, "could not start"; one while reading its output (communicate()) is the session's,
"the session's output could not be read". The fixture diffs
and the file checks read the same way: a fixture path that is, or sits under, a link is not
read (the snapshot names the link), and a file check on it fails with "is a symlink"; one under
a folder that cannot be opened fails.

The skill folder under test is copied with its links kept as links. A link whose copy would not
stay inside the copy (an absolute target, one with a drive or root, a relative one that climbs
above the folder, or one that resolves outside it) stops the session before it starts, as infra,
naming the link.

A session that renames its workspace folder, or the run folder above it, and leaves something
else in its place is caught by comparing the device and inode at each path with the handle's,
after the session, before each exit_zero, and after the reads, so a process the session left
running is caught too; a swap after the last comparison changes nothing read, since every read
went through the handles. Nothing in that place is read, no check passes, and the record's error
names the folder: the session failed, so a replaced folder counts against its version.

The agent runs as the harness's user, so it can lower the harness's own resource limits
(prlimit), and the harness, or a later session, would then fail as if it had run out. The limits
read are every RLIMIT_* the platform has (LIMITS; none on Windows). skill_eval.py reads them once,
before the first session: the run's baseline (`baseline`; without one, session() reads its own
when it begins). Each is set to what it is before it is read, since macOS shows a hard limit above
what a user may have and cuts it at the first set (harness_limits()). session() compares the limits with it before the setup and again just before the
agent starts. A lower one there was lowered while no session ran: a lowered soft limit is put back
and the session runs; a lowered hard limit, or a lowered limit with the setup failing, gives
not_started(), a record holding "between", never infra. The limits are compared again right after
the session's process group is stopped and after the reads, before any error there is taken as
infra. A soft or hard limit lower than the baseline there fails the session: every check fails,
nothing is shown, and the error names the limit ("the session lowered the harness's RLIMIT_NOFILE
soft limit"), not infra. Each lowered soft limit is put back as far as the hard limit allows. The
harness does not raise a lowered hard limit: the record's "stop" says so and skill_eval.py stops
the run. The agent starts with the harness's limits just after the check before it starts, with
no preexec_fn (no Python code runs in its child before exec); each exit_zero command is given
the baseline's limits (child_start(), as far as the hard limits allow). Both start with
SIGXCPU's default action: skill_eval.py catches it, and a caught signal is reset on exec. A
limit lowered and put back between two reads is not seen; one lowered between the last read
before the agent starts and its start counts as the session's.

The isolation is not a filesystem sandbox. A process the session left that escaped its process
group (setsid) and changes another run's folder is out of scope: the other run may be graded on
files it changed, or failed as if it had replaced its own folder.

Where folder handles are missing (handles_ok(): Windows), or the file system reports inode 0,
the workspace cannot be checked: the record's error is "workspace not checked: work (...)", it
is infra and its checks are undecided. Both are found before the agent starts, so no session
runs.

Budgets are whole cents, at least 0.01 USD (usd()): the CLI is given two decimals, so the amount
reserved, passed and recorded is the same number.
"""
import sys
# Before any other import: box/lib gets no bytecode beside the helpers.
sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

# box/lib, in the checkout this file sits in, holds the helpers box scripts share (issue #36).
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib"))

import contextlib  # noqa: E402
import difflib  # noqa: E402
import errno  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from decimal import Decimal, InvalidOperation  # noqa: E402

try:
    import resource  # noqa: E402
except ImportError:  # Windows: no resource limits to read
    resource = None

import isolation as iso  # noqa: E402  box-audit's isolation: empty home, reduced env, safe work root
from live import Live  # noqa: E402
import paths  # noqa: E402  link detection and containment, shared with box-audit

PREFIX = "skill-eval-run-"
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".pytest_cache", ".venv"}
FILE_LIMIT = 4000   # characters of each changed file shown to the judge
FILES_SHOWN = 20
LINK, SPECIAL = "(link, not read)", "(special file, not read)"
UNREADABLE = "(unreadable, not read)"
FOLDER, UNSEEN = "(folder, not read)", "(could not be checked, not read)"
UNLISTED = "(folder, could not be listed)"
TOO_DEEP, TOO_LARGE = "(too deep, not read)", "(too large, not read)"
MAX_DEPTH = 64  # folder levels below the workspace that are read; see _walk
CHECK_LIMIT = 1 << 20  # bytes a file check reads; a larger file fails it, "is too large"
SNAPSHOT_LIMIT = FILE_LIMIT * 4 + 1  # bytes the snapshot reads: FILE_LIMIT characters of UTF-8
WHY = {LINK: "is a symlink", SPECIAL: "is not a regular file", UNREADABLE: "could not be read",
       UNSEEN: "could not be checked", TOO_DEEP: "is too deep", TOO_LARGE: "is too large"}
# The only errors after the session that are the harness's (infra): no file handle or memory
# left for an open, a listing or a command. Every other error counts against the version.
HARNESS_ERRNOS = frozenset((errno.EMFILE, errno.ENFILE, errno.ENOMEM))


def _platform_limits():
    """Every RLIMIT_* this platform has, one name per limit (an alias, such as RLIMIT_OFILE for
    RLIMIT_NOFILE, shares its number and is left out); none on Windows."""
    names, seen = [], set()
    for name in sorted(n for n in dir(resource) if n.startswith("RLIMIT_")) if resource else ():
        if getattr(resource, name) not in seen:
            seen.add(getattr(resource, name))
            names.append(name)
    return tuple(names)


# The harness's own limits that a session, running as the same user, can lower (prlimit) to make
# the harness, or a later session, fail: every one the platform has, read before the run and
# compared before and after each session.
LIMITS = _platform_limits()
LOWERED = "the session lowered the harness's %s"
BETWEEN = "a limit of the harness's was lowered between sessions (%s)"
NOT_CHECKED = "workspace not checked: %s (%s)"
NO_HANDLES = "this platform cannot read a folder through a handle"
NO_INODE = "the file system reports no inode for it"
# Non-blocking, so a named pipe swapped in after the type check cannot block the open; no
# following at the last component, where the platform has O_NOFOLLOW (Windows has not; there the
# session's workspace is not read at all, see handles_ok); binary on Windows. Every open after
# the session is relative to a folder handle, so no folder on the way is followed either.
READ_FLAGS = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
              | getattr(os, "O_BINARY", 0))
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | paths.DIRECTORY | paths.NOFOLLOW
OUTPUT_LIMIT = 1500  # characters of each command's output kept, from the end
EXECUTED = ("ran", "failed")
CENT = Decimal("0.01")
JSON_DEPTH = 100  # levels of an event that is read; a recursive look at one takes far more
CHECK_TIMEOUT_MAX = 3600  # seconds a check may give its command, at most
SURROGATE = re.compile("[\ud800-\udfff]")
CHECKS = {
    "file_exists": ("path",), "file_absent": ("path",), "file_unchanged": ("path",),
    "file_contains": ("path", "pattern"), "file_not_contains": ("path", "pattern"),
    "output_contains": ("pattern",), "output_not_contains": ("pattern",),
    "command_run": ("pattern",), "command_not_run": ("pattern",),
    "exit_zero": ("command",),
}


def strings(value):
    return isinstance(value, list) and all(isinstance(a, str) for a in value)


def lone_surrogates(where, value):
    """A problem for each field of the JSON object `value` (each entry of its `files`) that holds
    a lone surrogate in any text or key: UTF-8 cannot encode it, so no session can be sent it."""
    out = []
    for key, v in value.items():
        entries = ([("`files` entry %s" % name, [name, text]) for name, text in v.items()]
                   if key == "files" and isinstance(v, dict) else [("`%s`" % key, [key, v])])
        out += ["%s%s holds a lone surrogate" % (where, name) for name, held in entries
                if SURROGATE.search(json.dumps(held, ensure_ascii=False))]
    return out


def load_profile(path):
    """Return (profile, problems)."""
    try:
        profile = json.loads(Path(path).read_text(encoding="utf-8"))
        problems = lone_surrogates("profile ", profile) if isinstance(profile, dict) else []
    except (OSError, ValueError, RecursionError) as e:
        return None, ["profile %s: %s" % (path, e)]
    if not isinstance(profile, dict):
        return None, ["profile %s: must be a JSON object" % path]
    for key in ("command", "budget_args", "skills_dir", "result", "cost"):
        if not profile.get(key):
            problems.append("profile lacks `%s`" % key)
    for key in ("command", "budget_args"):
        if profile.get(key) and not strings(profile[key]):
            problems.append("profile `%s` must be a non-empty list of strings" % key)
    budget_args = profile.get("budget_args") or []
    if strings(budget_args) and "{budget}" not in " ".join(budget_args):
        problems.append("profile budget_args has no {budget}: every session needs a cost cap "
                        "the CLI enforces")
    for key in ("result", "cost"):
        spec = profile.get(key)
        if spec and spec != "stdout" and not (isinstance(spec, dict) and spec.get("field")):
            problems.append("profile `%s` must be \"stdout\" or {\"match\": ..., \"field\": ...}"
                            % key)
    if profile.get("cost") == "stdout":
        problems.append("profile `cost` must name an event field: spend cannot be read from text")
    if profile.get("commands"):
        results = profile.get("command_results")
        if not (isinstance(profile["commands"], list)
                and all(isinstance(c, dict) and c.get("id") for c in profile["commands"])
                and isinstance(results, dict) and results.get("id")):
            problems.append("profile `commands` need an `id` and `command_results` with an `id`: "
                            "a request is not an execution")
        elif results.get("denied"):
            try:
                re.compile(results["denied"])
            except Exception as e:  # noqa: BLE001  OverflowError and RecursionError among others
                problems.append("profile `command_results.denied` is not a regex: %s" % e)
    # A problem may quote a lone surrogate from the profile: escaped, so any stream can print it.
    return profile, [p.encode("utf-8", "backslashreplace").decode("utf-8") for p in problems]


def usd(value):
    """A budget as a float of whole cents, or raise ValueError. One normalized value is used for
    the reservation, the CLI's argument, the record and the charge when spend is unreadable."""
    try:
        d = Decimal(str(value).strip())
        if not d.is_finite() or d < CENT or not math.isfinite(float(d)):
            raise ValueError("%r: must be a finite amount of at least 0.01 USD" % (value,))
        if d != d.quantize(CENT):
            raise ValueError("%r: use whole cents; the agent CLI is given two decimals" % (value,))
    except InvalidOperation:
        raise ValueError("%r is not an amount in USD" % (value,))
    return float(d.quantize(CENT))


def cost_ok(value):
    """True for a spend a session may report: a finite, nonnegative number."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def rel_ok(path):
    p = Path(path)
    return (bool(path) and "\0" not in path and not p.is_absolute() and ".." not in p.parts
            and not p.drive)


def harness_error(e):
    """True for an OSError with errno EMFILE, ENFILE or ENOMEM (no file handle or memory left).
    One raised while grading or taking the snapshot makes the record infra, unless the session
    had already failed or limits_lowered() finds a limit the session lowered. Any other error
    there counts against the version."""
    return isinstance(e, OSError) and e.errno in HARNESS_ERRNOS


def harness_limits():
    """{name: (soft, hard)}: the harness's own limits, every one in LIMITS (none on Windows).
    skill_eval.py reads them once, before the first session: the run's baseline, which
    limits_lowered() compares with and child_start() gives each exit_zero command. Each limit is
    set to what it is and then read again: macOS shows a hard limit above what a user may have,
    and cuts it whenever the limit is set, so putting a soft limit back would lower the hard one.
    A limit that cannot be set stays as read."""
    out = {}
    for name in LIMITS:
        which = getattr(resource, name)
        with contextlib.suppress(OSError, ValueError):
            out[name] = resource.getrlimit(which)
            resource.setrlimit(which, out[name])
            out[name] = resource.getrlimit(which)
    return out


def _amount(value):
    return math.inf if value == resource.RLIM_INFINITY else value


def limits_lowered(before, text=LOWERED):
    """(why, hard) when a soft or hard limit in `before` (harness_limits()) is now lower, else
    None. The agent runs as the harness's user, so it can lower them, and the harness would then
    fail as if it had run out. `why` is `text` naming each lowered limit: LOWERED, the session
    failed, or BETWEEN, found when no session was running. `hard` is True when a hard limit was
    lowered, which the harness does not raise again. Each lowered soft limit is put back
    (setrlimit), as far as the hard limit now allows. Needs no file handle."""
    lowered, hard = [], False
    for name, (soft0, hard0) in sorted(before.items()):
        which = getattr(resource, name)
        try:
            soft1, hard1 = resource.getrlimit(which)
        except (OSError, ValueError):
            continue
        low = [kind for kind, now, then in (("soft", soft1, soft0), ("hard", hard1, hard0))
               if _amount(now) < _amount(then)]
        if not low:
            continue
        hard = hard or "hard" in low
        lowered.append("%s %s" % (name, "soft and hard limits" if len(low) == 2
                                  else low[0] + " limit"))
        if "soft" in low:
            back = soft0 if _amount(soft0) <= _amount(hard1) else hard1
            try:
                resource.setrlimit(which, (back, hard1))
            except (OSError, ValueError):
                pass
    if not lowered:
        return None
    return text % ", ".join(lowered), hard


def child_start(before):
    """What exit_zero's preexec_fn runs: it gives the command the limits in `before` (the run's
    baseline), as far as the hard limits now allow, and SIGXCPU's default action; None when there
    are none to give (Windows, where preexec_fn does not exist)."""
    if not before:
        return None

    def start():
        for name, (soft, hard) in before.items():
            which = getattr(resource, name)
            try:
                resource.setrlimit(which, (soft, hard))
            except (OSError, ValueError):
                with contextlib.suppress(OSError, ValueError):
                    hard1 = resource.getrlimit(which)[1]
                    resource.setrlimit(which, (soft if _amount(soft) <= _amount(hard1)
                                               else hard1, hard1))
        if hasattr(signal, "SIGXCPU"):
            signal.signal(signal.SIGXCPU, signal.SIG_DFL)
    return start


def not_started(record, lowered):
    """The record of a session that did not start because a limit was lowered while no session
    ran (limits_lowered(..., BETWEEN)): not the session's, and not an outage. It holds "between":
    skill_eval.py stops the run and does not keep the record."""
    record.update(error="not started: %s" % lowered[0], infra=False, between=lowered[0])
    return record


def limits_failed(record, checks, lowered):
    """The record of a session that lowered the harness's limits: it failed, every check fails
    and the error names the limits. A lowered hard limit also sets record["stop"]: skill_eval.py
    stops the run, as no later session would have the limits this one started with."""
    why, hard = lowered
    if hard:
        record["stop"] = "%s, which the harness does not raise again" % why
    return folders_failed(record, checks, why, False)


def grading_error(c, e, stage="grading"):
    """A failed check naming the error that `stage` raised: it counts against the version."""
    return {"check": check_name(c) if c else stage, "pass": False,
            "detail": "%s error: %s" % (stage, type(e).__name__)}


def argv_for(profile, model=None, budget=None, allow=None, judge=False):
    def fill(args, **values):
        out = []
        for a in args:
            for k, v in values.items():
                a = a.replace("{%s}" % k, v)
            out.append(a)
        return out
    argv = list(profile["command"])
    argv += fill(profile["budget_args"], budget="%.2f" % usd(budget))
    if model:
        argv += fill(profile.get("model_args", []), model=model)
    if judge:
        argv += list(profile.get("judge_args", []))
    else:
        tools = allow if allow else profile.get("default_allow")
        if tools and profile.get("allow_args"):
            argv += fill(profile["allow_args"], allow=profile.get("allow_join", ",").join(tools))
    return argv


def shallow(doc):
    """Whether a JSON document is nested at most JSON_DEPTH levels deep."""
    level = [doc]
    for _ in range(JSON_DEPTH + 1):
        level = [v for x in level if isinstance(x, (dict, list))
                 for v in (x.values() if isinstance(x, dict) else x)]
        if not level:
            return True
    return False


def events(stdout):
    """Every JSON object in stdout, at any depth, in document order. A document that is not
    shallow() is not read, like one that is no JSON."""
    docs = []
    try:
        docs = [json.loads(stdout)]
    except (ValueError, RecursionError):
        for line in stdout.splitlines():
            line = line.strip()
            if line[:1] in ("{", "["):
                try:
                    docs.append(json.loads(line))
                except (ValueError, RecursionError):
                    pass
    found, stack = [], [doc for doc in reversed(docs) if shallow(doc)]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            found.append(x)
            stack.extend(reversed(list(x.values())))
        elif isinstance(x, list):
            stack.extend(reversed(x))
    return found


def field(obj, dotted):
    for part in dotted.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def matching(evts, spec):
    """The events matching every spec["match"] item."""
    match = spec.get("match", {})
    return [e for e in evts if all(field(e, k) == v for k, v in match.items())]


def picked(evts, spec):
    """Values of spec["field"] in the events matching every spec["match"] item."""
    return [v for v in (field(e, spec["field"]) for e in matching(evts, spec)) if v is not None]


def text_of(value):
    """A tool result's content as text: a string, or the text parts of a list of blocks."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(text_of(v.get("text") if isinstance(v, dict) else v) for v in value)
    return json.dumps(value)


def read_commands(evts, profile):
    """[{"command", "status", "output"}]: each shell command requested, joined to its result."""
    spec = profile.get("command_results") or {}
    results = {}
    if spec.get("id"):
        for e in matching(evts, spec):
            results[str(field(e, spec["id"]))] = e
    denied = {str(v) for s in profile.get("command_denials", []) for v in picked(evts, s)}
    out = []
    for s in profile.get("commands", []):
        for e in matching(evts, s):
            command = field(e, s["field"])
            if command is None:
                continue
            rid = str(field(e, s["id"])) if s.get("id") else None
            res = results.get(rid)
            output = text_of(field(res, spec["output"])) if res and spec.get("output") else ""
            if rid in denied or (res and spec.get("denied")
                                 and re.search(spec["denied"], output)):
                status = "denied"
            elif res is None:
                status = "no result"
            elif spec.get("error") and field(res, spec["error"]):
                status = "failed"
            else:
                status = "ran"
            out.append({"command": str(command), "status": status,
                        "output": output[-OUTPUT_LIMIT:]})
    return out


def read_session(stdout, profile, skill):
    """(result text or None, cost or None, commands, skill_used or None) from a session's stdout."""
    evts = events(stdout)
    if profile["result"] == "stdout":
        result = stdout if stdout.strip() else None
    else:
        values = [v for v in picked(evts, profile["result"]) if isinstance(v, str)]
        result = values[-1] if values else None
    costs = picked(evts, profile["cost"])
    cost = float(costs[-1]) if costs and cost_ok(costs[-1]) else None
    commands = read_commands(evts, profile)
    used = None
    if profile.get("skill_used"):
        used = False
        for spec in profile["skill_used"]:
            needle = spec.get("contains", "{skill}").replace("{skill}", skill)
            if any(needle in str(v).replace("\\", "/") for v in picked(evts, spec)):
                used = True
    return result, cost, commands, used


def grade(checks, work, result, commands, env=None, has_commands=True, files=None, guard=None,
          start=None, live=None):
    """One {"check", "pass", "detail"} per check. pass is None when it cannot be decided. An
    error grading a check fails it ("grading error: ValueError"), except harness_error(), which
    is raised: the caller makes the record infra.
    `commands` are read_commands() entries; `files` are the task's fixtures. `work` is a folder
    handle or a path, opened only when a check needs the workspace. `guard`, when given, returns
    why the workspace is no longer the session's, or None; exit_zero does not run while it says
    so. `start`, when given (child_start()), also runs in exit_zero's child before the command,
    and `live` is the run's Live (box/lib/live.py), which ends the command with the run."""
    with contextlib.ExitStack() as stack:
        top = []

        def folder():
            if not top:
                top.append(stack.enter_context(held(work)))
            return top[0]

        out = []
        for c in checks:
            try:
                out.append(_grade_one(c, folder, result, commands, env, has_commands, files,
                                      guard, start, live))
            except Exception as e:  # noqa: BLE001  the version's, unless the harness ran out
                if harness_error(e):
                    raise
                out.append(grading_error(c, e))
        return out


def _grade_one(c, folder, result, commands, env, has_commands, files, guard, start=None,
               live=None):
    kind, ok, detail = c["type"], None, ""
    if kind.startswith("file_"):
        # A link at the path or above it is never followed: the check fails and says so.
        data, why = read_under(folder(), c["path"])
        gone = data is None and why in (None, FOLDER)
        detail = WHY.get(why, "")
    if kind == "file_unchanged":
        before = (files or {}).get(c["path"])
        if gone:
            ok, detail = False, "deleted"
        elif data is None:
            ok = False
        else:
            ok = before is not None and data == before.encode("utf-8")
            detail = "" if ok else "changed"
    elif kind == "file_exists":
        ok = data is not None or why == UNREADABLE
        detail = "" if ok else detail
    elif kind == "file_absent":
        ok = data is None and why is None
    elif kind in ("file_contains", "file_not_contains"):
        if gone:
            ok, detail = kind == "file_not_contains", "no such file"
        elif data is None:
            ok = False
        else:
            # As text, with newlines read the way open() in text mode reads them.
            text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace(
                "\r", "\n")
            found = re.search(c["pattern"], text, re.M) is not None
            ok = found if kind == "file_contains" else not found
    elif kind in ("output_contains", "output_not_contains"):
        found = re.search(c["pattern"], result or "", re.M) is not None
        ok = found if kind == "output_contains" else not found
    elif kind in ("command_run", "command_not_run"):
        if has_commands:
            hits = [cmd for cmd in commands if re.search(c["pattern"], cmd["command"])]
            if kind == "command_run":
                ok = any(cmd["status"] in EXECUTED for cmd in hits)
                detail = "" if ok or not hits else "requested, never ran: %s" % ", ".join(
                    sorted({cmd["status"] for cmd in hits}))
            else:
                ok = not hits
        else:
            detail = "the profile cannot see commands"
    elif kind == "exit_zero":
        argv = [sys.executable if a == "{python}" else a for a in c["command"]]
        moved = guard() if guard else None
        if moved:
            ok, detail = False, moved
        else:
            fd = folder()

            def enter():
                # Into the workspace through its handle, never by its path: a folder put in
                # its place is not where the command runs. With the run's limits (child_start).
                os.fchdir(fd)
                if start is not None:
                    start()

            try:
                p = (live or Live()).run(argv, preexec_fn=enter, env=env, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE,
                                         timeout=int(c.get("timeout", 120)))
                ok, detail = p.returncode == 0, "exit %d" % p.returncode
            except (OSError, subprocess.SubprocessError) as e:  # TimeoutExpired too
                if harness_error(e):
                    raise
                ok, detail = False, type(e).__name__
    return {"check": check_name(c), "pass": ok, "detail": detail}


def check_name(c):
    return c.get("name") or "%s %s" % (c["type"], c.get("path") or c.get("pattern")
                                       or " ".join(c.get("command", [])))


def handles_ok():
    """True where every read after the session can go through folder handles: a folder opened
    without following a link (O_DIRECTORY, O_NOFOLLOW), entries looked at and opened relative to
    it, a folder listed from its handle, and a command started inside it (fchdir). Windows has
    none of these, so there the workspace is not checked and the run is infra."""
    return bool(paths.DIRECTORY and paths.NOFOLLOW and hasattr(os, "fchdir")
                and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
                and os.listdir in os.supports_fd)


def open_folder(name, dir_fd=None, st=None):
    """A handle for folder `name` (relative to `dir_fd` when given), never through a link. With
    `st`, the folder opened must be the one that stat described. Raises OSError."""
    fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    try:
        got = os.fstat(fd)
        if not stat.S_ISDIR(got.st_mode) or (
                st is not None and (got.st_dev, got.st_ino) != (st.st_dev, st.st_ino)):
            raise OSError("%s changed between its look and its open" % name)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def held(work):
    """`work` as a folder handle: a handle is used as given (and left open), a path is opened."""
    if isinstance(work, int):
        yield work
        return
    fd = open_folder(str(work))
    try:
        yield fd
    finally:
        os.close(fd)


def identity(fd):
    """(device, inode) of the folder a handle holds."""
    st = os.fstat(fd)
    return st.st_dev, st.st_ino


def same_folder(path, before):
    try:
        st = os.lstat(str(path))
    except OSError:
        return False
    return (not paths.is_link_stat(st) and stat.S_ISDIR(st.st_mode)
            and (st.st_dev, st.st_ino) == before)


def no_inode(root, work, ids):
    """Before the session: why the folders cannot be told apart (a file system that reports
    inode 0 for a handle or a path), or None. Afterwards inode 0 at a path is only a mismatch."""
    for path in (root, work):
        try:
            if os.lstat(str(path)).st_ino == 0:
                return NOT_CHECKED % (work.name, NO_INODE)
        except OSError:
            pass
    if 0 in (ids[0][1], ids[1][1]):
        return NOT_CHECKED % (work.name, NO_INODE)
    return None


def folder_state(root, work, ids):
    """(why, False) when the run or workspace folder at its path is no longer the one held open
    since before the session, else None. A session can rename either and leave a link or
    another folder in its place: the folder was replaced, its own doing."""
    if not same_folder(root, ids[0]):
        return "the run folder was replaced: <run>", False
    if not same_folder(work, ids[1]):
        return "the workspace folder was replaced: %s" % work.name, False
    return None


def remove_run(root, work_root, ids, pin):
    """Delete the run folder, also when the session renamed it within work_root and left a link
    or another entry under its name. `pin` holds the folder open, so its inode is not reused."""
    if ids is not None and ids[0][1] and not same_folder(root, ids[0]):  # no inode: no scan
        try:
            if paths.is_link(root) or root.is_file():
                os.unlink(str(root))
            for entry in os.listdir(str(work_root)):
                if same_folder(Path(work_root, entry), ids[0]):
                    shutil.rmtree(str(Path(work_root, entry)), ignore_errors=True)
        except OSError:
            pass
    shutil.rmtree(str(root), ignore_errors=True)
    if pin is not None:
        os.close(pin)


def _read_open(fd, limit=CHECK_LIMIT):
    """The bytes of open file `fd`, which must be a regular file of at most `limit` bytes, then
    close it. A larger one is TOO_LARGE, by its size before the read or, if it grew since, by
    the read itself: never more than limit + 1 bytes are read."""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, SPECIAL
        if st.st_size > limit:
            return None, TOO_LARGE
        chunks, left = [], limit + 1
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                return b"".join(chunks), None
            chunks.append(chunk)
            left -= len(chunk)
        return None, TOO_LARGE
    except OSError as e:
        if harness_error(e):
            raise
        return None, UNREADABLE
    finally:
        os.close(fd)


def read_regular(path, limit=CHECK_LIMIT):
    """(bytes, None) for a regular file, else (None, why it was not read): a link, a named pipe,
    a socket or a device is never opened or followed, so a session's leftovers cannot block or
    fail the snapshot. (None, None) when the entry has gone. By path: for files read
    before a session (SKILL.md); the workspace is read through read_at. Over `limit` bytes it is
    (None, TOO_LARGE)."""
    try:
        st = os.lstat(str(path))
        if paths.is_link_stat(st):  # a symlink, or on Windows any reparse point (a junction)
            return None, LINK
        if not stat.S_ISREG(st.st_mode):
            return None, SPECIAL
        fd = os.open(str(path), READ_FLAGS)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, LINK if os.path.islink(str(path)) else UNREADABLE
    return _read_open(fd, limit)


def look(dir_fd, name):
    """lstat of entry `name` in folder handle `dir_fd`."""
    return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)


def is_link_at(dir_fd, name):
    try:
        return paths.is_link_stat(look(dir_fd, name))
    except OSError:
        return False


def read_at(dir_fd, name, st, limit=CHECK_LIMIT):
    """read_regular() for entry `name` of folder handle `dir_fd`, which `st` (its lstat)
    describes: opened relative to the handle, never following a link. harness_error() is
    raised."""
    if paths.is_link_stat(st):
        return None, LINK
    if not stat.S_ISREG(st.st_mode):
        return None, SPECIAL
    try:
        fd = os.open(name, READ_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None, None
    except OSError as e:  # a link swapped in since the look is refused by O_NOFOLLOW
        if harness_error(e):
            raise
        return None, LINK if is_link_at(dir_fd, name) else UNREADABLE
    return _read_open(fd, limit)


def read_under(work, rel):
    """The file at relative path `rel` in workspace `work` (a folder handle or a path), reached
    one folder at a time from the handle and never through a link: (bytes, None), (None, LINK)
    when a step is a link, (None, FOLDER) when `rel` is a folder, (None, UNSEEN) when a step
    cannot be looked at or opened, (None, TOO_DEEP) when it sits in a folder more than MAX_DEPTH
    levels down (as the snapshot does not read it), (None, TOO_LARGE) for a file over CHECK_LIMIT
    bytes, and (None, None) when nothing is there (or a parent is not a folder). UNREADABLE means
    a regular file is there but could not be opened. It holds one handle at a time besides
    `work`'s. No file handle or memory left (harness_error(), at the copy of `work`'s handle or
    any open) is the harness's and is raised: the caller makes the record infra."""
    parts = Path(rel).parts
    if not parts:
        return None, None
    with held(work) as top:
        fd = None
        try:
            fd = os.dup(top)
            for i, part in enumerate(parts):
                try:
                    st = look(fd, part)
                except (FileNotFoundError, NotADirectoryError):
                    return None, None
                except OSError as e:
                    if harness_error(e):
                        raise
                    return None, UNSEEN
                if paths.is_link_stat(st):
                    return None, LINK
                if i == len(parts) - 1:
                    break
                if not stat.S_ISDIR(st.st_mode):
                    return None, None
                if i >= MAX_DEPTH:
                    return None, TOO_DEEP
                try:
                    nxt = open_folder(part, fd, st)
                except FileNotFoundError:
                    return None, None
                except OSError as e:  # a link swapped in since the look, or no permission
                    if harness_error(e):
                        raise
                    return None, LINK if is_link_at(fd, part) else UNSEEN
                os.close(fd)
                fd = nxt
            if stat.S_ISDIR(st.st_mode):
                return None, FOLDER
            return read_at(fd, parts[-1], st)
        finally:
            if fd is not None:
                os.close(fd)


def links_leaving(folder):
    """Relative paths of the links in `folder` (to files or folders, at any depth) whose copy
    would not stay inside the copy: an absolute target, a relative one that climbs above the
    folder on the way, or one that resolves outside it. An entry that cannot be checked counts
    as one."""
    root = Path(folder).resolve()
    out = []
    for top, dirs, files in os.walk(str(root)):
        for name in dirs + files:
            path = Path(top, name)
            try:
                leaves = paths.is_link(path) and (
                    climbs(path.parent.relative_to(root), os.readlink(str(path)))
                    or not paths.inside(path, root))
            except (OSError, RuntimeError):  # RuntimeError: a link loop, on older Pythons
                leaves = True
            if leaves:
                out.append(path.relative_to(root).as_posix())
    return sorted(out)


def climbs(where, target):
    """A link at folder `where` (relative to the skill folder) with this target is absolute, or
    climbs above the skill folder at some step."""
    # Path.anchor holds a drive, a root or a UNC share: from Python 3.13, Windows reads a target
    # with a root but no drive (\\docs) as not absolute, yet it still leaves the copy.
    if Path(target).anchor or os.path.isabs(target) or os.path.splitdrive(target)[0]:
        return True
    depth = len(Path(where).parts)
    for part in Path(target).parts:
        depth += -1 if part == os.pardir else 0 if part == os.curdir else 1
        if depth < 0:
            return True
    return False


def _show(shown, rel, data, why, fixtures):
    """Add one entry to the snapshot; False once it is full."""
    if data is None and why is None:
        return True
    if data is not None and fixtures.get(rel, None) is not None and fixtures[
            rel].encode("utf-8") == data:
        return True
    if len(shown) >= FILES_SHOWN:
        shown["..."] = "(more files not shown)"
        return False
    if data is None:
        shown[rel] = why
        return True
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = "(binary, %d bytes)" % len(data)
    shown[rel] = text if len(text) <= FILE_LIMIT else text[:FILE_LIMIT] + "\n(cut)"
    return True


def shown_name(name):
    """A name from a listing as the snapshot shows it: bytes that are not valid UTF-8 escaped
    (\\xff), so the record and the judge's prompt stay valid text."""
    return os.fsencode(name).decode("utf-8", "backslashreplace")


def _entries(fd, prefix, fixtures, shown, folders):
    """Show the entries of the folder held by handle `fd` in name order, and add each folder in
    it, as (name, lstat), to `folders`. Every entry is looked at and opened relative to the
    handle, never through a link. A file is read up to SNAPSHOT_LIMIT bytes (or a fixture's own
    length, if longer, so an unchanged fixture is still recognised); a larger one is TOO_LARGE.
    False once the snapshot is full. A listing error, and harness_error(), are raised."""
    for name in sorted(os.listdir(fd)):
        rel = prefix + shown_name(name)
        try:
            st = look(fd, name)
        except FileNotFoundError:
            continue
        except OSError as e:  # its folder lets it be listed, not looked at
            if harness_error(e):
                raise
            data, why = None, UNREADABLE
        else:
            if stat.S_ISDIR(st.st_mode) and not paths.is_link_stat(st):
                if name not in SKIP_DIRS:
                    folders.append((name, st))
                continue
            fixture = fixtures.get(rel)
            limit = max(SNAPSHOT_LIMIT, len(fixture.encode("utf-8")) if fixture else 0)
            data, why = read_at(fd, name, st, limit)
        if not _show(shown, rel, data, why, fixtures):
            return False
    return True


def _walk(top, fixtures, shown):
    """Snapshot the folder held by handle `top`: its entries in name order, then each folder in
    it, depth first, in the same order. Iterative, so a deep chain cannot exhaust the stack:
    folders down to MAX_DEPTH levels below `top` are read, and one below that is named as
    TOO_DEEP, not opened. It holds at most one handle per level of the path it is on (MAX_DEPTH
    at most, besides `top`, which the caller owns), never one per folder visited, and closes
    every handle it opened. A folder below `top` that cannot be listed is named as UNLISTED; an
    error listing `top`, and harness_error() anywhere, are raised. False once the snapshot is
    full."""
    folders = []
    if not _entries(top, "", fixtures, shown, folders):
        return False
    # (the handle opened for this level, None for top; its prefix; its folders not yet walked)
    stack = [(None, "", iter(folders))]
    try:
        while stack:
            owned, prefix, left = stack[-1]
            fd = top if owned is None else owned
            nxt = next(left, None)
            if nxt is None:
                stack.pop()
                if owned is not None:
                    os.close(owned)
                continue
            name, st = nxt
            rel = prefix + shown_name(name)
            if len(stack) > MAX_DEPTH:  # this folder is len(stack) levels below top
                if not _show(shown, rel, None, TOO_DEEP, fixtures):
                    return False
                continue
            try:
                sub = open_folder(name, fd, st)
            except FileNotFoundError:
                continue
            except OSError as e:  # a link swapped in since the look, or a folder it cannot open
                if harness_error(e):
                    raise
                why = LINK if is_link_at(fd, name) else UNLISTED
                if not _show(shown, rel, None, why, fixtures):
                    return False
                continue
            inner = []
            try:
                more = _entries(sub, rel + "/", fixtures, shown, inner)
            except OSError as e:  # opened, but cannot be listed
                os.close(sub)
                if harness_error(e):
                    raise
                if not _show(shown, rel, None, UNLISTED, fixtures):
                    return False
                continue
            except BaseException:
                os.close(sub)
                raise
            stack.append((sub, rel + "/", iter(inner)))
            if not more:
                return False
    finally:
        for owned, _prefix, _left in stack:
            if owned is not None:
                os.close(owned)
    return True


def snapshot(work, fixtures):
    """Files the session created or changed, as {path: text}, for the judge. `work` is a folder
    handle or a path. An entry that is not a regular file is listed by name as not read, and so
    is a folder that cannot be listed."""
    shown = {}
    with held(work) as fd:
        _walk(fd, fixtures, shown)
    return shown


def deletions(work, fixtures):
    """(fixture paths the session deleted, {path: unified diff}) for the deleted and changed
    fixtures, so the judge sees what went as well as what came. A fixture that is, or sits under,
    a link or a special file is not read: the snapshot names that entry instead. One under a
    folder that cannot be looked into, too deep, or over CHECK_LIMIT bytes is listed here by name
    as not read."""
    deleted, diffs = [], {}
    with held(work) as fd:
        for rel in sorted(fixtures):
            data, why = read_under(fd, rel)
            if data is None and why in (None, FOLDER):
                deleted.append(rel)
                after = ""
            elif data is None:
                if why not in (UNSEEN, TOO_DEEP, TOO_LARGE):
                    continue  # the snapshot names the link or special file
                # The snapshot cannot walk into that folder either: say so here.
                diffs[rel] = why
                continue
            else:
                if data == fixtures[rel].encode("utf-8"):
                    continue
                try:
                    after = data.decode("utf-8")
                except UnicodeDecodeError:
                    continue
            if len(diffs) < FILES_SHOWN:
                diff = "".join(difflib.unified_diff(
                    fixtures[rel].splitlines(True), after.splitlines(True), "before/" + rel,
                    "after/" + rel))
                diffs[rel] = diff if len(diff) <= FILE_LIMIT else diff[:FILE_LIMIT] + "\n(cut)"
    return deleted, diffs


def scrub(text, root):
    """Replace the run's temporary paths, which differ per run, with stable names."""
    if not text:
        return text
    for raw, name in ((root / "work", "."), (root / "home", "~"), (root, "<run>")):
        try:
            real = raw.resolve()
        except (OSError, RuntimeError):  # a link loop the session left; RuntimeError before 3.13
            real = raw
        for form in {str(raw), str(real), raw.as_posix(), real.as_posix()}:
            text = text.replace(form, name)
    return text


def agent_command(profile, env):
    """The path of the profile's command on the PATH in `env`, or None. The isolated environment
    keeps the harness's PATH, so skill_eval.py asks with os.environ before any session."""
    return shutil.which(profile["command"][0], path=env.get("PATH"))


def folders_failed(record, checks, why, infra):
    """The record of a session whose workspace is not read: every check fails (or, when the
    workspace could not be checked, is undecided), nothing in it is shown, and the error says
    why. A replaced folder is the session's own doing and counts against its version; a
    workspace that could not be checked is infra."""
    record.update(error=why, infra=infra, files={}, deleted=[], diffs={})
    record["checks"] = [{"check": check_name(c), "pass": None if infra else False, "detail": why}
                        for c in checks]
    return record


def interrupted(record, checks, why):
    """The record of a session that still ran or was being graded when the run was stopped. The
    owner ended it, not the version, so it is infra. What it spent stays."""
    return folders_failed(record, checks, why, True)


def session(profile, prompt, work_root, skill=None, skill_dir=None, files=None, checks=(),
            allow=None, model=None, budget=0.5, timeout=600, keep=(), copy=(), baseline=None,
            live=None):
    """Run one session and return its record. `copy` must already be checked. `baseline` is the
    run's harness_limits(), read before its first session (default: read now). A limit found
    lower than it before the agent starts was lowered while no session ran: a lowered soft limit
    is put back and the session runs; a lowered hard limit, or a lowered limit with the setup
    failing, gives not_started(), never infra. "cost_usd" is 0 until the agent has started; from
    then on it is what the session reports, None when that cannot be read (charged at the cap).
    `live` is the run's Live (box/lib/live.py): once it has ended, no agent starts, one that runs
    is killed, and the record is interrupted()."""
    files, live = files or {}, live or Live()
    record = {"exit": None, "timed_out": False, "seconds": 0.0, "cost_usd": 0.0, "result": None,
              "commands": [], "skill_used": None, "files": {}, "deleted": [], "diffs": {},
              "checks": [], "error": None, "infra": False}
    limits = harness_limits() if baseline is None else baseline

    def could_not_start(e):
        lowered = limits_lowered(limits, BETWEEN)
        if lowered:  # the setup ran out because a limit was lowered: not an outage
            return not_started(record, lowered)
        record.update(error="could not start: %s: %s" % (type(e).__name__, e), infra=True)
        return record

    lowered = limits_lowered(limits, BETWEEN)
    if lowered and lowered[1]:
        return not_started(record, lowered)
    try:
        iso.sweep(work_root, max(iso.STALE_SECONDS, 2 * timeout), prefix=PREFIX)
        root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=str(work_root)))
    except OSError as e:
        return could_not_start(e)
    anchored = real_home = ids = pin = work_fd = None
    try:
        # Until the agent starts, a failure is the harness's (infra): it says nothing about the
        # skill, and the report leaves it out instead of counting it against a version. After it
        # ends, only no file handle or memory left while grading or taking the snapshot is
        # (harness_error(), below), unless the session lowered the harness's limits
        # (limits_lowered()); any other error there counts against the version.
        try:
            (root / iso.OWN_MARK).write_text("made by skill-eval runner.py; deleted when stale\n")
            home, work = root / "home", root / "work"
            home.mkdir()
            work.mkdir()
            for rel, text in files.items():
                (work / rel).parent.mkdir(parents=True, exist_ok=True)
                (work / rel).write_bytes(text.encode("utf-8"))
            if skill_dir:
                leaving = links_leaving(skill_dir)
                if leaving:
                    raise ValueError("the skill folder holds a link that leaves it: %s"
                                     % ", ".join(leaving))
                shutil.copytree(str(skill_dir), str(home / profile["skills_dir"] / skill),
                                symlinks=True)
            anchored, real_home = iso.anchors(home, copy)  # before the session (#47 r2)
            if anchored is None:
                env, copied = iso.isolated_env(home, keep), []
            else:
                env, copied = iso.copy_home(anchored, copy, keep, real_home)
            argv = argv_for(profile, model, budget, allow)
            exe = agent_command(profile, env)
            if not exe:
                record["error"], record["infra"] = "command not found: %s" % argv[0], True
                return record
            if not handles_ok():
                # Nothing after the session could be read without following a path the session
                # can change, so no session runs: the harness's limit, not the version's.
                return folders_failed(record, checks, NOT_CHECKED % (work.name, NO_HANDLES), True)
            # Held open from here on, so the run folder's inode is not reused, and every read
            # after the session goes through these handles, never through a path.
            pin = open_folder(str(root))
            work_fd = open_folder("work", pin)
            ids = identity(pin), identity(work_fd)  # compared with the paths after the session
            why = no_inode(root, work, ids) or (folder_state(root, work, ids) or (None,))[0]
            if why:
                return folders_failed(record, checks, why, True)
        except (OSError, ValueError) as e:
            return could_not_start(e)
        # Once more before the agent starts: from here on a limit lower than `limits` is the
        # session's (limits_lowered()).
        lowered = limits_lowered(limits, BETWEEN)
        if lowered and lowered[1]:
            return not_started(record, lowered)
        start, proc, lost, stdout, stderr = time.monotonic(), None, None, b"", b""
        left = False
        try:
            try:
                # Its own process group, stopped as soon as the session returns or times out,
                # or the run is stopped (live).
                # It starts with the harness's limits, which the check just above compared
                # with `limits`, putting back a lowered soft limit; no code runs in the child.
                proc = live.start([exe] + argv[1:], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=str(work), env=env)
            except (OSError, ValueError) as e:  # only the start itself is the harness's
                return could_not_start(e)
            record["cost_usd"] = None  # it started: what it spent is unknown until it is read
            try:
                try:
                    stdout, stderr = live.communicate(proc, prompt.encode("utf-8"), timeout)
                    record["exit"] = proc.returncode
                except subprocess.TimeoutExpired:
                    record["timed_out"] = True
                    live.stop(proc)
                    try:
                        stdout, stderr = proc.communicate(timeout=10)
                    except subprocess.TimeoutExpired:  # a process outside the group holds a pipe
                        stdout, stderr = b"", b""
            except OSError as e:  # the session's: it can lower the limit that poll() needs
                lost, stdout, stderr = e, b"", b""
                live.stop(proc)
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.kill()
                    proc.wait(timeout=10)
        finally:
            if proc is not None:
                left = live.stop(proc)
                live.done(proc)
            # Before anything below opens a file: a lowered soft limit is put back here.
            lowered = limits_lowered(limits)
            record["seconds"] = round(time.monotonic() - start, 1)
            cut = iso.cut_off(record["exit"], left, live)
            for original, dst, before in copied:
                iso.write_back(original, dst, before, anchored, real_home, cut)
        state = folder_state(root, work, ids)
        text = (stdout or b"").decode("utf-8", errors="replace")
        result, cost, commands, used = read_session(text, profile, skill or "")
        record.update(result=scrub(result, root), cost_usd=cost, skill_used=used,
                      commands=[dict(c, command=scrub(c["command"], root),
                                     output=scrub(c["output"], root)) for c in commands])
        if record["timed_out"]:
            record["error"] = "timed out after %ss" % timeout
        elif lost is not None:
            record["error"] = "the session's output could not be read: %s: %s" % (
                type(lost).__name__, lost)
        elif result is None:
            record["error"] = "exit %s and no reply: %s" % (
                record["exit"], (stderr or b"").decode("utf-8", errors="replace")[-500:].strip())
        if lowered:
            return limits_failed(record, checks, lowered)
        if state:
            return folders_failed(record, checks, *state)
        if live.ended:
            return interrupted(record, checks, live.ended)

        def guard():
            moved = folder_state(root, work, ids)
            return moved[0] if moved else None

        failure = None
        try:
            record["checks"] = grade(checks, work_fd, result, commands, env,
                                     has_commands=bool(profile.get("commands")), files=files,
                                     guard=guard, start=child_start(limits), live=live)
        except Exception as e:  # noqa: BLE001  the version's, unless the harness ran out
            if harness_error(e):  # no handle left, say: no check is decided
                failure = "grading", e
                record["checks"] = [{"check": check_name(c), "pass": None,
                                     "detail": "could not be checked"} for c in checks]
            else:
                record["checks"] = [grading_error(c, e) for c in checks] or [
                    grading_error(None, e)]
        if failure is None:
            try:
                shown = snapshot(work_fd, files)
                deleted, diffs = deletions(work_fd, files)
            except Exception as e:  # noqa: BLE001  the version's, unless the harness ran out
                shown, deleted, diffs = {}, [], {}
                if harness_error(e):
                    failure = "snapshot", e
                else:
                    record["checks"].append(grading_error(None, e, "snapshot"))
        # Once more after every read, before an error there is taken as infra: a process the
        # session left can lower a limit while grading, and that is the session's failure.
        lowered = limits_lowered(limits)
        if lowered:
            return limits_failed(record, checks, lowered)
        # Once more after every read: they went through the handles, so nothing outside was
        # read, but a folder swapped meanwhile still fails the session.
        state = folder_state(root, work, ids)
        if state:
            return folders_failed(record, checks, *state)
        if live.ended:  # a check's command may have been killed with the run
            return interrupted(record, checks, live.ended)
        if failure is not None:
            # The harness ran out of handles or memory reading the workspace after a session that
            # otherwise finished: infra, left out of the comparison. A session that already
            # failed keeps its failure.
            stage, e = failure
            if record["error"] is None:
                record.update(error="%s failed: %s: %s" % (stage, type(e).__name__, e),
                              infra=True)
            return record
        record["files"] = {k: scrub(v, root) for k, v in shown.items()}
        record["deleted"] = deleted
        record["diffs"] = {k: scrub(v, root) for k, v in diffs.items()}
        return record
    finally:
        iso.close(anchored, real_home)
        if work_fd is not None:
            os.close(work_fd)
        remove_run(root, work_root, ids, pin)
