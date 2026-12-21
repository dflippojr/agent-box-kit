"""A session can leave a folder chain deeper than the runner reads, a file name that is not valid
UTF-8, or a tree wide enough to use many folder handles; and a harness can run out of file
handles while it grades. None of these may drop the record as infra or crash the run when the
session itself finished: the walker reads folders to a depth of MAX_DEPTH and names the first
folder below it, no file check below that depth passes, an odd name is shown with its bytes
escaped, and a harness that has no file handle left (EMFILE or ENFILE) at the copy of the
workspace's handle while grading makes the record infra instead of counting it against the
version, as it does at any open (tests/test_skill_eval_limits.py)."""
import errno
import json
import os
import sys

import pytest

from test_skill_eval import (GOOD_SKILL, env, fake_profile, needs_handles, report,  # noqa: F401
                             run_eval, runner, variant)

DEEP = 1200  # past the interpreter's default recursion limit of 1,000
CHAIN = ["d"] * DEEP
LEAF = "/".join(CHAIN + ["deep.txt"])
MAX_DEPTH, TOO_DEEP = 64, "(too deep, not read)"  # the runner's cap and how it names a folder
CAPPED = "/".join(["d"] * (MAX_DEPTH + 1))  # the first folder not read


def session(env, skill, checks, prompt="Make widget number 1.", timeout=20):
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, prompt, env["root"], "widget-maker", skill,
                          {"README.md": "a repo\n"}, checks, timeout=timeout)


def chain(top, n, leaf=b"bottom\n"):
    """n folders named d under `top`, one inside the next, with deep.txt at the bottom; made one
    folder at a time from a handle, so neither a long path nor recursion is needed."""
    fd = os.open(str(top), os.O_RDONLY)
    try:
        for _ in range(n):
            os.mkdir("d", dir_fd=fd)
            nxt = os.open("d", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = nxt
        out = os.open("deep.txt", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd)
        os.write(out, leaf)
        os.close(out)
    finally:
        os.close(fd)


# --- a chain deeper than the walker reads ---------------------------------------------------

# Before 3.12, shutil.rmtree recurses once per folder, so deleting the run folder afterwards
# raises RecursionError on this chain; that is handled apart from the walker. The tests below at
# the cap's own depth run on every version.
@pytest.mark.skipif(sys.version_info < (3, 12),
                    reason="shutil.rmtree recurses once per folder before Python 3.12")
@needs_handles
def test_a_chain_deeper_than_the_cap_is_graded_normally_and_named(env):
    b = variant(env, "deep", GOOD_SKILL + "\nDEEP-CHAIN %d\n" % DEEP)
    checks = [{"type": "file_exists", "path": "out.txt"},
              {"type": "file_exists", "path": LEAF},
              {"type": "file_absent", "path": LEAF},
              {"type": "file_not_contains", "path": LEAF, "pattern": "nothing"}]
    record = session(env, b, checks)
    assert record["error"] is None and record["infra"] is False
    assert [c["pass"] for c in record["checks"]] == [True, False, False, False]
    assert [c["detail"] for c in record["checks"][1:]] == ["is too deep"] * 3
    assert record["files"] == {"out.txt": "GOOD widget\n", CAPPED: TOO_DEEP}
    assert not report.infra(record)
    assert list(env["root"].iterdir()) == []


@needs_handles
@pytest.mark.parametrize("n, shown", [
    (MAX_DEPTH, {"/".join(["d"] * MAX_DEPTH + ["deep.txt"]): "bottom\n"}),
    (MAX_DEPTH + 1, {CAPPED: TOO_DEEP})])
def test_the_walker_and_the_file_checks_stop_at_the_same_depth(tmp_path, n, shown):
    work = tmp_path / "work"
    work.mkdir()
    chain(work, n)
    assert runner.snapshot(str(work), {}) == shown
    leaf = "/".join(["d"] * n + ["deep.txt"])
    data, why = runner.read_under(str(work), leaf)
    if n <= MAX_DEPTH:
        assert (data, why) == (b"bottom\n", None)
    else:
        assert (data, why) == (None, TOO_DEEP)


@needs_handles
def test_a_fixture_below_the_cap_is_listed_as_not_read(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    chain(work, MAX_DEPTH + 1, b"a repo\n")
    rel = "/".join(["d"] * (MAX_DEPTH + 1) + ["deep.txt"])
    assert runner.deletions(str(work), {rel: "a repo\n"}) == ([], {rel: TOO_DEEP})


@needs_handles
@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc/self/fd")
def test_the_walker_holds_one_handle_per_level_of_the_current_path(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    for i in range(200):  # 200 sibling folders, each a chain of 3
        (work / ("s%03d" % i)).mkdir()
        chain(work / ("s%03d" % i), 3)
    chain(work, MAX_DEPTH + 5)
    base = len(os.listdir("/proc/self/fd"))
    most = []
    real = runner.open_folder

    def counted(*args, **kwargs):
        fd = real(*args, **kwargs)
        most.append(len(os.listdir("/proc/self/fd")) - base)
        return fd

    monkeypatch.setattr(runner, "open_folder", counted)
    runner.snapshot(str(work), {})
    # The top handle, one per level below it, and the listing of /proc itself.
    assert max(most) <= MAX_DEPTH + 3
    assert len(os.listdir("/proc/self/fd")) - base <= 0  # every handle it opened is closed


# --- no file handle left while grading ------------------------------------------------------

@needs_handles
@pytest.mark.parametrize("checks", [
    [{"type": "file_exists", "path": "out.txt"}],
    [{"type": "output_contains", "pattern": "GOOD"}, {"type": "file_contains", "path": "out.txt",
                                                       "pattern": "GOOD"}]])
def test_no_handle_left_while_grading_makes_the_record_infra(env, monkeypatch, checks):
    real_dup, real_grade = os.dup, runner.grade
    armed, raised = [], []

    def dup(fd):
        if armed and not raised:
            raised.append(fd)
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real_dup(fd)

    def grade(*args, **kwargs):
        armed.append(True)
        try:
            return real_grade(*args, **kwargs)
        finally:
            armed.clear()

    monkeypatch.setattr(os, "dup", dup)
    monkeypatch.setattr(runner, "grade", grade)
    record = session(env, env["a"], checks)
    assert raised  # the failing dup was reached
    assert record["infra"] is True and report.infra(record)
    assert record["error"].startswith("grading failed: OSError: ")
    assert all(c["pass"] is None for c in record["checks"])
    assert len(record["checks"]) == len(checks)
    assert record["cost_usd"] == 0.02
    assert list(env["root"].iterdir()) == []


@needs_handles
def test_no_handle_left_while_grading_keeps_a_session_that_already_failed(env, monkeypatch):
    def grade(*args, **kwargs):
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))

    monkeypatch.setattr(runner, "grade", grade)
    record = session(env, env["a"], [{"type": "file_exists", "path": "out.txt"}],
                     prompt="Make a widget, but SLEEP first.", timeout=1)
    assert record["timed_out"] is True and record["error"] == "timed out after 1s"
    assert record["infra"] is False and not report.infra(record)


# --- a file name that is not valid UTF-8 ----------------------------------------------------

def can_make_odd_name(tmp_path):
    try:
        with open(os.path.join(os.fsencode(str(tmp_path)), b"probe-\xff"), "wb"):
            pass
    except (OSError, ValueError, UnicodeError):
        return False
    return True


@needs_handles
def test_a_file_name_that_is_not_utf8_is_named_and_the_run_completes(env):
    if not can_make_odd_name(env["tmp"]):
        pytest.skip("this file system refuses names that are not valid UTF-8")
    b = variant(env, "odd", GOOD_SKILL.replace("Write out.txt", "Write out.txt, ODD-NAME"))
    code, out = run_eval(env, b, "--no-trigger", "--repeats", "1", "--timeout", "5")
    assert (out / "report.md").is_file()
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    b_rows = [r for r in rows if r["version"] == "B" and r["kind"] == "task"]
    assert b_rows and all(r["error"] is None for r in rows)
    for r in b_rows:
        assert r["files"]["odd-\\xff.txt"] == "odd\n"
    judged = [json.loads(line) for line in (out / "judgments.jsonl").read_text().splitlines()]
    assert judged and all(j.get("verdict") for j in judged)
