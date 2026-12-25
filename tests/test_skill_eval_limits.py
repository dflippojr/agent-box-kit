"""A session can leave a file far larger than the harness should read, a check can name a path
the readers refuse, and grading can raise anything. None of these may turn the session's own
result into infra. Every read is capped by the file's size before it starts: a file check on a
file over 1 MiB fails ("is too large"), and the snapshot names a file over FILE_LIMIT * 4 + 1
bytes as "(too large, not read)". Only an OSError of the harness running out of handles or
memory (EMFILE, ENFILE, ENOMEM) makes the record infra, wherever it is raised while grading;
any other error is a failed check that names the error's type."""
import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_skill_eval import (GOOD_SKILL, SCRIPTS, env, fake_profile, needs_handles,  # noqa: F401
                             report, runner, skill_eval, variant)

TOO_LARGE = "(too large, not read)"
CHECK_LIMIT = 1 << 20  # the file checks' cap, in bytes
SNAPSHOT_LIMIT = 4000 * 4 + 1  # the snapshot's cap: FILE_LIMIT characters at 4 bytes each, + 1
HUGE = 3 << 30  # a sparse file this long: far past the memory limit the child runs under
TESTS = Path(__file__).resolve().parent


def session(env, skill, checks, files=None, prompt="Make widget number 1.", timeout=20):
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, prompt, env["root"], "widget-maker", skill,
                          files or {"README.md": "a repo\n"}, checks, timeout=timeout)


def sparse(path, size):
    with open(str(path), "wb") as f:
        f.truncate(size)


def armed_during_grade(monkeypatch, target, name, error):
    """Make `target.name` raise error() the first time it is called inside grade(). It is put in
    place only while grade() runs: handles_ok() looks for the real os.open in
    os.supports_dir_fd before the session."""
    real, real_grade = getattr(target, name), runner.grade
    raised = []

    def failing(*args, **kwargs):
        if not raised:
            raised.append(args)
            raise error()
        return real(*args, **kwargs)

    def grade(*args, **kwargs):
        setattr(target, name, failing)
        try:
            return real_grade(*args, **kwargs)
        finally:
            setattr(target, name, real)

    monkeypatch.setattr(runner, "grade", grade)
    return raised


def no_handle(code):
    return OSError(code, os.strerror(code))


# --- a huge file, under a memory limit --------------------------------------------------------

# Run in a child process of its own, so the address-space limit never touches pytest or the
# shell: the limit is the child's current size plus 768 MiB, as a small CI runner might have.
CHILD = r"""
import json, resource, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
args = json.loads(sys.argv[3])
size = 0
with open("/proc/self/status") as f:
    for line in f:
        if line.startswith("VmSize:"):
            size = int(line.split()[1]) * 1024
from test_skill_eval import runner, fake_profile
runner.iso.INSTRUCTION_ENTRIES = ("SKILL_EVAL_TEST_INSTRUCTIONS.md",)
limit = size + (768 << 20)
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
profile, problems = runner.load_profile(fake_profile(__import__("pathlib").Path(args["tmp"])))
record = runner.session(profile, "Make widget number 1.", args["root"], "widget-maker",
                        args["skill"], {"README.md": "a repo\n"}, args["checks"], timeout=30)
print(json.dumps(record))
"""


def limited_session(env, skill, checks):
    if not os.path.isfile("/proc/self/status"):
        pytest.skip("needs /proc/self/status to size the memory limit")
    pytest.importorskip("resource")
    args = {"tmp": str(env["tmp"]), "root": str(env["root"]), "skill": str(skill),
            "checks": checks}
    child_env = dict(os.environ, HOME=str(env["home"]), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-c", CHILD, str(TESTS), str(SCRIPTS), json.dumps(args)],
                       capture_output=True, text=True, env=child_env, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@needs_handles
def test_a_huge_file_at_a_checked_path_fails_its_check_under_a_memory_limit(env):
    b = variant(env, "huge", GOOD_SKILL + "\nSPARSE out.txt %d\n" % HUGE)
    checks = [{"type": "file_contains", "path": "out.txt", "pattern": "GOOD"},
              {"type": "output_contains", "pattern": "GOOD"}]
    record = limited_session(env, b, checks)
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    assert [(c["pass"], c["detail"]) for c in record["checks"]] == [
        (False, "is too large"), (True, "")]
    assert record["files"]["out.txt"] == TOO_LARGE
    assert list(env["root"].iterdir()) == []  # the run folder, sparse file and all, is gone


@needs_handles
def test_a_huge_file_at_an_unchecked_path_is_named_too_large_under_a_memory_limit(env):
    b = variant(env, "huge", GOOD_SKILL + "\nSPARSE big.bin %d\n" % HUGE)
    checks = [{"type": "file_contains", "path": "out.txt", "pattern": "GOOD"}]
    record = limited_session(env, b, checks)
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    assert [c["pass"] for c in record["checks"]] == [True]
    assert record["files"] == {"out.txt": "GOOD widget\n", "big.bin": TOO_LARGE}
    assert list(env["root"].iterdir()) == []


# --- the caps' boundaries ---------------------------------------------------------------------

@needs_handles
def test_a_file_check_reads_up_to_1_mib_and_fails_past_it(tmp_path):
    (tmp_path / "src").mkdir()
    sparse(tmp_path / "src" / "edge.bin", CHECK_LIMIT)
    sparse(tmp_path / "src" / "over.bin", CHECK_LIMIT + 1)
    data, why = runner.read_under(str(tmp_path), "src/edge.bin")
    assert why is None and len(data) == CHECK_LIMIT
    assert runner.read_under(str(tmp_path), "src/over.bin") == (None, TOO_LARGE)
    checks = [{"type": t, "path": "src/over.bin", "pattern": "x"} for t in (
        "file_exists", "file_absent", "file_unchanged", "file_contains", "file_not_contains")]
    graded = runner.grade(checks, str(tmp_path), "", [], files={"src/over.bin": ""})
    assert [(c["pass"], c["detail"]) for c in graded] == [(False, "is too large")] * 5


@needs_handles
def test_the_snapshot_reads_up_to_its_cap_and_names_a_larger_file(tmp_path):
    (tmp_path / "edge.txt").write_bytes(b"y" * SNAPSHOT_LIMIT)
    (tmp_path / "over.txt").write_bytes(b"y" * (SNAPSHOT_LIMIT + 1))
    shown = runner.snapshot(str(tmp_path), {})
    assert shown["edge.txt"] == "y" * 4000 + "\n(cut)"
    assert shown["over.txt"] == TOO_LARGE


@needs_handles
def test_an_unchanged_fixture_larger_than_the_snapshot_cap_stays_hidden(tmp_path):
    text = "z" * (SNAPSHOT_LIMIT + 10)
    (tmp_path / "big.txt").write_text(text)
    assert runner.snapshot(str(tmp_path), {"big.txt": text}) == {}
    assert runner.deletions(str(tmp_path), {"big.txt": text}) == ([], {})


@needs_handles
def test_a_changed_fixture_over_the_check_cap_is_named_in_the_diffs(tmp_path):
    sparse(tmp_path / "README.md", CHECK_LIMIT + 1)
    assert runner.deletions(str(tmp_path), {"README.md": "a repo\n"}) == (
        [], {"README.md": TOO_LARGE})


def test_a_file_that_grows_after_its_size_is_read_is_still_capped(tmp_path, monkeypatch):
    path = tmp_path / "grows.bin"
    path.write_bytes(b"g" * 50)
    real = os.fstat

    def fstat(fd):  # the size it had before it grew
        st = list(real(fd))
        st[6] = 5
        return os.stat_result(st)

    monkeypatch.setattr(os, "fstat", fstat)
    fd = os.open(str(path), os.O_RDONLY)
    assert runner._read_open(fd, 10) == (None, TOO_LARGE)
    fd = os.open(str(path), os.O_RDONLY)
    assert runner._read_open(fd, 50) == (b"g" * 50, None)


def test_a_skill_md_over_the_cap_is_refused_by_name(tmp_path):
    skill = tmp_path / "s"
    skill.mkdir()
    sparse(skill / "SKILL.md", CHECK_LIMIT + 1)
    with pytest.raises(ValueError, match="SKILL.md is over 1048576 bytes; not read"):
        skill_eval.skill_meta(skill)


# --- a check path holding NUL -----------------------------------------------------------------

def test_rel_ok_refuses_a_path_holding_nul():
    assert runner.rel_ok("a\0b") is False
    assert runner.rel_ok("out.txt") is True


@needs_handles
def test_a_check_path_holding_nul_is_a_failed_check_not_infra(env):
    checks = [{"type": "file_exists", "path": "out\0.txt"},
              {"type": "file_exists", "path": "out.txt"}]
    record = session(env, env["a"], checks)
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    assert [(c["pass"], c["detail"]) for c in record["checks"]] == [
        (False, "grading error: ValueError"), (True, "")]


# --- any other error while grading or taking the snapshot -------------------------------------

ERRORS = [ValueError("odd"), KeyError("k"), RecursionError("deep"), MemoryError()]


@needs_handles
@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_an_error_in_a_file_check_fails_that_check_not_the_record(env, monkeypatch, error):
    raised = armed_during_grade(monkeypatch, runner, "read_under", lambda: error)
    checks = [{"type": "file_exists", "path": "out.txt"},
              {"type": "output_contains", "pattern": "GOOD"}]
    record = session(env, env["a"], checks)
    assert raised, record["error"]
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    assert [(c["pass"], c["detail"]) for c in record["checks"]] == [
        (False, "grading error: %s" % type(error).__name__), (True, "")]
    assert record["files"] == {"out.txt": "GOOD widget\n"}  # the snapshot still ran


@needs_handles
@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_an_error_out_of_grade_fails_every_check_not_the_record(env, monkeypatch, error):
    def grade(*args, **kwargs):
        raise error

    monkeypatch.setattr(runner, "grade", grade)
    checks = [{"type": "file_exists", "path": "out.txt"},
              {"type": "output_contains", "pattern": "GOOD"}]
    record = session(env, env["a"], checks)
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    detail = "grading error: %s" % type(error).__name__
    assert [(c["pass"], c["detail"]) for c in record["checks"]] == [(False, detail)] * 2
    assert record["files"] == {"out.txt": "GOOD widget\n"}  # the snapshot still ran


@needs_handles
@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_an_error_taking_the_snapshot_is_a_failed_check_not_infra(env, monkeypatch, error):
    def snapshot(*args, **kwargs):
        raise error

    monkeypatch.setattr(runner, "snapshot", snapshot)
    record = session(env, env["a"], [{"type": "file_exists", "path": "out.txt"}])
    assert record["infra"] is False and not report.infra(record), record["error"]
    assert record["error"] is None
    assert [(c["check"], c["pass"], c["detail"]) for c in record["checks"]] == [
        ("file_exists out.txt", True, ""),
        ("snapshot", False, "snapshot error: %s" % type(error).__name__)]
    assert not report.passed(record)


@needs_handles
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE, errno.ENOMEM],
                         ids=errno.errorcode.get)
def test_no_handle_left_taking_the_snapshot_is_infra(env, monkeypatch, code):
    def snapshot(*args, **kwargs):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(runner, "snapshot", snapshot)
    record = session(env, env["a"], [{"type": "file_exists", "path": "out.txt"}])
    assert record["infra"] is True and report.infra(record), record["error"]
    assert record["error"].startswith("snapshot failed: OSError: ")


# --- no handle left at an open while grading --------------------------------------------------

def assert_infra_undecided(record, checks):
    assert record["infra"] is True and report.infra(record), record["error"]
    assert record["error"].startswith("grading failed: OSError: ")
    assert [c["pass"] for c in record["checks"]] == [None] * len(checks)
    assert record["cost_usd"] == 0.02


@needs_handles
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=errno.errorcode.get)
@pytest.mark.parametrize("path", ["out.txt", "src/x.txt"], ids=["file", "folder"])
def test_no_handle_left_at_an_open_while_grading_makes_the_record_infra(env, monkeypatch, code,
                                                                       path):
    # out.txt reaches the open of the file (read_at); src/x.txt the open of src first.
    raised = armed_during_grade(monkeypatch, os, "open", lambda: no_handle(code))
    checks = [{"type": "file_exists", "path": path}]
    record = session(env, env["a"], checks, files={"README.md": "a repo\n", "src/x.txt": "x\n"})
    assert raised, record["error"]
    assert_infra_undecided(record, checks)
    assert list(env["root"].iterdir()) == []


@needs_handles
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=errno.errorcode.get)
def test_no_handle_left_starting_exit_zero_makes_the_record_infra(env, monkeypatch, code):
    raised = armed_during_grade(monkeypatch, runner.subprocess, "Popen",
                                lambda: no_handle(code))
    checks = [{"type": "exit_zero", "command": ["{python}", "-c", "pass"]}]
    record = session(env, env["a"], checks)
    assert raised, record["error"]
    assert_infra_undecided(record, checks)


@needs_handles
def test_exit_zero_that_cannot_start_for_another_reason_still_fails(env):
    checks = [{"type": "exit_zero", "command": ["no-such-command-here"]}]
    record = session(env, env["a"], checks)
    assert record["infra"] is False and record["error"] is None
    assert [(c["pass"], c["detail"]) for c in record["checks"]] == [
        (False, "FileNotFoundError")]


@needs_handles
@pytest.mark.parametrize("where", ["open", "listing", "look"])
@pytest.mark.parametrize("code", [errno.EMFILE, errno.EACCES], ids=errno.errorcode.get)
def test_the_walker_raises_no_handle_left_and_names_any_other_error(tmp_path, monkeypatch,
                                                                    where, code):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("a\n")
    real_open, real_listdir, real_look = runner.open_folder, os.listdir, runner.look
    listed = []

    def open_folder(name, *args, **kwargs):
        if where == "open" and name == "sub":
            raise no_handle(code)
        return real_open(name, *args, **kwargs)

    def listdir(fd):
        listed.append(fd)
        if where == "listing" and len(listed) == 2:  # the listing of sub, after the top's
            raise no_handle(code)
        return real_listdir(fd)

    def look(dir_fd, name):
        if where == "look" and name == "a.txt":
            raise no_handle(code)
        return real_look(dir_fd, name)

    monkeypatch.setattr(runner, "open_folder", open_folder)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(runner, "look", look)
    if code == errno.EMFILE:
        with pytest.raises(OSError) as raised:
            runner.snapshot(str(tmp_path), {})
        assert raised.value.errno == errno.EMFILE
    else:
        why = "(unreadable, not read)" if where == "look" else "(folder, could not be listed)"
        name = "sub/a.txt" if where == "look" else "sub"
        assert runner.snapshot(str(tmp_path), {}) == {name: why}
