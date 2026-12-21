"""The agent runs as the harness's user, so it can lower the harness's own resource limits
(prlimit on its parent) and make the harness fail after the session: no file handle left while
grading, or poll() refusing to wait on the session's output. That is the session's doing. The
harness reads every RLIMIT_* the platform has before the agent starts and again afterwards; a
lower limit fails the session, named in the record, never infra. A lowered soft limit is put
back; a lowered hard limit is not raised, so the run stops. A limit lowered while no session
runs is put back, or stops the run, and is never infra; the agent, exit_zero and the judge start
with the limits the run started with.

Every session that lowers a limit runs in a child Python of its own (the harness), so no limit
ever touches pytest or the shell: the stand-in agent lowers only the limits of the process named
by FAKE_HARNESS_PID, and only when that is its parent, and the child's own hooks lower only its
own."""
import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_skill_eval import (GOOD_SKILL, SCRIPTS, env, fake_profile, needs_handles,  # noqa: F401
                             report, run_eval, runner, skill_eval, variant)

TESTS = Path(__file__).resolve().parent
try:
    import resource
except ImportError:  # Windows
    resource = None
needs_resource = pytest.mark.skipif(resource is None, reason="no resource limits here")
needs_prlimit = pytest.mark.skipif(not hasattr(resource, "prlimit"),
                                   reason="needs resource.prlimit to lower a parent's limit")
FAR = 1 << 44  # 16 TiB: lower than unlimited, far above anything the harness uses

CHILD = r"""
import json, os, pathlib, resource, sys, time
sys.path[:0] = [sys.argv[1], sys.argv[2]]
args = json.loads(sys.argv[3])
os.environ["FAKE_HARNESS_PID"] = str(os.getpid())
keep = ["FAKE_HARNESS_PID"]
for name in ("FAKE_OUT", "FAKE_SHOW_LIMITS"):
    if args.get(name):
        os.environ[name] = args[name]
        keep.append(name)
NAMES = sorted(n for n in dir(resource) if n.startswith("RLIMIT_"))
start = {n: resource.getrlimit(getattr(resource, n)) for n in NAMES}
from test_skill_eval import runner, skill_eval, fake_profile
import blind
runner.iso.INSTRUCTION_ENTRIES = ("SKILL_EVAL_TEST_INSTRUCTIONS.md",)
real_grade, real_sweep, real_remove, real_pairs = (runner.grade, runner.iso.sweep,
                                                   runner.remove_run, blind.pairs)
calls = {"sweep": 0, "remove": 0}


def lower(spec):
    # As a process the session left could: soft (and, for "hard", the hard limit too).
    name, soft = spec[0], spec[1]
    which = getattr(resource, name)
    hard = soft if len(spec) > 2 and spec[2] == "hard" else resource.getrlimit(which)[1]
    resource.setrlimit(which, (soft, hard))


def grade(*a, **k):
    # Before grading: let the agent's helper put the limits back, or lower one here, as a
    # process the session left could. mkdir and isdir need no file handle.
    if args.get("marker"):
        os.mkdir(args["marker"])
        deadline = time.monotonic() + 20
        while not os.path.isdir(args["marker"] + ".done") and time.monotonic() < deadline:
            time.sleep(0.02)
    for spec in args.get("lower_in_grade", []):
        lower(spec)
    return real_grade(*a, **k)


def sweep(*a, **k):
    # The first thing a session does: a limit lowered here lands while it is being set up.
    calls["sweep"] += 1
    out = real_sweep(*a, **k)
    if calls["sweep"] == args.get("lower_at_sweep", [0])[0]:
        lower(args["lower_at_sweep"][1:])
    return out


def remove_run(*a, **k):
    # The last thing a session does, after its last limit check.
    calls["remove"] += 1
    out = real_remove(*a, **k)
    if calls["remove"] == args.get("lower_after_run", [0])[0]:
        lower(args["lower_after_run"][1:])
    return out


def pairs(*a, **k):
    # Just before the judge calls.
    for spec in args.get("lower_before_judge", []):
        lower(spec)
    return real_pairs(*a, **k)


runner.grade, runner.iso.sweep, runner.remove_run, blind.pairs = grade, sweep, remove_run, pairs
if args.get("argv"):
    out = {"code": skill_eval.main(args["argv"] + sum((["--keep-env", n] for n in keep), []))}
else:
    profile, problems = runner.load_profile(fake_profile(pathlib.Path(args["tmp"])))
    out = {"record": runner.session(profile, "Make widget number 1.", args["root"],
                                    "widget-maker", args["skill"], {"README.md": "a repo\n"},
                                    args["checks"], timeout=30, keep=tuple(keep))}
    if args.get("then_skill"):
        out["next"] = runner.session(profile, "Make widget number 1.", args["root"],
                                     "widget-maker", args["then_skill"],
                                     {"README.md": "a repo\n"}, args["checks"], timeout=30,
                                     keep=tuple(keep))
out["limits"] = {n: resource.getrlimit(getattr(resource, n)) for n in NAMES}
out["start"] = start
print(json.dumps(out))
"""


def harness(env, expect_ok=True, *, measured=True, **args):
    """Run CHILD as the harness and return what it printed, with its stderr. measured=False
    runs it without coverage's subprocess hook: for a session that lowers the harness's hard
    RLIMIT_FSIZE, which coverage could not write its data under when the child exits."""
    args.update(tmp=str(env["tmp"]), root=str(env["root"]))
    child_env = dict(os.environ, HOME=str(env["home"]), PYTHONDONTWRITEBYTECODE="1")
    if not measured:
        child_env.pop("COVERAGE_PROCESS_CONFIG", None)
        child_env.pop("COVERAGE_PROCESS_START", None)
    p = subprocess.run([sys.executable, "-c", CHILD, str(TESTS), str(SCRIPTS), json.dumps(args)],
                       capture_output=True, text=True, env=child_env, timeout=300)
    if expect_ok:
        assert p.returncode == 0, p.stderr[-3000:]
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    out["stderr"] = p.stderr
    return out


def lowering(env, name, words, checks=None, **extra):
    skill = variant(env, name, GOOD_SKILL + "\n" + words + "\n")
    checks = checks or [{"type": "file_exists", "path": "out.txt"},
                        {"type": "exit_zero", "command": ["{python}", "-c", "pass"]}]
    return harness(env, skill=str(skill), checks=checks, **extra)


def lower_soft(name):
    """A soft limit for `name`, lower than the current one, that the harness survives."""
    soft, hard = resource.getrlimit(getattr(resource, name))
    if soft == resource.RLIM_INFINITY:
        return FAR
    assert soft > 1, "the %s soft limit here is too low to lower" % name
    return soft - 1


def assert_session_failed(out, limit, checks=2):
    record = out["record"]
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert report.failed(record)
    assert record["error"].startswith("the session lowered the harness's %s " % limit), (
        record["error"])
    assert [c["pass"] for c in record["checks"]] == [False] * checks
    assert record["files"] == {}


def assert_restored(out, name):
    now = resource.getrlimit(getattr(resource, name))  # pytest's own, never changed
    assert tuple(out["limits"][name]) == now, out["limits"]


# --- a soft limit lowered by the session -------------------------------------------------------

@needs_handles
@needs_prlimit
@pytest.mark.parametrize("soft", [3, 0])
def test_a_session_that_lowers_the_harness_file_limit_fails_by_name(env, soft):
    # At 3 the harness has no handle left to grade with (EMFILE); at 0 poll() refuses to wait
    # on the session's output (EINVAL). Neither is the harness's.
    out = lowering(env, "b", "LOWER-LIMIT NOFILE %d" % soft)
    assert_session_failed(out, "RLIMIT_NOFILE")
    assert_restored(out, "RLIMIT_NOFILE")
    assert list(env["root"].iterdir()) == []


@needs_handles
@needs_prlimit
def test_a_lowered_file_limit_put_back_before_grading_still_fails_the_session(env):
    marker = env["tmp"] / "restore"
    out = lowering(env, "b", "RESTORE-LIMITS-ON %s\nLOWER-LIMIT NOFILE 3" % marker,
                   marker=str(marker))
    assert_session_failed(out, "RLIMIT_NOFILE")
    assert_restored(out, "RLIMIT_NOFILE")


@needs_handles
@needs_prlimit
@pytest.mark.parametrize("name", ["AS", "DATA", "NPROC"])
def test_a_session_that_lowers_another_harness_limit_fails_by_name(env, name):
    limit = "RLIMIT_" + name
    out = lowering(env, "b", "LOWER-LIMIT %s %d" % (name, lower_soft(limit)))
    assert_session_failed(out, limit)
    assert_restored(out, limit)


@needs_handles
@needs_prlimit
def test_a_limit_lowered_while_grading_fails_the_session_not_infra(env):
    # As a process the session left could do after it returned: no handle left at the open in
    # grading, which alone would be infra.
    out = lowering(env, "b", "", lower_in_grade=[["RLIMIT_NOFILE", 3]])
    assert_session_failed(out, "RLIMIT_NOFILE")
    assert_restored(out, "RLIMIT_NOFILE")


@needs_handles
@needs_prlimit
def test_a_session_that_lowers_no_limit_is_graded_as_before(env):
    out = lowering(env, "b", "")
    record = out["record"]
    assert record["error"] is None and record["infra"] is False
    assert [c["pass"] for c in record["checks"]] == [True, True]
    assert "stop" not in record


# --- a hard limit lowered by the session -------------------------------------------------------

HARD_NOFILE = 64  # low enough to be lower than any host's, high enough to finish the run


@needs_handles
@needs_prlimit
def test_a_lowered_hard_limit_fails_the_session_and_says_the_run_must_stop(env):
    out = lowering(env, "b", "LOWER-HARD NOFILE %d" % HARD_NOFILE)
    assert_session_failed(out, "RLIMIT_NOFILE")
    assert "hard" in out["record"]["error"], out["record"]["error"]
    assert "does not raise again" in out["record"]["stop"], out["record"]
    assert out["limits"]["RLIMIT_NOFILE"] == [HARD_NOFILE, HARD_NOFILE]


@needs_handles
@needs_prlimit
def test_a_lowered_hard_limit_stops_the_run_and_the_report_says_why(env):
    b = variant(env, "b", GOOD_SKILL + "\nLOWER-HARD NOFILE %d\n" % HARD_NOFILE)
    out_dir = env["tmp"] / "out-hard"
    argv = ["run", "--tasks", str(env["tasks"]), "--a", str(env["a"]), "--b", str(b),
            "--out", str(out_dir), "--profile", str(env["profile"]),
            "--work-root", str(env["root"]), "--seed", "7", "--date", "2026-10-22"]
    out = harness(env, argv=argv)
    assert out["code"] == 3
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    # Task 1, repeat 1 runs A then B; B lowers the limit and nothing runs after it.
    assert [(r["task"], r["version"]) for r in rows] == [("widget-1", "A"), ("widget-1", "B")]
    b_row = rows[1]
    assert b_row["infra"] is False and report.failed(b_row) and not report.infra(b_row)
    assert b_row["error"].startswith("the session lowered the harness's RLIMIT_NOFILE ")
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"] == "task widget-1 repeat 1, B: %s" % b_row["stop"]
    assert "Partial run: %s." % meta["stopped"] in (out_dir / "report.md").read_text(
        encoding="utf-8")


# --- every limit the platform has ------------------------------------------------------------

def platform_limits():
    """Every RLIMIT_* name this platform has, one per limit (aliases share a number)."""
    if resource is None:
        return []
    seen, out = set(), []
    for name in sorted(n for n in dir(resource) if n.startswith("RLIMIT_")):
        if getattr(resource, name) not in seen:
            seen.add(getattr(resource, name))
            out.append(name)
    return out


SHOW_CHECKS = [{"type": "file_exists", "path": "out.txt"},
               {"type": "exit_zero", "command": [
                   "{python}", "-c",
                   "import json, os, resource, signal, sys; json.dump(dict({n: resource.getrlimit("
                   "getattr(resource, n)) for n in dir(resource) if n.startswith('RLIMIT_')}, "
                   "sigxcpu_default=signal.getsignal(signal.SIGXCPU) == signal.SIG_DFL), open("
                   "os.path.join(os.environ['FAKE_SHOW_LIMITS'], 'exit_zero-%d.json' % os.getpid())"
                   ", 'w'))"]}]


def shown(folder, prefix):
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(Path(folder).glob(prefix + "-*.json"),
                            key=lambda p: int(p.stem.rsplit("-", 1)[1]))]


def assert_started_with(limits, start):
    """A child's limits, as it read them, are the harness's at its start."""
    for name, value in start.items():
        assert tuple(limits[name]) == tuple(value), (name, limits[name], value)
    assert limits["sigxcpu_default"] is True


def lower_to(name, kind):
    """A value below the current soft (or hard) limit that the harness survives, or None."""
    soft, hard = resource.getrlimit(getattr(resource, name))
    now = soft if kind == "soft" else hard
    if now == resource.RLIM_INFINITY:
        return FAR
    return now - 1 if now > 1 else None


@needs_handles
@needs_prlimit
@pytest.mark.parametrize("kind", ["soft", "hard"])
@pytest.mark.parametrize("name", platform_limits())
def test_every_harness_limit_lowered_by_a_session_fails_it_by_name(env, name, kind):
    n = lower_to(name, kind)
    if n is None:
        pytest.skip("the %s %s limit here is already %s; it cannot be lowered" % (
            name, kind, resource.getrlimit(getattr(resource, name))))
    show = env["tmp"] / "show"
    show.mkdir()
    word = "LOWER-LIMIT" if kind == "soft" else "LOWER-HARD"
    skill = variant(env, "b", GOOD_SKILL + "\n%s %s %d\n" % (word, name[len("RLIMIT_"):], n))
    out = harness(env, skill=str(skill), checks=SHOW_CHECKS, FAKE_SHOW_LIMITS=str(show),
                  then_skill=None if kind == "hard" else str(env["a"]))
    assert_session_failed(out, name)
    if kind == "hard":
        assert "hard" in out["record"]["error"], out["record"]["error"]
        assert "does not raise again" in out["record"]["stop"], out["record"]
        return
    assert "stop" not in out["record"]
    assert tuple(out["limits"][name]) == tuple(out["start"][name]), out["limits"][name]
    # The next session, and the command its check starts, begin with the limits as they were.
    record = out["next"]
    assert record["error"] is None and [c["pass"] for c in record["checks"]] == [True, True]
    agents = shown(show, "agent")
    assert len(agents) == 2
    assert_started_with(agents[1], out["start"])
    assert_started_with(shown(show, "exit_zero")[0], out["start"])


@needs_handles
@needs_prlimit
def test_a_command_a_check_starts_begins_with_the_limits_the_harness_started_with(env):
    # Lowered while grading, as a process the session left could: exit_zero still starts with
    # the limits the harness had before the session, and the session fails by name.
    show = env["tmp"] / "show"
    show.mkdir()
    soft = resource.getrlimit(resource.RLIMIT_STACK)[0]
    lowered = FAR if soft == resource.RLIM_INFINITY else soft - 4096
    out = lowering(env, "b", "", checks=SHOW_CHECKS, FAKE_SHOW_LIMITS=str(show),
                   lower_in_grade=[["RLIMIT_STACK", lowered], ["RLIMIT_CPU", 1 << 30]])
    assert out["record"]["error"].startswith("the session lowered the harness's RLIMIT_CPU "), (
        out["record"]["error"])
    assert "RLIMIT_STACK" in out["record"]["error"]
    assert_started_with(shown(show, "exit_zero")[0], out["start"])


def run_argv(env, b, out_dir, *extra):
    return ["run", "--tasks", str(env["tasks"]), "--a", str(env["a"]), "--b", str(b),
            "--out", str(out_dir), "--profile", str(env["profile"]),
            "--work-root", str(env["root"]), "--seed", "7", "--date", "2026-10-22"] + list(extra)


@needs_handles
@needs_prlimit
def test_the_judge_and_every_agent_begin_with_the_limits_the_run_started_with(env):
    show = env["tmp"] / "show"
    show.mkdir()
    soft = resource.getrlimit(resource.RLIMIT_STACK)[0]
    lowered = FAR if soft == resource.RLIM_INFINITY else soft - 4096
    # Only B's first session lowers it: the other four pairs are judged.
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nLOWER-LIMIT STACK %d\n" % (
        env["tmp"] / "b-sessions", lowered))
    out_dir = env["tmp"] / "out-judge"
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_SHOW_LIMITS=str(show),
                  lower_before_judge=[["RLIMIT_STACK", lowered], ["RLIMIT_CPU", 1 << 30]])
    assert out["code"] == 1, out["stderr"][-2000:]  # B's first session failed, by name
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    assert len(rows) == 10 and not any(r["infra"] for r in rows)
    assert [r["error"] is None for r in rows] == [True, False] + [True] * 8, rows
    assert rows[1]["error"].startswith("the session lowered the harness's RLIMIT_STACK ")
    agents, judges = shown(show, "agent"), shown(show, "judge")
    assert len(agents) == 10 and len(judges) == 4
    for limits in agents + judges:
        assert_started_with(limits, out["start"])


# --- a session that stops the run --------------------------------------------------------------

@needs_handles
@needs_prlimit
def test_a_session_that_stops_the_run_first_in_its_pair_counts_against_its_version(env):
    # Repeat 2 of the first task runs B first: B lowers a hard limit there, so its partner
    # never runs.
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 2 %s\nLOWER-HARD NOFILE %d\n" % (counter,
                                                                              HARD_NOFILE))
    out_dir = env["tmp"] / "out-nth"
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "2", "--no-trigger"))
    assert out["code"] == 3
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    assert [(r["task"], r["repeat"], r["version"]) for r in rows] == [
        ("widget-1", 0, "A"), ("widget-1", 0, "B"), ("widget-1", 1, "B")]
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"].startswith("task widget-1 repeat 2, B: the session lowered the "
                                      "harness's RLIMIT_NOFILE "), meta["stopped"]
    text = (out_dir / "report.md").read_text(encoding="utf-8")
    failed = text.split("## Failed sessions", 1)[1].split("##", 1)[0]
    assert "task widget-1 repeat 2, B: the session lowered" in failed
    if "## Left out" in text:
        assert "repeat 2, B" not in text.split("## Left out", 1)[1].split("##", 1)[0]
    assert "fix any outage" not in text
    assert "The judge did not run" in text
    results = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert results["completion"]["A"] == [1, 1]
    assert results["completion"]["B"] == [1, 2]
    assert results["checks"]["B"] == [1, 2]


# --- a limit lowered between sessions ---------------------------------------------------------

@needs_handles
@needs_prlimit
def test_a_limit_lowered_while_the_next_session_is_set_up_stops_the_run_not_infra(env):
    # As a process an earlier session left could do: the third session's setup has no handle.
    out_dir = env["tmp"] / "out-between"
    out = harness(env, argv=run_argv(env, env["a"], out_dir, "--repeats", "1", "--no-trigger",
                                     "--no-judge"),
                  lower_at_sweep=[3, "RLIMIT_NOFILE", 3])
    assert out["code"] == 3, out["stderr"][-2000:]
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    assert not any(r["infra"] for r in rows), [r["error"] for r in rows]
    assert [(r["task"], r["version"]) for r in rows] == [("widget-1", "A"), ("widget-1", "B")]
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert "lowered between sessions" in meta["stopped"], meta["stopped"]
    assert "task widget-2 repeat 1, A did not run" in meta["stopped"], meta["stopped"]
    assert tuple(out["limits"]["RLIMIT_NOFILE"]) == tuple(out["start"]["RLIMIT_NOFILE"])


@needs_handles
@needs_prlimit
def test_a_soft_limit_lowered_after_a_session_is_put_back_before_the_next(env):
    out_dir = env["tmp"] / "out-after"
    out = harness(env, argv=run_argv(env, env["a"], out_dir, "--repeats", "1", "--no-trigger",
                                     "--no-judge"),
                  lower_after_run=[2, "RLIMIT_NOFILE", 3])
    assert out["code"] == 0, out["stderr"][-2000:]
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    assert len(rows) == 10
    assert all(r["error"] is None and not r["infra"] for r in rows), [r["error"] for r in rows]
    assert tuple(out["limits"]["RLIMIT_NOFILE"]) == tuple(out["start"]["RLIMIT_NOFILE"])


@needs_handles
@needs_prlimit
def test_a_hard_limit_lowered_after_a_session_stops_the_run_not_infra(env):
    out_dir = env["tmp"] / "out-after-hard"
    out = harness(env, argv=run_argv(env, env["a"], out_dir, "--repeats", "1", "--no-trigger",
                                     "--no-judge"),
                  lower_after_run=[2, "RLIMIT_NOFILE", HARD_NOFILE, "hard"])
    assert out["code"] == 3, out["stderr"][-2000:]
    rows = skill_eval.read_rows(out_dir / "runs.jsonl")
    assert [(r["task"], r["version"], r["error"]) for r in rows] == [
        ("widget-1", "A", None), ("widget-1", "B", None)]
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert "lowered between sessions" in meta["stopped"], meta["stopped"]


# --- the limit check itself, with getrlimit and setrlimit stood in for --------------------------

@needs_resource
def test_limits_lowered_reads_unlimited_as_highest_and_puts_soft_limits_back(monkeypatch):
    inf = resource.RLIM_INFINITY
    before = {"RLIMIT_NOFILE": (1024, 4096), "RLIMIT_AS": (inf, inf), "RLIMIT_DATA": (inf, inf),
              "RLIMIT_NPROC": (500, 500)}
    now = {"RLIMIT_NOFILE": (3, 4096), "RLIMIT_AS": (FAR, inf), "RLIMIT_DATA": (inf, inf),
           "RLIMIT_NPROC": (100, 200)}
    by_number = {getattr(resource, n): n for n in before}
    put = []
    monkeypatch.setattr(runner.resource, "getrlimit", lambda which: now[by_number[which]])
    monkeypatch.setattr(runner.resource, "setrlimit",
                        lambda which, limits: put.append((by_number[which], tuple(limits))))
    why, hard = runner.limits_lowered(before)
    assert hard is True
    assert why == ("the session lowered the harness's RLIMIT_AS soft limit, RLIMIT_NOFILE soft "
                   "limit, RLIMIT_NPROC soft and hard limits")
    # Each soft limit goes back, as far as the hard limit now allows.
    assert sorted(put) == [("RLIMIT_AS", (inf, inf)), ("RLIMIT_NOFILE", (1024, 4096)),
                           ("RLIMIT_NPROC", (200, 200))]
    assert runner.limits_lowered({"RLIMIT_DATA": (inf, inf)}) is None


# --- an error reading the session's output ----------------------------------------------------

def session(env, checks=()):
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, "Make widget number 1.", env["root"], "widget-maker",
                          env["a"], {"README.md": "a repo\n"}, list(checks), timeout=20)


@needs_handles
def test_an_oserror_reading_the_session_is_the_session_failure(env, monkeypatch):
    real = subprocess.Popen.communicate
    raised = []

    def communicate(self, *args, **kwargs):
        if not raised:
            raised.append(self.pid)
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    record = session(env, [{"type": "output_contains", "pattern": "GOOD"}])
    assert raised
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"].startswith("the session's output could not be read: OSError: ")
    assert not record["error"].startswith("could not start")
    assert [c["pass"] for c in record["checks"]] == [False]
    assert list(env["root"].iterdir()) == []


@needs_handles
def test_an_oserror_starting_the_agent_is_still_could_not_start(env, monkeypatch):
    def popen(*args, **kwargs):
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    record = session(env, [{"type": "output_contains", "pattern": "GOOD"}])
    assert record["infra"] is True and report.infra(record)
    assert record["error"].startswith("could not start: PermissionError: ")


# --- a record that cannot be written (more in test_skill_eval_records.py) ---------------------

def test_log_add_reports_a_write_error_instead_of_raising(tmp_path, capsys):
    log = skill_eval.Log(tmp_path)  # a folder: open() for append fails
    assert log.add({"task": "t"}) is False
    assert "could not write a record to %s" % tmp_path in capsys.readouterr().err
