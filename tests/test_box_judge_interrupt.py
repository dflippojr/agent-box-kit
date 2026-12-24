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

from conftest import DEFAULTS, running, wait_for, write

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
                (os.killpg if group else os.kill)(self.proc.pid, getattr(signal, name))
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
