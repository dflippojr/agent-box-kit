#!/usr/bin/env python3
"""Compare two versions of a skill, A (current) and B (the change), on a task set: isolated agent
sessions under a cost cap, deterministic checks, a blind pairwise judge and a trigger check, then
a report with a verdict. Stdlib only. CI runs it on Python 3.10 (Linux, macOS, Windows) and 3.8.

Usage:
  skill_eval.py check TASKS [--profile FILE]
  skill_eval.py run --tasks TASKS --a DIR --b DIR --out DIR [--profile FILE]
                    [--model NAME] [--judge-model NAME] [--repeats N] [--seed N]
                    [--run-budget-usd X] [--judge-budget-usd X] [--trigger-budget-usd X]
                    [--max-cost-usd X] [--timeout SECONDS] [--jobs N]
                    [--keep-env NAME]... [--copy-home RELPATH]... [--work-root DIR]
                    [--no-judge] [--no-trigger] [--date YYYY-MM-DD]
  skill_eval.py report DIR

  check       Validate a task set (and that the profile can grade it) without running anything.
  run         For every task and repeat, run one session with A installed and one with B, in
              alternating order; judge each A/B pair blind; run each near-miss prompt N times per
              version; write DIR/report.md, DIR/results.json and the raw records.
  report      Rebuild DIR/report.md and DIR/results.json from DIR's records.
  --a, --b    Skill folders holding SKILL.md. Their front-matter names must match the task set's
              `skill`; both are installed under that name, so a session cannot tell which it has.
  --profile   How to drive the agent CLI (default: ../profiles/claude-code.json).
  --model     Model for the agent sessions; --judge-model for the judge (default: CLI's own).
  --repeats   Sessions per task per version (default 3).
  --seed      Seed for the blind order (default: random, recorded in the report).
  --run-budget-usd      Cap per task session, passed to the CLI (default 0.50).
  --judge-budget-usd    Cap per judge call (default 0.25).
  --trigger-budget-usd  Cap per near-miss session (default 0.15).
  --max-cost-usd        Cap on the whole run (default 10). A session starts only if its own cap
              still fits under what is left; a session whose spend cannot be read (missing, not
              finite, or negative) counts at its cap; one that never started costs 0. When the
              next session does not fit, the run stops and reports what it has. Every amount must be finite whole cents, at
              least 0.01; the value reserved is the value the CLI is given and the record shows.
  --timeout   Seconds before one session is stopped (default 600).
  --jobs      Sessions at once, 1 to 4 (default 1).
  --keep-env, --copy-home, --work-root   As for box-audit's judge.py: pass one environment
              variable through, copy one login file into each session's empty home, and choose
              where session folders are made (outside the home, no instruction files above).
              --copy-home is refused on Windows, as there.
  --no-judge, --no-trigger   Skip the judge, or the near-miss sessions.

Records: --out must hold none of RUN_FILES. runs.jsonl, judgments.jsonl, meta.json, report.md and
results.json are created in it before the first session (O_EXCL, no link followed) and held
open. Every records row is written with one os.write and read back through its handle, so a
session that makes either file read-only, or renames it, changes neither what is recorded nor the
report (which then says the file was replaced; `report` reads by name, so after a rename it
rebuilds from whatever file now has the name, and says so too). A row written in part is cut back
off. A runs.jsonl row that still cannot be written is kept in meta.json (lost_rows) and counted as
if it were in runs.jsonl. A last line with no newline, or a line that is not a record, is named in
the report and not read. meta.json, report.md and results.json stay empty until the run ends and
are then written whole through their handles; one that its name no longer names is said on
stderr. `report` refuses a meta.json that is not a JSON object holding META_KEYS (exit 2).
Each judge call runs in a folder of its own under --work-root (JUDGE_PREFIX), removed after it;
its reply is read there, only when the judge exited 0, and the prompt and reply are then copied
to DIR/judge/<task>-<repeat> through the --out handle, no link followed (by path where there
are no folder handles: paths.AT_FDS). A judge folder that cannot be written or read stops the
run, naming the pair, unless the error is EMFILE, ENFILE or ENOMEM and no limit was lowered:
then that judgment is left out (or only its copy is missing), said on stderr. A run whose judge
saw every pair but left at least one judged pair's judgment unread (any reason: an exit other
than 0, a reply that does not parse, a judge folder out of handles or memory, no judgments.jsonl
row read) reads inconclusive where it would read better or no detectable difference; worse
stays worse (report.py). results.json and meta.json hold the count (unread_judgments). The harness's resource limits are read once, before the first session
(runner.py), and again before each record is written and before meta.json and the report are
written. The harness catches SIGXCPU with a handler that does nothing while it runs, so the
agent, exit_zero and the judge start with its default action; the agent and the judge start with
the harness's limits just after they were compared with the baseline, and exit_zero with the
baseline's.

On Ctrl+C, SIGTERM or a closed terminal (SIGHUP) the run starts nothing more, ends each agent,
judge and exit_zero command that runs, with its process group (SIGTERM, and SIGKILL 3 seconds
later: box/lib/live.py), deletes their folders, writes the report on what ran and exits 3, all
within seconds. A session or judge call it ended is left out of the comparison and charged at its
cap. Another signal meanwhile changes nothing. One the harness was started to ignore (nohup) stays
ignored. Not covered: kill -9 and Ctrl+\\ leave the agents running, Ctrl+Z stops only the harness,
and on Windows Ctrl+C may be seen only when a session ends.

Text from a session or a judge that holds a lone surrogate, which UTF-8 cannot encode, is written
with it escaped (\\ud83d); a task set that holds one is refused (exit 2).

Exit codes: 0 report written and every session and judge call worked (check: the task set is
valid); 1 report written but some sessions or judge calls failed (the report lists them: a
session that failed after the agent started counts against its version, as does a failed one
the run stopped at whose partner never ran; one the harness could not start, which costs 0,
and an unreadable judge reply, are left out); 2 usage error (bad task set, profile, skill
folder, budget, an agent command that is not on PATH, looked for before any session, unsafe
--work-root or --copy-home, --out inside a skill folder, records that cannot be created in
--out, an --out that already holds a run's file; for `report`, a meta.json without the run's
keys); 3 the run stopped early: the cost cap left too little for the next session, a session
lowered a hard resource limit of the harness's, a limit of the harness's was lowered between
sessions, a record could not be written to runs.jsonl or judgments.jsonl, a judge folder could
not be written or read, or a signal stopped it (Ctrl+C, SIGTERM, SIGHUP).
Exit 3 also means meta.json, report.md or results.json could not
be written or was replaced during the run (for `report`, report.md or results.json could not be
written). Each is said on stderr, naming the session or pair where there is one, and a file
written in part is removed. The report and meta.json, where they could be written, cover what ran
and say why it stopped. The verdict is in the report, not the exit code.
"""
import sys
# Before any other import: box/lib gets no bytecode beside the helpers.
sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# box/lib, in the checkout this file sits in, holds the helpers box scripts share (issue #36).
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib"))

import argparse  # noqa: E402
import contextlib  # noqa: E402
import datetime  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402

import blind  # noqa: E402
import isolation as iso  # noqa: E402
import report  # noqa: E402
from live import Live  # noqa: E402
import runner  # noqa: E402
import paths  # noqa: E402
from paths import inside  # noqa: E402
DEFAULT_PROFILE = HERE.parent / "profiles" / "claude-code.json"
DEFAULT_DIMENSIONS = {
    "execution": "the work is done, correct, and checked by something the output shows",
    "intent": "it does what the user asked, no more and no less, and says what it did not do",
}
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
SURROGATE = re.compile("[\ud800-\udfff]")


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


def load_tasks(path, profile=None):
    """Return (task set, problems)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, ["%s: %s" % (path, e)]
    problems = []
    if not isinstance(data, dict):
        return None, ["%s: must be a JSON object" % path]
    if not isinstance(data.get("skill"), str) or not data["skill"]:
        problems.append("`skill` must name the skill")
    problems += lone_surrogates("", {k: v for k, v in data.items() if k != "tasks"})
    dims = data.setdefault("dimensions", dict(DEFAULT_DIMENSIONS))
    if not isinstance(dims, dict) or not dims or not all(
            isinstance(k, str) and isinstance(v, str) and v for k, v in dims.items()):
        problems.append("`dimensions` must map each name to what it means")
    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not 5 <= len(tasks) <= 10:
        problems.append("`tasks` must hold 5 to 10 tasks")
        tasks = tasks if isinstance(tasks, list) else []
    seen = set()
    for n, t in enumerate(tasks, 1):
        task_id = t.get("id") if isinstance(t, dict) else None
        where = "task %s" % (task_id if task_id and isinstance(task_id, str) else n)
        if not isinstance(t, dict):
            problems.append("%s: must be an object" % where)
            continue
        problems += lone_surrogates("%s: " % where, t)
        if not isinstance(task_id, str) or not ID.match(task_id) or task_id in seen:
            problems.append("%s: `id` must be a unique lowercase slug" % where)
        else:
            seen.add(task_id)
        for key in ("prompt", "rubric"):
            if not isinstance(t.get(key), str) or not t[key].strip():
                problems.append("%s: `%s` must be non-empty text" % (where, key))
        files = t.setdefault("files", {})
        if not isinstance(files, dict) or not all(
                isinstance(v, str) and runner.rel_ok(k) for k, v in files.items()):
            problems.append("%s: `files` must map relative paths (no ..) to text" % where)
        allow = t.get("allow")
        if allow is not None and not (isinstance(allow, list) and all(
                isinstance(a, str) for a in allow)):
            problems.append("%s: `allow` must be a list of tool names" % where)
        checks = t.get("checks")
        if not isinstance(checks, list) or not checks:
            problems.append("%s: needs at least one check" % where)
            checks = []
        for c in checks:
            problems += ["%s: %s" % (where, p) for p in check_problems(c, profile, files)]
    near = data.get("near_miss")
    if not isinstance(near, list) or not 3 <= len(near) <= 5 or not all(
            isinstance(p, str) and p.strip() for p in near):
        problems.append("`near_miss` must hold 3 to 5 prompts")
    # A problem may quote a lone surrogate from the task set: escaped, so any stream can print it.
    return data, [utf8(p).decode("utf-8") for p in problems]


def check_problems(c, profile, files=None):
    kind = c.get("type") if isinstance(c, dict) else None
    if not isinstance(kind, str) or kind not in runner.CHECKS:
        return ["unknown check %r; known: %s" % (c.get("type") if isinstance(c, dict) else c,
                                                  ", ".join(sorted(runner.CHECKS)))]
    out = []
    for key in runner.CHECKS[c["type"]]:
        if key not in c:
            out.append("check %s needs `%s`" % (c["type"], key))
    if "path" in c and not isinstance(c["path"], str):
        out.append("check %s: `path` must be text" % c["type"])
    elif "path" in c and not runner.rel_ok(c["path"]):
        out.append("check %s: path must be relative, without .." % c["type"])
    elif c["type"] == "file_unchanged" and c.get("path") not in (
            files if isinstance(files, dict) else {}):
        out.append("check file_unchanged: %s is not one of the task's files" % c.get("path"))
    if "pattern" in c:
        try:
            re.compile(c["pattern"])
        except (re.error, TypeError) as e:
            out.append("check %s: bad pattern: %s" % (c["type"], e))
    if c["type"] == "exit_zero" and not (isinstance(c.get("command"), list) and c["command"]
                                         and all(isinstance(a, str) for a in c["command"])):
        out.append("check exit_zero: `command` must be a non-empty argv list")
    seconds = c.get("timeout", 1)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 1:
        out.append("check %s: `timeout` must be a whole number of seconds, at least 1" % c["type"])
    if (profile is not None and c["type"].startswith("command_")
            and not profile.get("commands")):
        out.append("check %s needs a profile that lists `commands`" % c["type"])
    return out


def skill_meta(folder):
    """(front-matter name, sha256 of SKILL.md) or raise ValueError. SKILL.md is read only as a
    regular file, as runner.py reads every other file: a link is refused, not followed."""
    data, why = runner.read_regular(Path(folder) / "SKILL.md")
    if why == runner.LINK:
        raise ValueError("%s: SKILL.md is a link; not read" % folder)
    if why == runner.TOO_LARGE:
        raise ValueError("%s: SKILL.md is over %d bytes; not read" % (folder, runner.CHECK_LIMIT))
    if data is None:
        raise ValueError("%s has no SKILL.md" % folder)
    m = re.match(r"---\r?\n(.*?)\r?\n---", data.decode("utf-8", errors="replace"), re.S)
    name = None
    if m:
        for line in m.group(1).splitlines():
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip().strip("'\"")
    if not name:
        raise ValueError("%s: SKILL.md front matter has no name" % folder)
    return name, hashlib.sha256(data).hexdigest()[:12]


class Budget:
    """A session reserves its cap before it starts and settles to its real spend after."""

    def __init__(self, cap):
        self.cap, self.spent, self.lock = runner.usd(cap), 0.0, threading.Lock()

    def reserve(self, amount):
        amount = runner.usd(amount)
        with self.lock:
            if self.spent + amount > self.cap + 1e-9:
                return False
            self.spent += amount
            return True

    def settle(self, reserved, actual):
        """Replace the reservation with the real spend; an unreadable spend stays at the cap."""
        with self.lock:
            self.spent += (actual if runner.cost_ok(actual) else reserved) - reserved


# One os.write per record, named here so a test can stand in for it.
_write = os.write
CLOEXEC = getattr(os, "O_CLOEXEC", 0)
FILE_FLAGS = paths.NOFOLLOW | paths.BINARY | CLOEXEC
# Every file of a run's folder: run() refuses a --out that holds any of them.
RUN_FILES = ("runs.jsonl", "judgments.jsonl", "meta.json", "report.md", "results.json")
END_FILES = RUN_FILES[2:]  # written whole once the run ends
# What render() reads from meta.json: `report` refuses one without them.
META_KEYS = ("skill", "a", "b", "tasks_file", "tasks_sha", "n_tasks", "n_near_miss",
             "dimensions", "profile", "repeats", "seed", "run_budget", "judge_budget",
             "trigger_budget", "max_cost", "date")
JUDGE_PREFIX = "skill-eval-judge-"


class Held:
    """A file of the run's folder that skill_eval.run creates before the first session and
    holds open: it is written through that handle, so a session that makes the file, or --out,
    read-only, or renames the file, does not change what the harness writes to it."""
    FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS

    def __init__(self, path):
        self.path, self.fd = Path(path), None

    def open(self, dir_fd=None):
        """Create the file, which must not exist yet, and hold it open (relative to the folder
        handle `dir_fd`, when given). Raises OSError."""
        if dir_fd is None:
            self.fd = os.open(str(self.path), self.FLAGS, 0o644)
        else:
            self.fd = os.open(self.path.name, self.FLAGS, 0o644, dir_fd=dir_fd)

    def close(self):
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = None

    def replaced(self, dir_fd=None):
        """True when the path no longer names the file held open."""
        if self.fd is None:
            return False
        try:
            if dir_fd is None:
                now = os.stat(str(self.path), follow_symlinks=False)
            else:
                now = os.stat(self.path.name, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            return True
        held = os.fstat(self.fd)
        return (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino)


class Log(Held):
    """Append-only JSON lines, safe from several threads; a killed run keeps what finished.
    Held: every row is written and read back through the handle, so a session that makes the
    file read-only or renames it changes neither. Each row is one os.write; a row written in part
    is cut back off, so the file never ends in half a row."""
    FLAGS = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_EXCL | FILE_FLAGS

    def __init__(self, path):
        super().__init__(path)
        self.lock, self.error = threading.Lock(), None

    def _held(self):
        if self.fd is None:  # not opened by run(): open it now, by its path
            self.fd = os.open(str(self.path), os.O_RDWR | os.O_APPEND | os.O_CREAT | FILE_FLAGS,
                              0o644)
        return self.fd

    def add(self, row):
        """Append one row. True when written; on an OSError (a full disk, a file size limit, a
        short write), False, said on stderr, and the error is kept in self.error."""
        data = utf8(json.dumps(row, sort_keys=True) + "\n")
        with self.lock:
            try:
                fd = self._held()
                end = os.fstat(fd).st_size
                try:
                    n = _write(fd, data)
                    if n != len(data):
                        raise OSError("wrote %d of %d bytes" % (n, len(data)))
                except OSError:
                    with contextlib.suppress(OSError):
                        os.ftruncate(fd, end)  # no half row left behind
                    raise
            except OSError as e:
                self.error = "%s: %s" % (type(e).__name__, e)
                print("skill-eval: could not write a record to %s: %s" % (self.path, self.error),
                      file=sys.stderr)
                return False
        return True

    def rows(self, notes=None):
        """Every row written so far, read back through the held handle (see parse_rows)."""
        with self.lock:
            if self.fd is None:
                return read_rows(self.path, notes)
            os.lseek(self.fd, 0, os.SEEK_SET)
            chunks = []
            while True:
                chunk = os.read(self.fd, 1 << 20)
                if not chunk:
                    break
                chunks.append(chunk)
        return parse_rows(b"".join(chunks), self.path.name, notes)


def parse_rows(data, name, notes=None):
    """The JSON object on each line of `data`. A final line with no newline (a row written in
    part) and a line that is not a JSON object are not read: each is named in `notes`."""
    notes = [] if notes is None else notes
    lines = data.split(b"\n")
    tail = lines.pop()  # b"" when the data ends in a newline
    rows = []
    for n, line in enumerate(lines, 1):
        if not line:
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except ValueError:
            row = None
        if isinstance(row, dict):
            rows.append(row)
        else:
            notes.append("%s line %d is not a record, not read" % (name, n))
    if tail:
        notes.append("%s ends in a partial record (%d bytes), not read" % (name, len(tail)))
    return rows


def read_rows(path, notes=None):
    path = Path(path)
    if not path.is_file():
        return []
    return parse_rows(path.read_bytes(), path.name, notes)


def utf8(text):
    """The bytes written for `text`. A session or a judge can emit a lone surrogate, which UTF-8
    cannot encode: it is written escaped (\\ud83d), so it never stops a run already paid for. Every
    text skill_eval.py writes is encoded here."""
    return text.encode("utf-8", errors="backslashreplace")


def write_all(fd, text):
    """Write `text` to `fd` whole. Raises OSError."""
    data = memoryview(utf8(text))
    while data:
        n = os.write(fd, data)
        if n <= 0:
            raise OSError("wrote no bytes")
        data = data[n:]


def write_at(dir_fd, name, text):
    """Write the file `name` in the folder handle `dir_fd` whole, never through a link at that
    name. Raises OSError."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | FILE_FLAGS, 0o644, dir_fd=dir_fd)
    try:
        write_all(fd, text)
    finally:
        os.close(fd)


def put(out, out_fd, name, text, held=None):
    """Write one file of the run's folder whole: through `held` (a Held) when the run holds it,
    else by name, through the folder handle when there is one. True when written; otherwise the
    error is said on stderr and a file written in part is removed, so `report` never reads half
    of one; one that could not be opened is left as it was. A held file that the name no longer names (the session replaced it) is said on
    stderr too, and is False: what the name holds is not what the harness wrote."""
    at = {} if out_fd is None else {"dir_fd": out_fd}
    where = name if out_fd is not None else str(Path(out) / name)
    held_fd = held.fd if held is not None else None
    try:
        fd = held_fd if held_fd is not None else os.open(
            where, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | FILE_FLAGS, 0o644, **at)
    except OSError as e:  # not opened, so nothing was written: the file is left as it was
        print("skill-eval: could not write %s: %s: %s" % (name, type(e).__name__, e),
              file=sys.stderr)
        return False
    try:
        if held_fd is not None:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
        write_all(fd, text)
    except OSError as e:
        print("skill-eval: could not write %s: %s: %s" % (name, type(e).__name__, e),
              file=sys.stderr)
        if held_fd is None:
            os.close(fd)
        if held_fd is None or not held.replaced(out_fd):
            with contextlib.suppress(OSError):
                os.unlink(where, **at)
        return False
    if held_fd is None:
        os.close(fd)
    if held is not None and held.replaced(out_fd):
        print("skill-eval: %s was replaced during the run: the file under that name is not the "
              "one the harness wrote" % name, file=sys.stderr)
        return False
    return True


def keep_bundle(out, out_fd, name, prompt, reply):
    """Copy one judge call's prompt.md and, when the judge gave one, reply.txt into
    --out/judge/<name>: through the --out folder handle, where there is one, and never through a
    link. A reply.txt already there is removed when the judge gave none. Raises OSError."""
    if out_fd is None:
        folder = Path(out) / "judge" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "prompt.md").write_bytes(utf8(prompt))
        if reply is None:
            with contextlib.suppress(FileNotFoundError):
                (folder / "reply.txt").unlink()
        else:
            (folder / "reply.txt").write_bytes(utf8(reply))
        return
    fds = []
    try:
        parent = out_fd
        for part in ("judge", name):
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o755, dir_fd=parent)
            parent = os.open(part, os.O_RDONLY | paths.DIRECTORY | paths.NOFOLLOW | CLOEXEC,
                             dir_fd=parent)
            fds.append(parent)
        write_at(parent, "prompt.md", prompt)
        if reply is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink("reply.txt", dir_fd=parent)
        else:
            write_at(parent, "reply.txt", reply)
    finally:
        for fd in fds:
            os.close(fd)


def load_meta(out):
    """DIR/meta.json as a dict holding META_KEYS, or None, said on stderr."""
    path = Path(out) / "meta.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        why = "%s: %s" % (type(e).__name__, e)
    else:
        missing = [k for k in META_KEYS if k not in meta] if isinstance(meta, dict) else None
        if missing is None:
            why = "not a JSON object"
        elif missing:
            why = "no %s" % ", ".join(missing)
        elif not all(isinstance(meta[k], dict) for k in ("a", "b", "dimensions")):
            why = "a, b and dimensions must be objects"
        else:
            return meta
    print("skill-eval: %s does not hold a skill-eval run (%s); not read" % (path, why[:300]),
          file=sys.stderr)
    return None


def who(kind, task_id, repeat, version=None):
    """How the report and the stop reason name one session (or, with no version, a pair)."""
    return "%s %s repeat %d%s" % (kind, task_id, repeat + 1, ", " + version if version else "")


LOST_KEYS = ("kind", "task", "repeat", "version", "error", "infra", "stop", "budget", "cost_usd",
             "seconds", "skill_used")


def lost(row, why):
    """What meta.json keeps of a row that could not be written: enough for report.py to count it
    as if it were in runs.jsonl."""
    kept = {k: row.get(k) for k in LOST_KEYS}
    kept["checks"] = [{"check": c.get("check"), "pass": c.get("pass")}
                      for c in row.get("checks", [])]
    kept["write_error"] = why
    return kept


class Refused(Exception):
    """A run refused before any session starts: `problems` are what run() says on stderr."""

    def __init__(self, problems):
        super().__init__(problems)
        self.problems = problems


def run(args):
    """The `run` command. Exit 2 when the run is refused before any session starts (run()
    says why); otherwise the code of _run(): 0, 1 or 3."""
    try:
        return _start(args)
    except Refused as e:
        for p in e.problems:
            print("skill-eval: %s" % p, file=sys.stderr)
        return 2


def _start(args):
    profile, problems = runner.load_profile(args.profile)
    if not problems and not runner.agent_command(profile, os.environ):
        problems.append("agent command not found: %s (the profile's `command`)"
                        % profile["command"][0])
    tasks, more = load_tasks(args.tasks, profile)
    problems += more
    try:
        a_name, a_sha = skill_meta(args.a)
        b_name, b_sha = skill_meta(args.b)
    except ValueError as e:
        problems.append(str(e))
    else:
        if tasks and not {a_name, b_name} == {tasks.get("skill")}:
            problems.append("skill names differ: A %r, B %r, task set %r; they must match" % (
                a_name, b_name, tasks.get("skill")))
    if not 1 <= args.jobs <= 4:
        problems.append("--jobs must be 1 to 4")
    if args.repeats < 1:
        problems.append("--repeats must be at least 1")
    for name in ("run_budget_usd", "judge_budget_usd", "trigger_budget_usd", "max_cost_usd"):
        try:
            setattr(args, name, runner.usd(getattr(args, name)))
        except ValueError as e:
            problems.append("--%s %s" % (name.replace("_", "-"), e))
    work_root = args.work_root or tempfile.gettempdir()
    unsafe = iso.unsafe_root(work_root)
    if unsafe:
        problems.append("unsafe --work-root: %s. Pass a folder outside the home and free of "
                        "instruction files." % unsafe)
    for rel in args.copy_home:
        p = iso.check_copy(rel, Path.home())
        if p:
            problems.append("refusing --copy-home %s: %s" % (rel, p))
    out = Path(args.out)
    for folder in (args.a, args.b):
        if inside(out, folder):
            problems.append("--out %s is inside the skill folder %s" % (out, folder))
    if problems:
        raise Refused(problems)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise Refused(["cannot make --out %s: %s" % (out, e.strerror or e)])
    for name in RUN_FILES:
        if os.path.lexists(str(out / name)):
            raise Refused(["%s already holds a run; pass a new --out" % out])
    runs, judgments = Log(out / "runs.jsonl"), Log(out / "judgments.jsonl")
    ends = {name: Held(out / name) for name in END_FILES}
    held = [runs, judgments] + list(ends.values())
    out_fd = None
    xcpu = getattr(signal, "SIGXCPU", None)
    old_xcpu = None
    try:
        # Made once, before any session: every file of the run is written through these.
        if paths.AT_FDS:
            out_fd = os.open(str(out), os.O_RDONLY | paths.DIRECTORY | CLOEXEC)
        for f in held:
            f.open(out_fd)
    except OSError as e:
        for f in held:
            f.close()
        if out_fd is not None:
            os.close(out_fd)
        raise Refused(["could not create the records in %s: %s" % (out, e)])
    # The harness's CPU limit is in the baseline; a session that lowers it fails by name, and
    # the harness does not die of SIGXCPU meanwhile. It is caught, not ignored: a caught signal
    # is reset to its default action when a child starts (exec), so no code runs in the child.
    if xcpu is not None and threading.current_thread() is threading.main_thread():
        old_xcpu = signal.signal(xcpu, caught)
    live = Live()
    try:
        with live.ended_by_signals():
            return _run(args, profile, tasks, a_sha, b_sha, work_root, out, out_fd, runs,
                        judgments, ends, live)
    finally:
        if old_xcpu is not None:
            signal.signal(xcpu, old_xcpu)
        for f in held:
            f.close()
        if out_fd is not None:
            os.close(out_fd)


def caught(signum, frame):
    """SIGXCPU's handler while a run lasts: it does nothing."""


def _run(args, profile, tasks, a_sha, b_sha, work_root, out, out_fd, runs, judgments, ends,
         live):
    seed = args.seed if args.seed is not None else int.from_bytes(os.urandom(4), "big")
    meta = {"skill": tasks["skill"], "a": {"name": Path(args.a).resolve().name, "sha": a_sha},
            "b": {"name": Path(args.b).resolve().name, "sha": b_sha},
            "tasks_file": Path(args.tasks).name,
            "tasks_sha": hashlib.sha256(Path(args.tasks).read_bytes()).hexdigest()[:12],
            "n_tasks": len(tasks["tasks"]), "n_near_miss": len(tasks["near_miss"]),
            "dimensions": tasks["dimensions"], "profile": Path(args.profile).stem,
            "model": args.model, "judge_model": args.judge_model, "repeats": args.repeats,
            "seed": seed, "run_budget": args.run_budget_usd, "judge_budget": args.judge_budget_usd,
            "trigger_budget": args.trigger_budget_usd, "max_cost": args.max_cost_usd,
            "judged": False, "no_judge": bool(args.no_judge),
            "date": args.date or datetime.date.today().isoformat(), "stopped": None,
            "stopped_by": None, "lost_rows": [], "replaced": []}
    sessions = len(tasks["tasks"]) * args.repeats * 2
    near = 0 if args.no_trigger else len(tasks["near_miss"]) * args.repeats * 2
    judged = 0 if args.no_judge else len(tasks["tasks"]) * args.repeats
    worst = (sessions * args.run_budget_usd + near * args.trigger_budget_usd
             + judged * args.judge_budget_usd)
    print("skill-eval: %d sessions, %d judge calls, %d near-miss sessions; worst case %.2f USD, "
          "cap %.2f" % (sessions, judged, near, worst, args.max_cost_usd), file=sys.stderr)

    # The run's baseline: every later read of the harness's limits compares with this one.
    baseline = runner.harness_limits()
    budget = Budget(args.max_cost_usd)
    folders = {"A": Path(args.a), "B": Path(args.b)}
    stopped, why_stopped = threading.Event(), []
    common = dict(keep=args.keep_env, copy=args.copy_home, timeout=args.timeout, live=live)

    def stop(why, by=None):
        """Stop the run; the first reason given is the one the report shows. `by` names the
        session whose own doing stopped it."""
        with budget.lock:
            if not why_stopped:
                why_stopped.append((why, by))
                print("skill-eval: the run stops: %s" % why, file=sys.stderr)
        stopped.set()

    def each(work, items):
        """work(item) for each of items, --jobs at a time. Whatever ends the wait for them, the
        processes are ended before the pool waits for its threads, which delete the folders."""
        with ThreadPoolExecutor(args.jobs) as pool:
            try:
                list(pool.map(work, items))
            except BaseException as e:
                live.end("stopped by %s" % type(e).__name__)
                raise
        if live.ended:
            stop(live.ended)

    def no_room(cap):
        if stopped.is_set() or live.ended:
            return True
        if not budget.reserve(cap):
            stop("the %.2f USD cap left too little for the next session" % args.max_cost_usd)
            return True
        return False

    def between_sessions():
        """Compare the harness's limits with the baseline while no session runs: a lowered soft
        limit is put back; a lowered hard limit, which the harness cannot raise, stops the run."""
        lowered = runner.limits_lowered(baseline, runner.BETWEEN)
        if lowered and not stopped.is_set():
            if lowered[1]:
                stop(lowered[0])
            else:
                print("skill-eval: %s; put back" % lowered[0], file=sys.stderr)
        return lowered

    def session(kind, task_id, repeat, version, prompt, files, checks, allow, cap):
        if no_room(cap):
            return
        name = who(kind, task_id, repeat, version)
        row = {"kind": kind, "task": task_id, "repeat": repeat, "version": version, "budget": cap}
        try:
            row.update(runner.session(profile, prompt, work_root, tasks["skill"],
                                      folders[version], files, checks, allow, args.model, cap,
                                      baseline=baseline, **common))
        except (OSError, ValueError) as e:
            row.update(error="%s: %s" % (type(e).__name__, e), cost_usd=None, seconds=0)
        if row.get("between"):  # it never started, through nobody's doing it can name
            budget.settle(cap, 0.0)
            stop("%s; %s did not run" % (row["between"], name))
            return
        budget.settle(cap, row.get("cost_usd"))
        if row.get("stop"):  # the session lowered a hard limit of the harness's
            stop("%s: %s" % (name, row["stop"]),
                 by={"kind": kind, "task": task_id, "repeat": repeat, "version": version})
        between_sessions()
        if not runs.add(row):
            why = "%s (%s)" % (runs.path.name, runs.error)
            with budget.lock:
                meta["lost_rows"].append(lost(row, runs.error))
            print("skill-eval: the record of %s could not be written; it is kept for meta.json"
                  % name, file=sys.stderr)
            stop("the record of %s could not be written to %s" % (name, why))

    jobs = []
    for t in tasks["tasks"]:
        for i in range(args.repeats):
            for v in (("A", "B") if i % 2 == 0 else ("B", "A")):
                jobs.append(("task", t["id"], i, v, t["prompt"], t["files"], t["checks"],
                             t.get("allow"), args.run_budget_usd))
    each(lambda j: session(*j), jobs)

    if not args.no_judge and not stopped.is_set():
        by_id = {t["id"]: t for t in tasks["tasks"]}

        def judge(pair):
            task_id, repeat, a, b, x_is_a = pair
            cap = args.judge_budget_usd
            if no_room(cap):
                return
            between_sessions()
            if stopped.is_set() or live.ended:
                budget.settle(cap, 0.0)
                return
            x, y = (a, b) if x_is_a else (b, a)
            start, cost, verdict, error, failed = time.monotonic(), None, None, None, None
            prompt = blind.prompt(by_id[task_id], tasks["dimensions"], x, y)
            try:
                text, code = ask_judge(prompt, cap)
            except OSError as e:  # its folder under --work-root could not be written or read
                failed = e
                error = "judge folder: %s: %s" % (type(e).__name__, e)
            else:
                result, cost, _, _ = runner.read_session(text or "", profile, "")
                verdict = blind.parse(result, tasks["dimensions"]) if result else None
                error = None if verdict else live.ended or (
                    "judge exit %d; reply not readable" % code)
                try:
                    keep_bundle(out, out_fd, "%s-%d" % (task_id, repeat + 1), prompt, text)
                except OSError as e:  # --out/judge could not be written
                    failed = e
            row = {"task": task_id, "repeat": repeat, "x_is_a": x_is_a, "budget": cap,
                   "cost_usd": cost, "seconds": round(time.monotonic() - start, 1),
                   "verdict": blind.unblind(verdict, x_is_a) if verdict else None,
                   "error": error}
            budget.settle(cap, cost)
            lowered = between_sessions()
            if not judgments.add(row):
                stop("the judgment of %s could not be written to %s (%s)" % (
                    who("task", task_id, repeat), judgments.path.name, judgments.error))
            if failed is None:
                return
            why = "the judge folder of %s could not be written or read: %s: %s" % (
                who("task", task_id, repeat), type(failed).__name__, failed)
            if lowered or not runner.harness_error(failed):
                stop(why)  # not an unreadable reply: nothing the judge said is in question
            else:  # the harness ran out of handles or memory: left out, or not copied
                print("skill-eval: %s" % why, file=sys.stderr)

        def ask_judge(prompt, cap):
            """(reply text or None, exit code) of one judge call, made in a folder of its own
            under --work-root that only this call writes, removed after. The reply is read
            only when the judge exited 0, from the file it wrote. Raises OSError."""
            folder = Path(tempfile.mkdtemp(prefix=JUDGE_PREFIX, dir=str(work_root)))
            try:
                (folder / "prompt.md").write_bytes(utf8(prompt))
                reply = folder / "reply.txt"
                argv = runner.argv_for(profile, args.judge_model, cap, judge=True)
                code = iso.run(folder, argv, args.keep_env, args.copy_home, args.timeout,
                               str(reply), work_root, live=live)
                text = reply.read_text(encoding="utf-8") if code == 0 and reply.is_file() else None
                return text, code
            finally:
                shutil.rmtree(str(folder), ignore_errors=True)

        each(judge, blind.pairs(runs.rows(), seed))
        # Pairs with a failed session are scored by rule only when every pair was judged.
        meta["judged"] = not stopped.is_set()

    if not args.no_trigger and not stopped.is_set():
        jobs = []
        for n, prompt in enumerate(tasks["near_miss"], 1):
            for i in range(args.repeats):
                for v in (("A", "B") if i % 2 == 0 else ("B", "A")):
                    jobs.append(("near_miss", "near-miss-%d" % n, i, v, prompt, {}, [], None,
                                 args.trigger_budget_usd))
        each(lambda j: session(*j), jobs)

    between_sessions()  # a soft limit lowered meanwhile is put back before the files are written
    if stopped.is_set():
        meta["stopped"], meta["stopped_by"] = why_stopped[0]
    notes = []
    records, judged_rows = runs.rows(notes), judgments.rows(notes)
    for log in (runs, judgments):
        if log.replaced(out_fd):
            meta["replaced"].append(log.path.name)
            notes.append("this report was read from the %s the harness opened" % log.path.name)
    meta["unread_judgments"] = report.tally(
        report.with_lost(meta, records), judged_rows, meta["dimensions"],
        planned=meta["n_tasks"] * meta["repeats"], judged=meta["judged"])["unread_judgments"]
    meta_ok = put(out, out_fd, "meta.json", json.dumps(meta, indent=2, sort_keys=True) + "\n",
                  ends["meta.json"])
    if not meta_ok and meta["stopped"]:
        print("skill-eval: the run stopped: %s" % meta["stopped"], file=sys.stderr)
    code = write_report(out, 3 if stopped.is_set() else None, meta=meta, records=records,
                        judgments=judged_rows, notes=notes, out_fd=out_fd, ends=ends)
    return code if meta_ok else 3


def write_report(out, code=None, meta=None, records=None, judgments=None, notes=None,
                 out_fd=None, ends=None):
    """Write report.md and results.json, through `ends` (run()'s held files) when given. With no
    `meta`, rebuild them from DIR's files (the `report` command), which refuses a meta.json
    without the run's keys (exit 2). Returns the exit code: 3 when either could not be
    written."""
    out = Path(out)
    notes = [] if notes is None else notes
    ends = ends or {}
    if meta is None:
        if not (out / "meta.json").is_file():
            print("skill-eval: %s has no meta.json; not a skill-eval run" % out, file=sys.stderr)
            return 2
        meta = load_meta(out)
        if meta is None:
            return 2
        records = read_rows(out / "runs.jsonl", notes)
        judgments = read_rows(out / "judgments.jsonl", notes)
    records = report.with_lost(meta, records)
    text, t = report.render(meta, records, judgments, notes)
    results = {k: t[k] for k in ("verdict", "signals", "completion", "checks", "judge",
                                 "trigger", "near_miss", "dims", "unread_judgments",
                                 "inconclusive_because")}
    results["tasks"] = t["tasks"]
    results["failed"] = len(t["failed"])
    results["left_out"] = len(t["infra"]) + len(t["unpaired"]) + t["judge"]["unread"]
    results["spend"] = {k: {"sessions": v[0], "usd": round(v[1], 4), "seconds": v[2],
                            "unknown_cost": v[3]}
                        for k, v in report.spend(records, judgments).items()}
    written = put(out, out_fd, "report.md", text, ends.get("report.md"))
    written = put(out, out_fd, "results.json", json.dumps(results, indent=2, sort_keys=True)
                  + "\n", ends.get("results.json")) and written
    print("verdict: %s (%s)" % (t["verdict"], out / "report.md" if written
                                else "report not written"))
    if not written:
        return 3
    if code is not None:
        return code
    return 1 if results["failed"] or results["left_out"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("tasks")
    c.add_argument("--profile", default=str(DEFAULT_PROFILE))
    r = sub.add_parser("run")
    r.add_argument("--tasks", required=True)
    r.add_argument("--a", required=True)
    r.add_argument("--b", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--profile", default=str(DEFAULT_PROFILE))
    r.add_argument("--model")
    r.add_argument("--judge-model")
    r.add_argument("--repeats", type=int, default=3)
    r.add_argument("--seed", type=int)
    r.add_argument("--run-budget-usd", default="0.50")
    r.add_argument("--judge-budget-usd", default="0.25")
    r.add_argument("--trigger-budget-usd", default="0.15")
    r.add_argument("--max-cost-usd", default="10.00")
    r.add_argument("--timeout", type=int, default=600)
    r.add_argument("--jobs", type=int, default=1)
    r.add_argument("--keep-env", action="append", default=[])
    r.add_argument("--copy-home", action="append", default=[])
    r.add_argument("--work-root")
    r.add_argument("--no-judge", action="store_true")
    r.add_argument("--no-trigger", action="store_true")
    r.add_argument("--date")
    p = sub.add_parser("report")
    p.add_argument("dir")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        profile, problems = runner.load_profile(args.profile)
        data, more = load_tasks(args.tasks, profile)
        problems += more
        for p in problems:
            print("skill-eval: %s" % p, file=sys.stderr)
        if not problems:
            print("ok: %d tasks, %d near-miss prompts" % (len(data["tasks"]),
                                                          len(data["near_miss"])))
        return 2 if problems else 0
    if args.cmd == "report":
        return write_report(args.dir)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
