import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

from conftest import (DEFAULTS, LEAVES, SCRIPTS, TERMINAL, git, py, run, running, signal_group,
                      wait_for, write)

BUGGY = "def avg(total, n):\n    return total // n\n"
FIXED = "def avg(total, n):\n    if n == 0:\n        return 0\n    return total // n\n"
REPRO_TEST = "import calc\nassert calc.avg(10, 0) == 0\n"          # red on buggy, green after fix
FALSE_TEST = "import calc\nassert calc.avg(10, 2) == 5\n"          # green both before and after
WRONG_TEST = "import calc\nassert calc.avg(10, 0) == 99\n"         # red both before and after
SYNTAX_ERR = "import calc\nassert calc.avg(10, 0) ==\n"            # red for the wrong reason


@pytest.fixture
def bug(repo):
    """A repo with a buggy calc.py committed and fix.patch (outside the repo) that repairs it."""
    write(repo, "calc.py", BUGGY)
    git(repo, "add", "calc.py")
    git(repo, "commit", "-q", "-m", "buggy calc")
    write(repo, "calc.py", FIXED)
    patch = repo.parent / "fix.patch"
    patch.write_bytes(git(repo, "diff").encode("utf-8"))
    git(repo, "checkout", "-q", "calc.py")
    return repo, patch


def gate(repo, patch, test_name, *extra, cmd=None):
    cmd = cmd or [sys.executable, test_name]
    return py("red_green_gate.py", "--fix", str(patch), "--dir", str(repo), *extra, "--", *cmd)


def tree_is_clean(repo):
    return git(repo, "status", "--porcelain", "--untracked-files=no").strip() == ""


def test_red_for_the_wrong_reason_is_caught_by_the_green_step(bug):
    repo, patch = bug
    write(repo, "check.py", SYNTAX_ERR)
    r = gate(repo, patch, "check.py")
    assert r.returncode == 1
    assert "still FAILS after the fix" in r.stdout


def test_red_pattern_must_match_the_failure(bug):
    repo, patch = bug
    write(repo, "check.py", REPRO_TEST)
    assert gate(repo, patch, "check.py", "--red-pattern", "ZeroDivisionError").returncode == 0
    r = gate(repo, patch, "check.py", "--red-pattern", "KeyError")
    assert r.returncode == 1
    assert "wrong reason" in r.stdout
    assert tree_is_clean(repo)


@pytest.mark.parametrize("option,value", [
    ("--red-pattern", "("), ("--red-pattern", "[a"), ("--red-pattern", "*"),
    ("--red-pattern", "(?P<n>a)(?P<n>b)"), ("--red-pattern", "a{4294967296}"),
    ("--red-pattern", "(" * 5000 + ")" * 5000), ("--timeout", "soon"), ("--tail", "x")],
    ids=["open group", "open set", "nothing to repeat", "name twice", "overflow", "deep",
         "timeout", "tail"])
def test_a_bad_option_value_is_a_usage_error_before_anything_runs(bug, option, value):
    """The class of bug: a caller's mistake ends in exit 1, which is the FAIL verdict."""
    repo, patch = bug
    marker = repo / "ran.txt"
    write(repo, "check.py", "open(%r, 'w').close()\n%s" % (str(marker), REPRO_TEST))
    r = gate(repo, patch, "check.py", option, value)
    assert r.returncode == 2, r.stdout + r.stderr[-500:]
    assert option in r.stderr and "Traceback" not in r.stderr
    assert not marker.exists() and "RED->GREEN" not in r.stdout
    assert tree_is_clean(repo)
    assert gate(repo, patch, "check.py").returncode == 0 and marker.exists()  # the marker works


def test_dirty_tracked_tree_is_refused_and_left_untouched(bug):
    repo, patch = bug
    write(repo, "check.py", REPRO_TEST)
    write(repo, "calc.py", BUGGY + "# local edit\n")
    r = gate(repo, patch, "check.py")
    assert r.returncode == 2
    assert "uncommitted changes" in r.stderr
    assert (repo / "calc.py").read_text() == BUGGY + "# local edit\n"


def test_staged_change_counts_as_dirty(bug):
    repo, patch = bug
    write(repo, "check.py", REPRO_TEST)
    write(repo, "extra.txt", "x\n")
    git(repo, "add", "extra.txt")
    assert gate(repo, patch, "check.py").returncode == 2


def test_patch_that_does_not_apply_is_a_harness_error(bug):
    repo, patch = bug
    write(repo, "check.py", REPRO_TEST)
    write(repo, "calc.py", "def avg(total, n):\n    return 0\n")
    git(repo, "commit", "-q", "-am", "diverge")
    r = gate(repo, patch, "check.py")
    assert r.returncode == 2
    assert "does not apply" in r.stderr


def test_missing_command_is_a_harness_error_never_red(bug):
    repo, patch = bug
    r = gate(repo, patch, "x", cmd=["definitely-not-a-real-command-xyz"])
    assert r.returncode == 2
    assert "command not found" in r.stderr
    assert tree_is_clean(repo)


def test_timeout_during_the_green_run_restores_the_tree(bug):
    repo, patch = bug
    # Fails fast on the buggy tree; hangs once the fix is applied.
    write(repo, "check.py",
          "import time, calc\n"
          "if calc.avg.__code__.co_argcount and 'n == 0' in open('calc.py').read():\n"
          "    time.sleep(30)\n"
          "assert calc.avg(10, 0) == 0\n")
    r = gate(repo, patch, "check.py", "--timeout", "3")
    assert r.returncode == 2
    assert "timed out" in r.stderr
    assert (repo / "calc.py").read_text() == BUGGY
    assert tree_is_clean(repo)


# The test command: on one tree it hangs, having started a process that writes late.txt 4 s later.
LATE = ("import pathlib, time\n"
        "pathlib.Path('started.txt').write_text('x')\n"
        "time.sleep(4)\n"
        "pathlib.Path('late.txt').write_text('x')\n")
HANGS = ("import subprocess, sys, time\n"
         "if ('n == 0' in open('calc.py').read()) == %r:\n"
         "    subprocess.Popen([sys.executable, 'late.py'])\n"
         "    time.sleep(30)\n"
         "import calc\n"
         "assert calc.avg(10, 0) == 0\n")


@pytest.mark.parametrize("fixed", [False, True], ids=["red run", "green run"])
def test_a_timeout_stops_what_the_command_started(bug, fixed):
    """Issue #75. On Windows only the command itself is stopped, as the header says, so the last
    check is for POSIX. The late process ends by itself, so a failure leaves nothing running."""
    repo, patch = bug
    write(repo, "late.py", LATE)
    write(repo, "check.py", HANGS % fixed)
    r = gate(repo, patch, "check.py", "--timeout", "3")
    assert r.returncode == 2 and "timed out after 3s" in r.stderr, r.stdout + r.stderr
    assert ("[red]" in r.stdout) == fixed  # it hung in the run this case is about
    assert (repo / "calc.py").read_text() == BUGGY
    assert tree_is_clean(repo)
    assert (repo / "started.txt").exists()
    if os.name == "posix":
        time.sleep(5)  # it started before the timeout, so it would have written by now
        assert not (repo / "late.txt").exists()


# --- a signal while the gate runs ---

posix = pytest.mark.skipif(os.name != "posix", reason="no process groups or signals like these")
# The test command: on one tree it hangs, holding a lock, as does a process it started.
HOLDS = ("import fcntl, os, subprocess, sys, time\n"
         "if len(sys.argv) > 1 or ('n == 0' in open('calc.py').read()) == %r:\n"
         "    name = '../held-by-' + (sys.argv[1] if len(sys.argv) > 1 else 'command')\n"
         "    if len(sys.argv) == 1:\n"
         "        subprocess.Popen([sys.executable, __file__, 'child'])\n"
         "    f = open(name + '.tmp', 'w')\n"
         "    fcntl.flock(f, fcntl.LOCK_EX)\n"
         "    os.rename(name + '.tmp', name)\n"
         "    time.sleep(%d)\n"
         "import calc\n"
         "assert calc.avg(10, 0) == 0\n")
# git, but one of its calls first sends the gate's group a signal, as an impatient owner does.
IMPATIENT = """#!%s
import os, signal, sys, time
args = sys.argv[1:]
step = ("take out" if "-R" in args and "--check" not in args else
        "put in" if "apply" in args and "-R" not in args and "--check" not in args else
        "first" if "rev-parse" in args else "")
if step == %r:
    os.killpg(os.getpgid(os.getppid()), signal.SIGINT)
    time.sleep(0.3)
os.execv(%r, ["git"] + args)
"""


class Running:
    """The gate in a process group of its own, as a shell starts it, on a command that hangs on
    the buggy tree or, with `fixed`, on the fixed one."""

    def __init__(self, repo, patch, fixed, ignore="", around=(), sleep=20, stdout=None):
        write(repo, "check.py", HOLDS % (fixed, sleep))
        self.repo = repo
        self.held = [repo.parent / "held-by-command", repo.parent / "held-by-child"]
        self.proc = subprocess.Popen(
            list(around) + [sys.executable, "-c", DEFAULTS, ignore,
                            str(SCRIPTS / "red_green_gate.py"), "--fix", str(patch), "--dir",
                            str(repo), "--", sys.executable, "check.py"],
            stdin=subprocess.PIPE, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.proc.kill()
        self.proc.communicate()

    def until_it_hangs(self):
        assert wait_for(lambda: all(p.exists() for p in self.held), 20)
        assert self.proc.poll() is None and all(map(running, self.held))

    def assert_stopped(self, out, err):
        assert wait_for(lambda: not any(running(p) for p in self.held if p.exists()), 3), (
            "the command runs on")
        assert (self.repo / "calc.py").read_text() == BUGGY and tree_is_clean(self.repo), out + err
        assert "Traceback" not in err and "NOT restored" not in err, err
        assert "PASS" not in out and "FAIL" not in out, out


@posix
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
@pytest.mark.parametrize("fixed", [False, True], ids=["red run", "green run"])
def test_a_signal_stops_the_command_and_restores_the_tree(bug, name, fixed):
    """The command runs in a session of its own, so a signal to the gate's group (Ctrl+C, a closed
    terminal) does not reach it: the gate has to stop it, and take the patch out again."""
    with Running(*bug, fixed) as gate:
        gate.until_it_hangs()
        signal_group(gate.proc, getattr(signal, name))
        out, err = gate.proc.communicate(timeout=10)
        gate.assert_stopped(out, err)
        assert gate.proc.returncode == 2 and "interrupted by " + name in err, err


@posix
@pytest.mark.parametrize("step", ["first", "put in", "take out"])
def test_a_signal_while_git_works_does_not_cut_it_short(bug, monkeypatch, step):
    """`take out` is the second Ctrl+C: the first one stopped the command."""
    shim = write(bug[0].parent, "bin/git", IMPATIENT % (sys.executable, step, shutil.which("git")))
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim.parent), prepend=os.pathsep)
    with Running(*bug, True) as gate:
        if step == "take out":
            gate.until_it_hangs()
            signal_group(gate.proc, signal.SIGINT)
        out, err = gate.proc.communicate(timeout=15)
        gate.assert_stopped(out, err)
        assert gate.proc.returncode == 2 and "interrupted by SIGINT" in err, err


@posix
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_signal_the_gate_was_started_to_ignore_stays_ignored(bug, name):
    """nohup, and a job a shell runs in the background."""
    with Running(*bug, True, ignore=name, sleep=2) as gate:
        gate.until_it_hangs()
        signal_group(gate.proc, getattr(signal, name))
        out, err = gate.proc.communicate(timeout=20)
        assert gate.proc.returncode == 0 and "RED->GREEN: PASS" in out, out + err


@posix
def test_what_a_command_left_running_ends_with_it(bug):
    """The command returned, so no timeout and no signal ends what it started, which could still
    write to the tree while the patch goes in or comes out."""
    repo, patch = bug
    write(repo, "check.py", "import sys\nfixed = 'n == 0' in open('calc.py').read()\n"
          "sys.argv[1:] = ['../left-%s' % fixed]\n" + LEAVES + REPRO_TEST)
    r = gate(repo, patch, "check.py")
    assert r.returncode == 0, r.stdout + r.stderr
    left = [repo.parent / "left-False", repo.parent / "left-True"]
    assert all(p.exists() for p in left)
    assert wait_for(lambda: not any(map(running, left)), 3), "it runs on"
    assert tree_is_clean(repo)


@posix
def test_a_closed_terminal_stops_the_gate(bug):
    """The real thing: everything the gate still prints fails."""
    with Running(*bug, True, around=[sys.executable, "-c", TERMINAL]) as gate:
        gate.until_it_hangs()
        out, err = gate.proc.communicate("", timeout=15)
        assert out.split() == ["2"], out + err
        gate.assert_stopped("", err)


@posix
def test_a_reader_that_is_gone_does_not_change_the_exit_code(bug):
    """A closed terminal ends `| tee` too."""
    reader, writer = os.pipe()
    with Running(*bug, True, stdout=writer) as gate:
        os.close(writer)
        gate.until_it_hangs()
        os.close(reader)
        signal_group(gate.proc, signal.SIGHUP)
        _, err = gate.proc.communicate(timeout=15)
        gate.assert_stopped("", err)
        assert gate.proc.returncode == 2, err


def test_missing_command_separator_and_patch_are_usage_errors(bug):
    repo, patch = bug
    assert py("red_green_gate.py", "--fix", str(patch)).returncode == 2
    r = py("red_green_gate.py", "--fix", str(repo / "nope.patch"), "--dir", str(repo),
           "--", sys.executable, "-c", "pass")
    assert r.returncode == 2


# --- verdict matrix: every runner x scenario; the gate only consumes the command's exit code ---

# (case id, n, expected avg(10, n), gate exit, output fragment)
SCENARIOS = [
    ("pass", 0, 0, 0, "RED->GREEN: PASS"),
    ("false", 2, 5, 1, "false reproduction"),
    ("still_red", 0, 99, 1, "still FAILS after the fix"),
]
UNITTEST_TMPL = (
    "import unittest\nimport calc\n\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_it(self):\n"
    "        self.assertEqual(calc.avg(10, {n}), {want})\n"
)
SH_TMPL = 'cd "$(dirname "$0")" && python_out=$("{py}" -c "import calc; raise SystemExit(calc.avg(10, {n}) != {want})")\n'
RUNNERS = [
    "python",
    "unittest",
    pytest.param("sh", marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh test command")),
]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize("name,n,want,code,fragment", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_verdict_matrix(bug, runner, name, n, want, code, fragment):
    repo, patch = bug
    if runner == "python":
        write(repo, "check.py", "import calc\nassert calc.avg(10, %d) == %d\n" % (n, want))  # untracked, like a generated test
        cmd = [sys.executable, "check.py"]
    elif runner == "unittest":
        write(repo, "check_ut.py", UNITTEST_TMPL.format(n=n, want=want))
        cmd = [sys.executable, "-m", "unittest", "check_ut"]
    else:
        write(repo, "check.sh", SH_TMPL.format(py=sys.executable, n=n, want=want))
        cmd = ["sh", str(repo / "check.sh")]
    r = gate(repo, patch, None, cmd=cmd)
    assert r.returncode == code, r.stdout + r.stderr
    assert fragment in r.stdout
    assert tree_is_clean(repo)
    if runner == "python" and name == "pass":
        assert (repo / "calc.py").read_text() == BUGGY
        assert (repo / "check.py").exists()  # the test under evaluation is left alone


@pytest.mark.parametrize("warm_cache", [False, True], ids=["cold", "cached"])
@pytest.mark.parametrize("runner", RUNNERS)
def test_same_size_fix_in_same_timestamp_second(repo, runner, warm_cache, monkeypatch):
    buggy = "value = 0\n"
    fixed = "value = 1\n"
    assert len(buggy) == len(fixed)
    source = write(repo, "calc.py", buggy)
    git(repo, "add", "calc.py")
    git(repo, "commit", "-q", "-m", "buggy value")
    write(repo, "calc.py", fixed)
    patch = repo.parent / "fix.patch"
    patch.write_bytes(git(repo, "diff").encode("utf-8"))
    git(repo, "checkout", "-q", "calc.py")
    # Pin both runs to the same timestamp second without racing the wall clock.
    timestamp = 1700000000
    os.utime(str(source), (timestamp, timestamp))
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    if warm_cache:
        result = run([sys.executable, "-c", "import calc"], cwd=str(repo))
        assert result.returncode == 0, result.stderr
    cached = {path: path.read_bytes() for path in repo.rglob("*.pyc")}
    assert bool(cached) == warm_cache
    body = "import os\nos.utime('calc.py', ({0}, {0}))\nimport calc\n".format(timestamp)
    if runner == "unittest":
        # unittest exits 5 (NO TESTS RAN) on 3.12+ when the module it imports has no TestCase.
        body += ("import unittest\n\n\n"
                 "class T(unittest.TestCase):\n"
                 "    def test_value(self):\n"
                 "        self.assertEqual(calc.value, 1)\n")
    else:
        body += "assert calc.value == 1\n"
    write(repo, "check.py", body)
    if runner == "python":
        cmd = [sys.executable, "check.py"]
    elif runner == "unittest":
        cmd = [sys.executable, "-m", "unittest", "check"]
    else:
        write(repo, "check.sh", '"{0}" check.py\n'.format(sys.executable))
        cmd = ["sh", str(repo / "check.sh")]
    result = gate(repo, patch, None, cmd=cmd)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RED->GREEN: PASS" in result.stdout
    assert source.read_text() == buggy
    assert tree_is_clean(repo)
    assert {path: path.read_bytes() for path in repo.rglob("*.pyc")} == cached


# --- --dir below the top level: the fix touches files outside it (issue #54) ---

CORE_BUGGY = "VALUE = 1\n"
CORE_FIXED = "VALUE = 2\n"
CORE_TEST = ("import os, sys\n"
             "sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), %r))\n"
             "import core\n"
             "assert core.VALUE == 2\n")


@pytest.fixture
def mono(repo):
    """A repo with lib/core.py committed, a nested pkg/sub folder, and fix.patch for lib/core.py."""
    write(repo, "lib/core.py", CORE_BUGGY)
    write(repo, "pkg/sub/README", "package\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "buggy core")
    write(repo, "lib/core.py", CORE_FIXED)
    patch = repo.parent / "fix.patch"
    patch.write_bytes(git(repo, "diff").encode("utf-8"))
    git(repo, "checkout", "-q", "lib/core.py")
    return repo, patch


# Every --dir position against a fix outside it: the whole patch applies and the verdict is PASS.
@pytest.mark.parametrize("subdir", [".", "lib", "pkg", "pkg/sub"])
def test_fix_outside_dir_is_applied_from_the_top_level(mono, subdir):
    repo, patch = mono
    run_dir = repo / subdir
    lib = os.path.relpath(str(repo / "lib"), str(run_dir))
    write(run_dir, "check_core.py", CORE_TEST % lib)
    r = py("red_green_gate.py", "--fix", str(patch), "--dir", str(run_dir),
           "--", sys.executable, "check_core.py")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RED->GREEN: PASS" in r.stdout
    assert (repo / "lib" / "core.py").read_text() == CORE_BUGGY
    assert tree_is_clean(repo)


def test_new_file_outside_dir_is_applied_from_the_top_level(repo):
    write(repo, "pkg/README", "package\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    write(repo, "lib/core.py", CORE_FIXED)
    git(repo, "add", "-N", "lib/core.py")
    patch = repo.parent / "add.patch"
    patch.write_bytes(git(repo, "diff").encode("utf-8"))
    git(repo, "rm", "-q", "--cached", "lib/core.py")
    (repo / "lib" / "core.py").unlink()
    write(repo, "pkg/check_core.py", CORE_TEST % os.path.join("..", "lib"))
    r = py("red_green_gate.py", "--fix", str(patch), "--dir", str(repo / "pkg"),
           "--", sys.executable, "check_core.py")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RED->GREEN: PASS" in r.stdout
    assert not (repo / "lib" / "core.py").exists()
    assert tree_is_clean(repo)


# --- class-level check: a git step that exits 0 having done less than asked is a harness error ---

def _gate_module():
    sys.path.insert(0, str(SCRIPTS))
    try:
        import red_green_gate
    finally:
        sys.path.remove(str(SCRIPTS))
    return red_green_gate


def test_skip_detector_reads_gits_real_message(mono):
    repo, patch = mono
    rg = _gate_module()
    proc = rg.run_git(repo / "pkg", "apply", "-v", "--check", str(patch))
    assert proc.returncode == 0  # git itself reports success: that is the trap
    assert rg.skipped(proc) == ["lib/core.py"]
    assert rg.skipped(rg.run_git(repo, "apply", "-v", "--check", str(patch))) == []


def test_patch_not_in_the_tree_after_apply_is_a_harness_error(mono):
    repo, patch = mono
    rg = _gate_module()
    top = rg.top_level(repo / "pkg" / "sub")
    with pytest.raises(rg.HarnessError, match="not fully in the tree"):
        rg.assert_fully_applied(top, patch)  # git apply "succeeded" but changed nothing
    git(repo, "apply", str(patch))
    rg.assert_fully_applied(top, patch)
    git(repo, "apply", "-R", str(patch))


def _git_from_pkg(rg, repo, monkeypatch, which):
    """Run one kind of git apply call from repo/pkg, as the old gate did: real git, real skip."""
    real = rg.run_git

    def run_git(root, *args):
        if args[0] == "apply" and [a for a in args[1:-1]] == which:
            root = repo / "pkg"
        return real(root, *args)
    monkeypatch.setattr(rg, "run_git", run_git)


def test_gate_refuses_a_skipped_file_in_preflight(mono, monkeypatch, capsys):
    repo, patch = mono
    rg = _gate_module()
    _git_from_pkg(rg, repo, monkeypatch, ["-v", "--check"])
    with pytest.raises(rg.HarnessError, match="would skip part of the fix patch: lib/core.py"):
        rg.gate(repo / "pkg", patch, [sys.executable, "-c", "raise SystemExit(1)"], 60, None, 5)
    assert tree_is_clean(repo)


def test_gate_refuses_an_apply_that_changed_nothing(mono, monkeypatch, capsys):
    repo, patch = mono
    rg = _gate_module()
    _git_from_pkg(rg, repo, monkeypatch, [])  # the plain `git apply PATCH` skips lib/core.py
    with pytest.raises(rg.HarnessError, match="not fully in the tree"):
        rg.gate(repo / "pkg", patch, [sys.executable, "-c", "raise SystemExit(1)"], 60, None, 5)
    out = capsys.readouterr()
    assert "RED->GREEN: FAIL" not in out.out
    assert "NOT restored" not in out.err  # the tree was never changed, so say nothing false
    assert (repo / "lib" / "core.py").read_text() == CORE_BUGGY
    assert tree_is_clean(repo)


@pytest.mark.outside_checkout  # inside a checkout, --dir would resolve to that checkout
def test_dir_outside_any_repository_is_a_harness_error(tmp_path):
    patch = write(tmp_path, "fix.patch", "")
    r = py("red_green_gate.py", "--fix", str(patch), "--dir", str(tmp_path),
           "--", sys.executable, "-c", "pass")
    assert r.returncode == 2
    assert "not a git working tree" in r.stderr
