"""The agent runs as the harness's user, so it can lower the harness's own resource limits
(prlimit on its parent) and make the harness fail after the session: no file handle left while
grading, or poll() refusing to wait on the session's output. That is the session's doing. The
harness reads its RLIMIT_NOFILE, RLIMIT_AS, RLIMIT_DATA and RLIMIT_NPROC before the agent starts
and again afterwards; a lower limit fails the session, named in the record, never infra. A
lowered soft limit is put back; a lowered hard limit is not raised, so the run stops.

Every session that lowers a limit runs in a child Python of its own (the harness), so no limit
ever touches pytest or the shell: the stand-in agent lowers only the limits of the process named
by FAKE_HARNESS_PID, and only when that is its parent."""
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
from test_skill_eval import runner, skill_eval, fake_profile
runner.iso.INSTRUCTION_ENTRIES = ("SKILL_EVAL_TEST_INSTRUCTIONS.md",)
real_grade = runner.grade


def grade(*a, **k):
    # Before grading: let the agent's helper put the limits back, or lower one here, as a
    # process the session left could. mkdir and isdir need no file handle.
    if args.get("marker"):
        os.mkdir(args["marker"])
        deadline = time.monotonic() + 20
        while not os.path.isdir(args["marker"] + ".done") and time.monotonic() < deadline:
            time.sleep(0.02)
    for name, soft in args.get("lower_in_grade", []):
        which = getattr(resource, name)
        resource.setrlimit(which, (soft, resource.getrlimit(which)[1]))
    return real_grade(*a, **k)


runner.grade = grade
if args.get("argv"):
    out = {"code": skill_eval.main(args["argv"] + ["--keep-env", "FAKE_HARNESS_PID"])}
else:
    profile, problems = runner.load_profile(fake_profile(pathlib.Path(args["tmp"])))
    out = {"record": runner.session(profile, "Make widget number 1.", args["root"],
                                    "widget-maker", args["skill"], {"README.md": "a repo\n"},
                                    args["checks"], timeout=30, keep=("FAKE_HARNESS_PID",))}
out["limits"] = {n: resource.getrlimit(getattr(resource, n))
                 for n in ("RLIMIT_NOFILE", "RLIMIT_AS", "RLIMIT_DATA", "RLIMIT_NPROC")}
print(json.dumps(out))
"""


def harness(env, **args):
    """Run CHILD as the harness and return what it printed."""
    args.update(tmp=str(env["tmp"]), root=str(env["root"]))
    child_env = dict(os.environ, HOME=str(env["home"]), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-c", CHILD, str(TESTS), str(SCRIPTS), json.dumps(args)],
                       capture_output=True, text=True, env=child_env, timeout=180)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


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
    assert meta["stopped"] == b_row["stop"]
    assert "Partial run: %s." % b_row["stop"] in (out_dir / "report.md").read_text(
        encoding="utf-8")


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


# --- a record that cannot be written ----------------------------------------------------------

def test_log_add_reports_a_write_error_instead_of_raising(tmp_path, capsys):
    log = skill_eval.Log(tmp_path)  # a folder: open() for append fails
    assert log.add({"task": "t"}) is False
    assert "could not write a record to %s" % tmp_path in capsys.readouterr().err


@needs_handles
def test_a_record_that_cannot_be_written_stops_the_run_with_a_report(env, monkeypatch, capsys):
    real_open = open

    def failing_open(path, *args, **kwargs):
        if Path(path).name == "runs.jsonl":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(skill_eval, "open", failing_open, raising=False)
    code, out = run_eval(env, env["a"], "--repeats", "1", "--no-trigger")
    assert code == 3
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"].startswith("a record could not be written to runs.jsonl")
    assert (out / "report.md").is_file()
    assert "could not write a record to" in capsys.readouterr().err
