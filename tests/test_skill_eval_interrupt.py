"""Stopping a skill-eval run (Ctrl+C, SIGTERM, a closed terminal). The agent runs in a session of
its own, so none of these reaches it: the harness has to end it, and must not wait for it to
finish first. The agent is a stand-in that sleeps (fixtures/skill_eval/sleeping_agent.py)."""
import json
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from conftest import LEAVES, MID_WRITE, TERMINAL, running, signal_group, wait_for, write
from test_skill_eval import (FAKE, SCRIPTS, env, fake_profile, needs_handles, run_eval,  # noqa: F401
                             runner, skill_eval, task_set)

SLEEPING = FAKE.with_name("sleeping_agent.py")
# The stand-in sleeps 40 s and a session may take 600.
SECONDS = 15
# A process started by a shell in the background ignores SIGINT: start from the default actions.
LAUNCH = """import signal, sys
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
sys.path.insert(0, sys.argv.pop(1))
import runner, skill_eval
runner.iso.INSTRUCTION_ENTRIES = ("SKILL_EVAL_TEST_INSTRUCTIONS.md",)
sys.exit(skill_eval.main(sys.argv[1:]))
"""


class Harness:
    """`skill_eval.py run` in a process group of its own, as a shell starts it."""

    def __init__(self, env, monkeypatch, phase, jobs=1, hold=False, around=()):
        self.env, self.locks, self.out = env, env["tmp"] / "locks", env["tmp"] / "out-stop"
        self.locks.mkdir()
        monkeypatch.setenv("FAKE_LOCKS", str(self.locks))
        monkeypatch.setenv("FAKE_SLEEP_IN", phase)
        monkeypatch.setenv("FAKE_HOLD", "1" if hold else "")
        profile = fake_profile(env["tmp"], command=[sys.executable, str(SLEEPING)])
        tasks = task_set()
        if phase == "check":
            for t in tasks["tasks"]:
                t["checks"] = [{"type": "exit_zero", "command": [
                    "{python}", str(SLEEPING), "--helper", "check"]}]
        env["tasks"].write_text(json.dumps(tasks), encoding="utf-8")
        args = ["run", "--tasks", env["tasks"], "--a", env["a"], "--b", env["a"],
                "--out", self.out, "--profile", profile, "--work-root", env["root"],
                "--repeats", "1", "--jobs", jobs, "--copy-home", ".agent/login.json"]
        for name in ("FAKE_LOCKS", "FAKE_SLEEP_IN", "FAKE_HOLD"):
            args += ["--keep-env", name]
        if phase == "near":
            args.append("--no-judge")
        self.log = open(str(env["tmp"] / "harness.log"), "w+b")
        self.proc = subprocess.Popen(
            list(around) + [sys.executable, "-c", LAUNCH, str(SCRIPTS)] + [str(a) for a in args],
            stdin=subprocess.PIPE, stdout=self.log, stderr=self.log, start_new_session=True)
        self.expected = jobs * (1 if phase == "check" else 2)

    def said(self):
        self.log.flush()
        self.log.seek(0)
        return self.log.read().decode("utf-8", "replace")

    def held(self):
        return sorted(p for p in self.locks.iterdir() if p.suffix != ".tmp")

    def until_asleep(self):
        assert wait_for(lambda: len(self.held()) >= self.expected or self.proc.poll() is not None,
                        30) and self.proc.poll() is None, self.said()
        logins = [p for p in self.env["root"].rglob("login.json")]
        assert logins, "the run folder holds no login copy, so its deletion proves nothing"

    def assert_ended(self, start):
        """The harness is gone within seconds, with every process it started in its groups, and
        no run folder (each holds a login copy) is left."""
        gone = wait_for(lambda: self.proc.poll() is not None, SECONDS)
        took = time.monotonic() - start
        assert gone, "still running after %.1f s\n%s" % (took, self.said())
        assert wait_for(lambda: not any(map(running, self.held())), 3), (
            "still at work: %s\n%s" % ([p.name for p in self.held() if running(p)], self.said()))
        assert list(self.env["root"].iterdir()) == [], self.said()

    def clean_up(self):
        """Only what this test started, found by its locks."""
        for lock in self.held():
            if running(lock):
                try:
                    os.kill(int(lock.read_text()), signal.SIGKILL)
                except OSError:
                    pass
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.stdin.close()
        self.proc.wait()
        self.log.close()


@pytest.fixture
def harness(env, monkeypatch):
    made = []

    def make(*args, **kwargs):
        made.append(Harness(env, monkeypatch, *args, **kwargs))
        made[-1].until_asleep()
        return made[-1]
    yield make
    for h in made:
        h.clean_up()


@needs_handles
@pytest.mark.parametrize("name,times,phase,jobs", [
    ("SIGINT", 1, "task", 1), ("SIGINT", 3, "task", 2), ("SIGTERM", 1, "task", 2),
    ("SIGHUP", 1, "task", 1), ("SIGINT", 1, "near", 2), ("SIGTERM", 1, "judge", 2),
    ("SIGINT", 3, "judge", 1), ("SIGTERM", 1, "check", 2)])
def test_a_signal_ends_every_session_and_deletes_its_folder(harness, name, times, phase, jobs):
    h = harness(phase, jobs)
    start = time.monotonic()
    for _ in range(times):  # the group, as a terminal does
        if h.proc.poll() is None:
            signal_group(h.proc, getattr(signal, name))
            time.sleep(0.1)
    h.assert_ended(start)
    assert h.proc.returncode == 3, h.said()
    assert "Traceback" not in h.said()
    meta = json.loads((h.out / "meta.json").read_text(encoding="utf-8"))
    assert name in meta["stopped"], meta["stopped"]
    assert name in (h.out / "report.md").read_text(encoding="utf-8")
    # No session was started after the signal, and what the owner stopped is not a failure.
    rows = [json.loads(r) for r in (h.out / "runs.jsonl").read_text().splitlines()]
    assert len(h.held()) == h.expected
    stopped = [r for r in rows if r["error"]]
    assert len(stopped) == (0 if phase == "judge" else jobs), rows
    assert all(r["infra"] and name in r["error"] for r in stopped), stopped
    assert json.loads((h.out / "results.json").read_text())["failed"] == 0


@needs_handles
def test_a_process_outside_the_group_that_holds_the_output_does_not_delay_the_end(harness):
    h = harness("task", hold=True)
    start = time.monotonic()
    signal_group(h.proc, signal.SIGINT)
    h.assert_ended(start)
    assert h.proc.returncode == 3, h.said()


@needs_handles
def test_a_closed_terminal_ends_the_run(harness):
    """The real thing: the harness leads a terminal's session and the terminal goes away, so
    everything it still prints fails."""
    h = harness("task", around=[sys.executable, "-c", TERMINAL])
    start = time.monotonic()
    h.proc.stdin.close()
    h.assert_ended(start)
    assert h.said().split() == ["3"]
    assert "SIGHUP" in json.loads((h.out / "meta.json").read_text())["stopped"]


# Every point between two sessions, and after the last: (module, function, before it, sessions of
# each kind that ran, whether the run counts as stopped).
BETWEEN = {
    "after a session's folder was deleted": ("runner", "remove_run", False, (1, 0, 0), True),
    "as a record is written": ("skill_eval.Log", "add", True, (1, 0, 0), True),
    "as the pairs are drawn": ("skill_eval.blind", "pairs", False, (10, 0, 0), True),
    "before a judge's folder is deleted": ("runner.iso", "close", True, (10, 1, 0), True),
    "as a judge's reply is read": ("skill_eval.blind", "parse", False, (10, 1, 0), True),
    "as the report is counted": ("skill_eval.report", "tally", True, (10, 5, 6), False),
}


@needs_handles
@pytest.mark.parametrize("point", BETWEEN)
def test_no_session_starts_after_a_signal(env, monkeypatch, request, point):  # noqa: F811
    where, name, before, ran, stopped = BETWEEN[point]
    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    request.addfinalizer(lambda: signal.signal(signal.SIGINT, old))
    module = {"runner": runner, "skill_eval.Log": skill_eval.Log, "runner.iso": runner.iso,
              "skill_eval.blind": skill_eval.blind, "skill_eval.report": skill_eval.report}[where]
    real, sent, phases = getattr(module, name), [], []
    real_start = live_module(env).Live.start

    def wrapped(*args, **kwargs):
        # isolation.close() also ends each session; the first one after a judge is meant.
        due = not sent and (name != "close" or "judge" in phases)
        if due and not before:
            result = real(*args, **kwargs)
        if due:
            sent.append(len(phases))
            os.kill(os.getpid(), signal.SIGINT)  # the main thread takes it, whichever sends it
            time.sleep(0.3)
        return result if due and not before else real(*args, **kwargs)

    def start(self, argv, **popen):
        if "--budget" in argv:  # not a check's command
            cap = float(argv[argv.index("--budget") + 1])
            phases.append("judge" if "--judge" in argv else "near" if cap == 0.11 else "task")
        return real_start(self, argv, **popen)
    monkeypatch.setattr(module, name, wrapped)
    monkeypatch.setattr(live_module(env).Live, "start", start)
    code, out = run_eval(env, env["a"], "--jobs", "1", "--repeats", "1", "--trigger-budget-usd",
                         "0.11")
    assert sent, "the point was not reached"
    assert tuple(phases.count(p) for p in ("task", "judge", "near")) == ran, phases
    assert len(phases) == sent[0], "started after the signal"
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert (code, meta["stopped"]) == ((3, "interrupted by SIGINT") if stopped else (0, None))
    assert (out / "report.md").read_text(encoding="utf-8")
    assert list(env["root"].iterdir()) == []


def live_module(env):  # noqa: F811
    import live
    return live


def one_session(env, code, *args, timeout=30, checks=()):  # noqa: F811
    cli = write(env["tmp"], "cli.py", code)
    profile, problems = runner.load_profile(fake_profile(
        env["tmp"], command=[sys.executable, str(cli)] + [str(a) for a in args]))
    assert not problems, problems
    return runner.session(profile, "Make a widget.", env["root"], checks=checks, timeout=timeout,
                          copy=[".agent/login.json"])


@needs_handles
@pytest.mark.parametrize("how,after", [("finishes", "two"), ("dies", "one")])
def test_an_agent_stopped_while_it_writes_its_login_leaves_a_whole_one(env, how, after):  # noqa: F811
    record = one_session(env, MID_WRITE, how, timeout=4)
    assert record["timed_out"], record
    assert (env["home"] / ".agent/login.json").read_text() == '{"session": "%s"}' % after


@needs_handles
def test_what_an_agent_or_a_check_left_running_ends_with_it(env):  # noqa: F811
    left = [env["tmp"] / "left-by-agent", env["tmp"] / "left-by-check"]
    record = one_session(env, LEAVES, left[0], checks=[
        {"type": "exit_zero", "command": ["{python}", "-c", LEAVES, str(left[1])]}])
    assert [c["pass"] for c in record["checks"]] == [True], record
    assert all(p.exists() for p in left)
    assert wait_for(lambda: not any(map(running, left)), 3), "it runs on"


# --- box/lib/live.py ---

@pytest.fixture
def live(env):  # noqa: F811  env: the import path the scripts use
    import live
    return live


NAMES = [n for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)]


def handlers():
    return {n: signal.getsignal(getattr(signal, n)) for n in NAMES}


@pytest.mark.parametrize("missing", [None, "SIGHUP"])
def test_the_old_handlers_come_back(live, monkeypatch, request, missing):
    for name in NAMES:  # whatever this test run was started with: a background job ignores SIGINT
        number = getattr(signal, name)
        request.addfinalizer(lambda n=number, old=signal.getsignal(number): signal.signal(n, old))
        signal.signal(number, signal.SIG_DFL)
    before = handlers()
    if missing:
        number = getattr(signal, missing, None)
        monkeypatch.delattr(signal, missing, raising=False)  # as on Windows
    now = live.Live()
    with pytest.raises(KeyError):
        with now.ended_by_signals():
            taken = [n for n in NAMES if n != missing]
            assert all(signal.getsignal(getattr(signal, n)) != before[n] for n in taken)
            if missing and number is not None:
                assert signal.getsignal(number) == before[missing]
            signal.raise_signal(signal.SIGINT)  # raises nothing
            signal.raise_signal(signal.SIGTERM)
            raise KeyError
    monkeypatch.undo()
    assert handlers() == before
    assert now.ended == "interrupted by SIGINT"  # the first one


def test_a_signal_the_script_ignores_stays_ignored(live):
    """nohup, and a shell's background job."""
    old = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        now = live.Live()
        with now.ended_by_signals():
            signal.raise_signal(signal.SIGTERM)
        assert now.ended is None and signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, old)


def test_nothing_starts_once_ended(live, tmp_path):
    now = live.Live()
    code = "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()"
    assert now.run([sys.executable, "-c", code, str(tmp_path / "one")]).returncode == 0
    now.end("told to")
    with pytest.raises(live.Ended, match="told to"):
        now.run([sys.executable, "-c", code, str(tmp_path / "two")])
    assert [p.name for p in tmp_path.iterdir() if p.name in ("one", "two")] == ["one"]


def test_an_end_while_a_process_starts_ends_it(live, monkeypatch):
    """end() came after start() looked and before the process was on the list."""
    now, real = live.Live(), subprocess.Popen

    def popen(*args, **kwargs):
        proc = real(*args, **kwargs)
        now.end("told to")
        return proc
    monkeypatch.setattr(live.subprocess, "Popen", popen)
    start = time.monotonic()
    done = now.run([sys.executable, "-c", "import time; time.sleep(20)"])
    assert done.returncode != 0 and time.monotonic() - start < 10


def test_input_larger_than_a_pipe_arrives_whole(live):
    """Also when the reader is slower than one look at whether the run was ended."""
    now, data = live.Live(), b"x" * 1000000
    proc = now.start([sys.executable, "-c", "import sys, time; time.sleep(1.5); "
                      "print(len(sys.stdin.buffer.read()))"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert now.communicate(proc, data, 20)[0].split() == [b"1000000"]
    finally:
        now.done(proc)


# Ends a thread the way Python 3.8 ends each of its own, while no file can be opened.
LAST_THREAD = """import ctypes, os, resource, sys, threading, time
sys.path.insert(0, sys.argv[1])
import live
end = ctypes.CDLL(None).pthread_exit
resource.setrlimit(resource.RLIMIT_NOFILE, (3, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
threading.Thread(target=end, args=(None,), daemon=True).start()
time.sleep(0.5)
os._exit(0)
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc loads a library for this")
def test_a_thread_can_end_while_the_file_limit_is_lowered(live):
    """A session can lower the harness's limit, and communicate()'s thread ends before it is put
    back: the C library must not need a file then, or it aborts the harness."""
    done = subprocess.run([sys.executable, "-c", LAST_THREAD, os.path.dirname(live.__file__)],
                          capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stderr) == (0, "")


@pytest.mark.skipif(os.name == "nt", reason="subprocess itself reads the output in threads there")
def test_without_a_thread_to_wait_in_the_output_is_still_read(live, monkeypatch):
    def start(self):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(live.threading.Thread, "start", start)
    done = live.Live().run([sys.executable, "-c", "print(1)"], stdout=subprocess.PIPE, timeout=20)
    assert done.stdout.split() == [b"1"]


STUBBORN = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(40)"


@pytest.mark.skipif(os.name != "posix", reason="no process groups or signals like these")
@pytest.mark.parametrize("ended", [False, True], ids=["timeout", "end"])
def test_a_process_that_ignores_the_polite_signal_is_killed_soon(live, ended):
    now = live.Live()
    if ended:
        threading.Timer(2, now.end, ["told to"]).start()
    start = time.monotonic()
    try:
        done = now.run([sys.executable, "-c", STUBBORN], timeout=30 if ended else 2)
        assert ended and done.returncode == -signal.SIGKILL
    except subprocess.TimeoutExpired:
        assert not ended
    assert time.monotonic() - start < 12
