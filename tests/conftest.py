"""Shared helpers. Tests use real git in temporary repositories; nothing is mocked."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

SCRIPTS = Path(__file__).resolve().parent.parent / "agent-ready" / "scripts"

OUTSIDE_CHECKOUT = "needs a temp dir outside any git checkout: pass --basetemp=<dir outside one>"


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "outside_checkout: " + OUTSIDE_CHECKOUT + ". Keep the list short and give "
        "each marked test its reason.")


def enclosing_checkout(path):
    """The first folder at or above `path` that holds `.git`, or None."""
    path = Path(path).resolve()
    for folder in [path] + list(path.parents):
        if (folder / ".git").exists() or (folder / ".git").is_symlink():
            return folder
    return None


@pytest.fixture(autouse=True)
def _outside_checkout(request, tmp_path_factory):
    """Fail, not skip, a marked test whose temp dir sits inside a git checkout: a skip reads
    as green, and the test's subject cannot be exercised there."""
    if request.node.get_closest_marker("outside_checkout") is None:
        return
    base = tmp_path_factory.getbasetemp()
    checkout = enclosing_checkout(base)
    if checkout is not None:
        pytest.fail("%s (%s is inside the checkout at %s)" % (OUTSIDE_CHECKOUT, base, checkout),
                    pytrace=False)


def script(name):
    return str(SCRIPTS / name)


def run(args, cwd=None, **kw):
    """Run a command, capturing text output. Never raises on non-zero."""
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, **kw)


def py(script_name, *args, cwd=None, **kw):
    return run([sys.executable, script(script_name)] + list(args), cwd=cwd, **kw)


def git(repo, *args):
    proc = run(["git", "-C", str(repo)] + list(args))
    assert proc.returncode == 0, "git %s failed: %s" % (" ".join(args), proc.stderr)
    return proc.stdout


def running(lock):
    """Whether the process that locked this file still runs. Its id would not say: a dead process
    keeps it until something waits for it."""
    import fcntl
    with open(str(lock)) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def wait_for(what, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.05)
    return bool(what())


def signal_group(proc, number):
    """Send the process group that proc leads a signal. macOS refuses with EPERM once everything
    in the group has ended and waits to be reaped, where Linux says nothing. That is accepted only
    when proc is seen to have ended, within a second: one that ends is refused a moment before
    poll() tells. The refusal of a live process is raised."""
    try:
        os.killpg(proc.pid, number)
    except PermissionError:
        if not wait_for(lambda: proc.poll() is not None, 1):
            raise


# Run with `python -c`, before the script and its arguments. A process that a shell started in the
# background ignores SIGINT, so the script starts from the default actions, but for the signals
# named in the first argument ("" for none), which it ignores, as under nohup.
DEFAULTS = """import os, signal, sys
for name in ("SIGINT", "SIGTERM", "SIGHUP"):
    ignored = name in sys.argv[1].split(",")
    signal.signal(getattr(signal, name), signal.SIG_IGN if ignored else signal.SIG_DFL)
os.execv(sys.executable, [sys.executable] + sys.argv[2:])
"""
# Runs its arguments in a new terminal, closes that terminal when its own stdin ends, and prints
# the exit code.
TERMINAL = """import os, pty, sys
pid, terminal = pty.fork()
if pid == 0:
    os.execv(sys.argv[1], sys.argv[1:])
sys.stdin.read()
os.close(terminal)
status = os.waitpid(pid, 0)[1]
print(os.WEXITSTATUS(status) if os.WIFEXITED(status) else -os.WTERMSIG(status))
"""


# An agent CLI that is stopped while it writes a refreshed login: with "finishes", SIGTERM lets it
# write the rest; with "dies", half a login stays behind.
MID_WRITE = """import os, signal, sys, time
login = open(os.path.join(os.environ["HOME"], ".agent", "login.json"), "w")
def finish(*args):
    login.write('o"}')
    login.close()
    sys.exit(0)
if sys.argv[1] == "finishes":
    signal.signal(signal.SIGTERM, finish)
login.write('{"session": "tw')
login.flush()
time.sleep(30)
"""
# Starts a process that holds a lock on the file named first, and returns without it.
LEAVES = """import subprocess, sys, time, os
code = ("import fcntl, os, sys, time; f = open(sys.argv[1] + '.tmp', 'w'); "
        "fcntl.flock(f, fcntl.LOCK_EX); os.rename(sys.argv[1] + '.tmp', sys.argv[1]); "
        "time.sleep(30)")
null = subprocess.DEVNULL
subprocess.Popen([sys.executable, "-c", code, sys.argv[1]], stdin=null, stdout=null, stderr=null)
while not os.path.exists(sys.argv[1]):
    time.sleep(0.02)
"""


def write(repo, name, text):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # LF endings on every platform
    return path


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "gpg.format", "openpgp")  # a global gpg.format=ssh would change how tests sign
    git(root, "config", "core.autocrlf", "false")
    # No background maintenance: it writes .git/objects/maintenance.lock at its own time.
    git(root, "config", "maintenance.auto", "false")
    git(root, "config", "gc.auto", "0")
    write(root, "README.md", "hello\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root
