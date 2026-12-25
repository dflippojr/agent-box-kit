"""conftest.signal_group, which the tests that stop a script use: macOS's refusal to signal a group
in which everything has ended is accepted, any other one is not."""
import os
import signal
import subprocess
import sys
import time

import pytest

from conftest import signal_group

pytestmark = pytest.mark.skipif(os.name != "posix", reason="no process groups or signals here")


@pytest.fixture
def leader():
    """Starts `python -c code` as the leader of a group of its own; ends it after the test."""
    made = []

    def start(code):
        made.append(subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                     start_new_session=True))
        return made[-1]
    yield start
    for proc in made:
        proc.kill()
        proc.communicate()


def refuse(monkeypatch):
    def killpg(group, number):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "killpg", killpg)


def test_a_refusal_to_signal_a_live_process_is_raised(leader, monkeypatch):
    proc = leader("import time; time.sleep(30)")
    refuse(monkeypatch)
    with pytest.raises(PermissionError):
        signal_group(proc, signal.SIGINT)
    assert proc.poll() is None  # it was alive all along


def test_a_refusal_to_signal_a_process_that_ended_is_accepted(leader, monkeypatch):
    proc = leader("raise SystemExit(4)")
    refuse(monkeypatch)
    proc.stdout.read()  # until it ends
    signal_group(proc, signal.SIGINT)
    assert proc.returncode == 4


def test_a_group_that_waits_to_be_reaped_can_be_signalled(leader):
    """The platform's own answer: on macOS, the refusal."""
    proc = leader("raise SystemExit(4)")
    proc.stdout.read()
    time.sleep(0.2)
    signal_group(proc, signal.SIGINT)
    assert proc.wait(timeout=10) == 4


def test_a_group_that_is_gone_is_an_error_and_a_live_one_gets_the_signal(leader):
    proc = leader("import time; print(flush=True); time.sleep(30)")
    proc.stdout.readline()
    signal_group(proc, signal.SIGTERM)
    assert proc.wait(timeout=10) == -signal.SIGTERM
    with pytest.raises(ProcessLookupError):
        signal_group(proc, signal.SIGTERM)
