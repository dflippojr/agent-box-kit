"""A session that leaves an entry that is not a regular file in its workspace (a dangling symlink,
a named pipe, a socket) must neither fail nor hang the snapshot (#67). The snapshot lists such an
entry by name as not read. The harness running out of file handles or memory inside its own
snapshot is infra: it is left out of the comparison instead of counting against the version. Any
other error there is a failed check, "snapshot error: <type>", against the version.

A snapshot that blocks on a named pipe would hang pytest, so each call here runs in a daemon
thread under a deadline; past it, the test opens every pipe left under the work root for writing,
which lets the blocked reader finish, and then fails."""
import errno
import json
import os
import socket
import stat
import threading
import time

import pytest

from conftest import write
from test_skill_eval import (GOOD_SKILL, env, fake_profile, needs_handles, report,  # noqa: F401
                             run_eval, runner, variant)

HAS_FIFO = hasattr(os, "mkfifo")
HAS_UNIX_SOCKET = os.name == "posix" and hasattr(socket, "AF_UNIX")


def can_symlink(tmp_path):
    try:
        os.symlink("probe-target", str(tmp_path / "symlink-probe"))
    except (OSError, NotImplementedError):
        return False
    os.unlink(str(tmp_path / "symlink-probe"))
    return True
RUN = ("--no-judge", "--no-trigger", "--repeats", "1", "--timeout", "5")
DEADLINE = 60


def unblock(root):
    """Open each named pipe under `root` for writing and close it: a reader blocked opening it
    then reads end-of-file."""
    for top, _dirs, files in os.walk(str(root)):
        for name in files:
            path = os.path.join(top, name)
            try:
                if not stat.S_ISFIFO(os.lstat(path).st_mode):
                    continue
                os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass  # no reader yet, or already gone


def finishes(fn, root, seconds=DEADLINE):
    """(seconds taken, fn's value) when fn returns within `seconds`; fails the test otherwise."""
    box = {}

    def target():
        try:
            box["value"] = fn()
        except Exception as e:  # reported in the main thread below
            box["error"] = e

    worker = threading.Thread(target=target, daemon=True)
    start = time.monotonic()
    worker.start()
    worker.join(seconds)
    took = time.monotonic() - start
    hung = worker.is_alive()
    end = time.monotonic() + seconds
    while worker.is_alive() and time.monotonic() < end:
        unblock(root)
        worker.join(0.2)
    assert not hung, "still running after %ds: blocked on a named pipe" % seconds
    if "error" in box:
        raise box["error"]
    return took, box["value"]


def rows(out, version=None):
    got = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    return [r for r in got if version is None or r["version"] == version]


# --- end to end with the stand-in CLI -------------------------------------------------------

@needs_handles
def test_a_session_that_leaves_a_dangling_symlink_is_graded_on_its_checks(env):
    if not can_symlink(env["tmp"]):
        pytest.skip("no symlinks without privilege on this platform")
    b = variant(env, "link", GOOD_SKILL.replace("Write out.txt", "Write out.txt, LEAVE-LINK"))
    code, out = run_eval(env, b, *RUN)
    results = json.loads((out / "results.json").read_text())
    assert [r["error"] for r in rows(out)] == [None] * 10
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and results["failed"] == 0
    assert results["verdict"] == "no detectable difference" and code == 0
    for r in rows(out, "B"):
        assert r["files"] == {"out.txt": "GOOD widget\n", ".#out.txt": "(link, not read)"}
        assert r["infra"] is False and r["cost_usd"] == 0.02


@pytest.mark.skipif(not HAS_FIFO, reason="no named pipes on this platform")
@needs_handles
def test_a_session_that_leaves_a_fifo_does_not_hang_the_run(env):
    b = variant(env, "fifo", GOOD_SKILL.replace("Write out.txt", "Write out.txt, LEAVE-FIFO"))
    took, (code, out) = finishes(lambda: run_eval(env, b, *RUN), env["root"])
    assert took < 5 * 10  # each of the 10 sessions within its --timeout
    assert (out / "report.md").is_file()
    results = json.loads((out / "results.json").read_text())
    assert [r["error"] for r in rows(out)] == [None] * 10
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and code == 0
    for r in rows(out, "B"):
        assert r["files"] == {"out.txt": "GOOD widget\n", "pipe": "(special file, not read)"}


# --- no handle left in the snapshot is infra; any other error there is the version's ---------

def no_handle():
    return OSError(errno.EMFILE, os.strerror(errno.EMFILE))


def snapshot_session(env, monkeypatch, error):
    def broken(work, fixtures):
        raise error

    monkeypatch.setattr(runner, "snapshot", broken)
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, "Make widget number 1.", env["root"], "widget-maker",
                          env["a"], {"README.md": "a repo\n"},
                          [{"type": "file_exists", "path": "out.txt"}], timeout=5)


@needs_handles
def test_no_handle_left_inside_the_snapshot_is_infra_and_left_out(env, monkeypatch):
    error = no_handle()
    record = snapshot_session(env, monkeypatch, error)
    assert record["infra"] is True and report.infra(record)
    assert record["error"] == "snapshot failed: OSError: %s" % error
    assert record["cost_usd"] == 0.02  # the agent ran; its spend is still read
    assert [c["pass"] for c in record["checks"]] == [True]
    assert list(env["root"].iterdir()) == []  # the session folder is still deleted


@pytest.mark.parametrize("error", [OSError("disk gone"), UnicodeError("odd name"),
                                   RuntimeError("bug")])
@needs_handles
def test_any_other_error_inside_the_snapshot_counts_against_the_version(env, monkeypatch, error):
    record = snapshot_session(env, monkeypatch, error)
    assert record["infra"] is False and not report.infra(record)
    assert record["error"] is None
    assert record["cost_usd"] == 0.02
    assert [(c["check"], c["pass"], c["detail"]) for c in record["checks"]] == [
        ("file_exists out.txt", True, ""),
        ("snapshot", False, "snapshot error: %s" % type(error).__name__)]
    assert record["files"] == {} and not report.passed(record)
    assert list(env["root"].iterdir()) == []


@needs_handles
def test_a_snapshot_error_does_not_clear_a_session_that_already_failed(env, monkeypatch):
    def broken(work, fixtures):
        raise no_handle()

    monkeypatch.setattr(runner, "snapshot", broken)
    profile, _problems = runner.load_profile(fake_profile(env["tmp"]))
    record = runner.session(profile, "Make a widget, but SLEEP first.", env["root"],
                            "widget-maker", env["a"], {}, [], timeout=1)
    assert record["timed_out"] is True and record["error"] == "timed out after 1s"
    assert record["infra"] is False and not report.infra(record)  # still counts against it


def broken_for_b(error):
    real = runner.snapshot

    def broken(work, fixtures):
        # `work` is the workspace's folder handle; the home sits beside it.
        skill_md = os.open("../home/.fake/skills/widget-maker/SKILL.md", os.O_RDONLY, dir_fd=work)
        with os.fdopen(skill_md, encoding="utf-8") as f:
            text = f.read()
        if "BREAK-SNAPSHOT" in text:
            raise error
        return real(work, fixtures)

    return broken


@needs_handles
def test_no_handle_left_in_the_snapshot_leaves_its_pair_out_of_the_comparison(env, monkeypatch):
    monkeypatch.setattr(runner, "snapshot", broken_for_b(no_handle()))
    b = variant(env, "breaks", GOOD_SKILL + "\nBREAK-SNAPSHOT\n")
    code, out = run_eval(env, b, *RUN)
    results = json.loads((out / "results.json").read_text())
    assert [r.get("infra") for r in rows(out, "B")] == [True] * 5
    assert results["failed"] == 0 and results["left_out"] == 10
    assert results["verdict"] == "inconclusive"  # no pair left to compare, not "worse"
    assert "infrastructure: snapshot failed: OSError: [Errno %d] " % errno.EMFILE in (
        out / "report.md").read_text()


@needs_handles
def test_any_other_snapshot_error_counts_against_its_version(env, monkeypatch):
    monkeypatch.setattr(runner, "snapshot", broken_for_b(OSError("disk gone")))
    b = variant(env, "breaks", GOOD_SKILL + "\nBREAK-SNAPSHOT\n")
    code, out = run_eval(env, b, *RUN)
    results = json.loads((out / "results.json").read_text())
    assert [r.get("infra") for r in rows(out, "B")] == [False] * 5
    assert results["left_out"] == 0
    assert results["checks"]["A"] == [5, 5] and results["checks"]["B"] == [0, 5]


# --- class-level check: every kind of entry that is not a regular file -----------------------

def special_entries(work, outside):
    """Make each kind of non-regular entry this platform supports in `work`; return
    {relative path: what the snapshot must record}."""
    want = {}
    links = {
        "dangling": "does-not-exist",
        "to-file": "real.txt",
        "to-outside": str(outside),
        "loop": "loop",
        "sub/up": "../real.txt",
        "to-dir": "sub",
    }
    for rel, target in links.items():
        try:
            os.symlink(target, str(work / rel))
        except (OSError, NotImplementedError):
            continue  # no symlinks without privilege on this platform
        want[rel] = "(link, not read)"
    # "to-dir" is named as a link and never followed: nothing under it is shown
    if HAS_FIFO:
        os.mkfifo(str(work / "pipe"))
        os.mkfifo(str(work / "sub" / "pipe"))
        want["pipe"] = want["sub/pipe"] = "(special file, not read)"
    return want


@needs_handles
def test_the_snapshot_reads_only_regular_files_and_never_blocks(tmp_path, monkeypatch):
    work, outside = tmp_path / "work", write(tmp_path, "outside.txt", "OUTSIDE secret\n")
    write(work, "real.txt", "real\n")
    write(work, "sub/new.txt", "new\n")
    want = special_entries(work, outside)
    locked = write(work, "locked.txt", "locked\n")
    os.chmod(str(locked), 0)
    try:
        open(str(locked), "rb").close()
        os.chmod(str(locked), 0o600)
        locked.unlink()  # still readable (running as root, or no POSIX modes): nothing to check
    except OSError:
        want["locked.txt"] = "(unreadable, not read)"
    sock = None
    if HAS_UNIX_SOCKET:
        monkeypatch.chdir(str(work))  # a relative name keeps under the socket path limit
        sock = socket.socket(socket.AF_UNIX)
        sock.bind("sock")
        want["sock"] = "(special file, not read)"
    try:
        _took, shown = finishes(lambda: runner.snapshot(work, {}), work, seconds=10)
    finally:
        if sock is not None:
            sock.close()
        if locked.exists():
            os.chmod(str(locked), 0o600)  # so the temp dir can be cleaned up
    assert shown == dict(want, **{"real.txt": "real\n", "sub/new.txt": "new\n"})
    assert "OUTSIDE" not in json.dumps(shown)


@pytest.mark.skipif(not HAS_FIFO, reason="no named pipes on this platform")
@needs_handles
def test_a_regular_file_swapped_for_a_pipe_after_the_check_is_not_read(tmp_path, monkeypatch):
    # The type check and the open are two calls; a session's leftover process could swap the
    # entry in between. The open must not block on what it finds.
    write(tmp_path, "real.txt", "real\n")
    real_stat = os.stat

    def swap(path, *args, **kwargs):
        # The snapshot looks at each entry relative to its folder's handle.
        st = real_stat(path, *args, **kwargs)
        if (kwargs.get("follow_symlinks") is False and os.path.basename(str(path)) == "real.txt"
                and stat.S_ISREG(st.st_mode)):
            os.unlink(str(tmp_path / "real.txt"))
            os.mkfifo(str(tmp_path / "real.txt"))
        return st

    monkeypatch.setattr(runner.os, "stat", swap)
    _took, shown = finishes(lambda: runner.snapshot(tmp_path, {}), tmp_path, seconds=10)
    assert shown == {"real.txt": "(special file, not read)"}
