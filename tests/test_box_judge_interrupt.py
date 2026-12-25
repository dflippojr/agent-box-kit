"""Stopping box-audit's judge.py, and audit.py while its judge runs (Ctrl+C, SIGTERM, SIGHUP): the
judge ends, with what it started, and its folder, which can hold a login copy, is deleted. The
judge is a stand-in that sleeps (fixtures/skill_eval/sleeping_agent.py)."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import DEFAULTS, LEAVES, MID_WRITE, running, signal_group, wait_for, write

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "box" / "skills" / "box-audit" / "scripts"
SLEEPING = Path(__file__).resolve().parent / "fixtures" / "skill_eval" / "sleeping_agent.py"
# Only the test's marker counts as an instruction file: the folders above the temp dir are real.
ENTRY = """import sys
sys.path.insert(0, %r)
import %s as script
import isolation
isolation.INSTRUCTION_ENTRIES = ("BOX_AUDIT_TEST_INSTRUCTIONS.md",)
sys.exit(script.main())
"""

pytestmark = pytest.mark.skipif(os.name != "posix", reason="no process groups or signals here")


class Stopped:
    """One of the scripts, started in a process group of its own, whose judge sleeps."""

    def __init__(self, tmp, monkeypatch, module, args, hold=False, copy=True):
        self.locks, self.root, self.temp = tmp / "locks", tmp / "work-root", tmp / "temp"
        for folder in (self.locks, self.root, self.temp):
            folder.mkdir()
        write(tmp / "home", ".agent/login.json", '{"session": "one"}')
        for name, value in (("HOME", tmp / "home"), ("FAKE_LOCKS", self.locks),
                            ("FAKE_SLEEP_IN", "judge"), ("FAKE_HOLD", "1" if hold else ""),
                            ("TMPDIR", self.temp)):
            monkeypatch.setenv(name, str(value))
        entry = write(tmp, "entry.py", ENTRY % (str(SCRIPTS), module))
        args = [str(a) for a in args] + ["--work-root", str(self.root)]
        for name in ("FAKE_LOCKS", "FAKE_SLEEP_IN", "FAKE_HOLD"):
            args += ["--keep-env", name]
        if copy:
            args += ["--copy-home", ".agent/login.json"]
        self.proc = subprocess.Popen(
            [sys.executable, "-c", DEFAULTS, "", "-B", str(entry)] + args
            + ["--", sys.executable, str(SLEEPING), "--judge"], cwd=str(tmp),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True)

    def held(self):
        return [p for p in self.locks.iterdir() if p.suffix != ".tmp"]

    def __enter__(self):
        assert wait_for(lambda: len(self.held()) == 2 or self.proc.poll() is not None, 40)
        assert self.proc.poll() is None, self.proc.communicate()
        return self

    def __exit__(self, *exc):
        for lock in self.held():  # only what this test started, found by its locks
            if running(lock):
                os.kill(int(lock.read_text()), signal.SIGKILL)
        self.proc.kill()
        self.proc.communicate()

    def stop(self, name, times=1, group=True):
        """The exit code and what it said, after the signal."""
        for _ in range(times):
            if self.proc.poll() is None:
                if group:
                    signal_group(self.proc, getattr(signal, name))
                else:
                    os.kill(self.proc.pid, getattr(signal, name))
                time.sleep(0.1)
        out, err = self.proc.communicate(timeout=15)
        assert wait_for(lambda: not any(map(running, self.held())), 3), "the judge runs on"
        assert list(self.root.iterdir()) == [] and list(self.temp.iterdir()) == [], err
        assert "Traceback" not in err, err
        return self.proc.returncode, err


@pytest.mark.parametrize("name,times,group,hold", [
    ("SIGINT", 1, True, False), ("SIGINT", 3, True, False), ("SIGTERM", 1, False, False),
    ("SIGHUP", 1, True, False), ("SIGTERM", 1, False, True)],
    ids=["Ctrl+C", "Ctrl+C three times", "kill", "hang-up", "output held by another session"])
def test_a_signal_ends_the_judge_and_deletes_its_folder(tmp_path, monkeypatch, name, times, group,
                                                        hold):
    write(tmp_path, "bundle/prompt.md", "Score this.\n")
    with Stopped(tmp_path, monkeypatch, "judge", ["run", tmp_path / "bundle"], hold) as judge:
        assert list(judge.root.rglob("login.json")), "no login copy, so its deletion proves nothing"
        code, err = judge.stop(name, times, group)
        assert code == 1 and "interrupted by " + name in err, (code, err)


def test_a_signal_ends_the_probe(tmp_path, monkeypatch):
    marks = write(tmp_path, "home/AGENTS.md", "one two three four five six seven eight nine ten\n")
    with Stopped(tmp_path, monkeypatch, "judge", ["probe", "--instructions", marks]) as judge:
        code, err = judge.stop("SIGTERM", group=False)
        assert code == 3 and "interrupted by SIGTERM" in err, (code, err)


def test_a_signal_ends_an_audit_with_its_judge(repo, tmp_path, monkeypatch):
    """audit.py runs the judge through the same function, and must not ask it a second time."""
    with Stopped(tmp_path, monkeypatch, "audit", [
            repo, "--no-remote", "--date", "2026-10-19", "--out", tmp_path / "cards"]) as audit:
        code, err = audit.stop("SIGTERM", group=False)
        assert code == 1 and "interrupted by SIGTERM" in err, (code, err)
        assert len(audit.held()) == 2 and list((tmp_path / "cards").iterdir()) == []


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """An owner's home with a login, and what isolation.run needs, in this process."""
    sys.path.insert(0, str(SCRIPTS))
    import judge
    import isolation
    monkeypatch.setattr(isolation, "INSTRUCTION_ENTRIES", ("BOX_AUDIT_TEST_INSTRUCTIONS.md",))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    write(tmp_path, "bundle/prompt.md", "Score this.\n")
    (tmp_path / "work-root").mkdir()
    login = write(tmp_path, "home/.agent/login.json", '{"session": "one"}')

    def run(code, *args, timeout=30):
        cli = write(tmp_path, "cli.py", code)
        return judge.run(tmp_path / "bundle", [sys.executable, str(cli)] + [str(a) for a in args],
                         copy=[".agent/login.json"], timeout=timeout,
                         work_root=tmp_path / "work-root")
    return login, run


@pytest.mark.parametrize("how,after", [("finishes", "two"), ("dies", "one")])
def test_a_judge_stopped_while_it_writes_its_login_leaves_a_whole_one(owner, how, after):
    login, run = owner
    assert run(MID_WRITE, how, timeout=4) == 1
    assert login.read_text() == '{"session": "%s"}' % after


def test_what_a_judge_left_running_ends_with_it(owner, tmp_path):
    login, run = owner
    assert run(LEAVES + "print('a card')\n", tmp_path / "left") == 0
    assert wait_for(lambda: not running(tmp_path / "left"), 3), "it runs on"


# outside_checkout: no login is kept in a home that is inside a checkout.
@pytest.mark.outside_checkout
@pytest.mark.parametrize("old,new,cut,kept", [
    ('{"s": 1}', '{"s": 2}', False, False), ('{"s": 1}', '{"s": 2}', True, False),
    ('{"s": 1}', '', False, True), ('{"s": 1}', ' \n', False, True),
    ('{"s": 1}', '{"s": 2', False, True), ('["s"]', '["t"]', True, False),
    ('"s"', '"t"', True, False), ('12345678', '8765', False, False),
    # Half of a number is a number, so it says nothing about the end of the file.
    ('12345678', '8765', True, True), ('{"s": 1}', '1', True, True), ('1', '{"s": 1}', True, True),
    ('s = 1', 's = 2', False, False),
    ('s = 1', '', False, True), ('s = 1', 's = ', True, True)])
def test_an_empty_or_broken_login_never_replaces_a_good_one(tmp_path, capsys, old, new, cut, kept):
    """`cut`: the session was stopped, so a login in a format that cannot be checked may be half
    written."""
    sys.path.insert(0, str(SCRIPTS))
    import judge  # noqa: F401  puts box/lib on the path
    import isolation
    from paths import Anchor
    original = write(tmp_path, "owner/login", old)
    copy = write(tmp_path, "home/login", new)
    home, owner = Anchor(tmp_path / "home"), Anchor(tmp_path / "owner")
    try:
        before = isolation.digest(original, owner)
        isolation.write_back(original, copy, before, home, owner, cut)
    finally:
        isolation.close(home, owner)
    assert original.read_text() == (old if kept else new)
    err = capsys.readouterr().err
    assert ("could not write back login" in err) == kept
    # Only what may be whole is kept for the owner: not an empty file, nor half of a JSON one.
    odd = [p for p in original.parent.rglob("*") if p.is_file() and p != original]
    assert [p.read_text() for p in odd] == ([new] if cut and kept else [])
    assert all(p.stat().st_mode & 0o777 == 0o600 and str(p) in err for p in odd)


# --- every point where a signal can reach an audit once its first judge is to start ---

def signal_at(monkeypatch, module, name, before=False, when=lambda *args: True):
    """Send this process SIGINT the first time module.name is called for a matching argument:
    before the real function runs, or after it."""
    real, sent = getattr(module, name), []

    def wrapped(*args, **kwargs):
        due = not sent and when(*args)
        if due:
            sent.append(name)
        if due and before:
            signal.raise_signal(signal.SIGINT)
        result = real(*args, **kwargs)
        if due and not before:
            signal.raise_signal(signal.SIGINT)
        return result
    monkeypatch.setattr(module, name, wrapped)
    return sent


def is_run_folder(path, *args):
    return Path(str(path)).name.startswith("box-audit-judge-")


# point: (module, function, before it, for which argument, judges started, card written)
POINTS = {
    "before the first judge": ("judge", "prepare", True, None, 0, False),
    "as the judge starts": ("live.subprocess", "Popen", False, None, 1, False),
    "as its group is ended": ("live.Live", "stop", False, None, 1, False),
    "before its login is written back": ("isolation", "write_back", True, None, 1, False),
    "before its folder is deleted": ("isolation.shutil", "rmtree", True, is_run_folder, 1, False),
    "after its folder was deleted": ("isolation.shutil", "rmtree", False, is_run_folder, 1, False),
    "as its card is read": ("audit", "clean", False, None, 1, False),
    "as its card is checked": ("audit.scorecard", "check", False, None, 1, False),
    # From here on the card is on its way: it is written whole, and the exit code is its own.
    "as the card is written": ("audit", "write_outside", True, None, 1, True),
    "as the audit's folder is deleted": (
        "isolation.shutil", "rmtree", True,
        lambda path, *args: not is_run_folder(path) and "box-audit-" in str(path), 1, True),
}


@pytest.fixture
def default_sigint(request):
    """A test run started in the background ignores SIGINT."""
    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    request.addfinalizer(lambda: signal.signal(signal.SIGINT, old))


@pytest.mark.parametrize("valid", [True, False], ids=["valid card", "invalid card"])
@pytest.mark.parametrize("point", POINTS)
def test_no_judge_starts_and_no_card_is_written_after_a_signal(repo, tmp_path, monkeypatch, capsys,
                                                               default_sigint, point, valid):
    from test_box_audit import judge_script, make_card
    import audit
    import isolation
    import judge
    import live
    where, name, before, when, judges, written = POINTS[point]
    monkeypatch.setattr(isolation, "INSTRUCTION_ENTRIES", ("BOX_AUDIT_TEST_INSTRUCTIONS.md",))
    for folder in ("home/.agent", "work-root", "temp"):
        (tmp_path / folder).mkdir(parents=True)
    write(tmp_path, "home/.agent/login.json", "{}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "temp"))
    card = make_card(["\u2713", "~", "\u2717", "~", "\u2013", "~"])
    cli, state = judge_script(tmp_path / "cli", [card if valid else "no card"] * 2)
    monkeypatch.setenv("JUDGE_STATE", str(state))
    argv = [str(repo), "--no-remote", "--date", "2026-10-19", "--out", str(tmp_path / "cards"),
            "--work-root", str(tmp_path / "work-root"), "--copy-home", ".agent/login.json",
            "--keep-env", "JUDGE_STATE", "--", sys.executable, str(cli)]
    module = {"judge": judge, "live.subprocess": live.subprocess, "live.Live": live.Live,
              "isolation": isolation, "isolation.shutil": isolation.shutil, "audit": audit,
              "audit.scorecard": audit.scorecard}[where]
    if name == "Popen":
        when = lambda argv, *args: str(cli) in argv  # noqa: E731  not one of collect.py's
    elif when is None:
        when = lambda *args: True  # noqa: E731
    sent = signal_at(monkeypatch, module, name, before, when)
    try:
        code = audit.main(argv)
    except KeyboardInterrupt:
        pytest.fail("the signal cut the clean-up short")
    err = capsys.readouterr().err
    assert sent, "the point was not reached"
    judges = 2 if written and not valid else judges
    assert len(list(state.glob("prompt*.md"))) <= judges, "a judge started after the signal"
    assert len(list((tmp_path / "cards").glob("*.md"))) == written, err
    assert code == (0 if written and valid else 1)
    assert ("interrupted by SIGINT" in err) != written, err
    assert list((tmp_path / "work-root").iterdir()) == list((tmp_path / "temp").iterdir()) == []


@pytest.mark.parametrize("point", ["before its folder is deleted", "after its folder was deleted"])
def test_a_signal_during_the_clean_up_is_not_lost(owner, monkeypatch, capsys, default_sigint,
                                                  point):
    import isolation
    login, run = owner
    signal_at(monkeypatch, isolation.shutil, "rmtree", point.startswith("before"), is_run_folder)
    assert run("print('a card')\n") == 1
    assert "interrupted by SIGINT" in capsys.readouterr().err
