"""Stands in for an agent CLI that is still at work when the harness is told to stop
(tests/test_skill_eval_interrupt.py). In the phase FAKE_SLEEP_IN names (task, near or judge) it
starts a helper in its own process group, and both hold a lock on a file in FAKE_LOCKS while they
sleep: a lock another process can take means its holder is dead. With FAKE_HOLD set, a process in
a session of its own also keeps the agent's output open for a while. In any other phase, and for
FAKE_SLEEP_IN=check, it is fake_agent.py. Every sleep ends by itself."""
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

SLEEP = 40


def hold_and_sleep(role):
    name = "%s-%d.tmp" % (role, os.getpid())
    held = open(os.path.join(os.environ["FAKE_LOCKS"], name), "w")
    fcntl.flock(held, fcntl.LOCK_EX)
    held.write(str(os.getpid()))
    held.flush()
    os.rename(held.name, held.name[:-len(".tmp")])  # seen only once it is locked
    time.sleep(SLEEP)


if sys.argv[1:2] == ["--helper"]:
    hold_and_sleep(sys.argv[2])
    sys.exit(0)
prompt = sys.stdin.buffer.read()
phase = "judge" if "--judge" in sys.argv else "near" if b"gadgets" in prompt else "task"
if phase == os.environ["FAKE_SLEEP_IN"]:
    subprocess.Popen([sys.executable, __file__, "--helper", "helper"])
    if os.environ.get("FAKE_HOLD"):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                         start_new_session=True)
    hold_and_sleep("agent")
fake = Path(__file__).with_name("fake_agent.py")
sys.exit(subprocess.run([sys.executable, str(fake)] + sys.argv[1:], input=prompt).returncode)
