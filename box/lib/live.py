"""The processes a script runs in sessions of their own, so that stopping the script stops them.
Stdlib only; Python 3.8+. Not a script: skill-eval's skill_eval.py and runner.py, box-audit's
judge.py and audit.py, and box/lib's isolation.py import it.

A process in a session of its own gets neither Ctrl+C nor a hang-up from the terminal, and a
thread that waits for it sees no signal. So the script has to end it, and before it waits for its
threads.

stop(proc) ends a process with its group: SIGTERM first, so that an agent in the middle of writing
its login can finish, and SIGKILL for what is left GRACE seconds later. run() does so after every
command, also one that returned, since what it left running would outlive the script's clean-up.

Live holds the processes that run now, under a lock. end(why) sends the group of each SIGTERM and
lets no other start: start() raises Ended from then on, and kills a process whose start was under
way. end() waits for nothing, and may be called again at any time: the thread that waits for a
process in communicate() sees that the end has come, calls stop(), and cleans up.
ended_by_signals() makes SIGINT, SIGTERM and SIGHUP (where the platform has it) call end() while
its block runs. The handler raises nothing, so a second Ctrl+C cannot cut the cleaning up short. A
signal the script was started to ignore (nohup) stays ignored, and the old handlers come back
after the block. Outside the main thread, where Python allows no handlers, it changes nothing.

Not covered: SIGKILL (kill -9) and SIGQUIT (Ctrl+\\) end the script and leave the processes
running, and Ctrl+Z stops only the script. A process that left its group for another escapes
end(). On Windows only the process itself is killed, not what it started.
"""
import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time

SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP")
LOOK = 1  # seconds between two looks at whether the wait for a process is over
GRACE = 3  # seconds between SIGTERM and SIGKILL
PROC = "/proc"
# glibc opens this library when the first thread ends through pthread_exit, as on Python 3.8, and
# aborts when it cannot. A session can lower the script's file limit just then, so it is loaded now.
# Only on Linux, the one platform with glibc.
_GCC = None
if sys.platform.startswith("linux"):
    with contextlib.suppress(OSError):  # not glibc
        _GCC = ctypes.CDLL("libgcc_s.so.1")


class Ended(OSError):
    """The script was told to stop: the process was not started, or its output was given up."""


def _signal(proc, name):
    """Send every process in the group that proc leads a signal; without process groups, kill
    proc alone."""
    with contextlib.suppress(OSError):  # the group has gone
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, getattr(signal, name))
        else:
            proc.kill()


def _only_zombies(group):
    """Whether every process of the group has ended and only waits for a parent that does not reap
    it. Linux tells in /proc; where nothing can be learned there, the answer is no."""
    ended = False
    with contextlib.suppress(OSError):
        for pid in filter(str.isdigit, os.listdir(PROC)):
            with contextlib.suppress(OSError):  # it has gone meanwhile
                with open(os.path.join(PROC, pid, "stat"), "rb") as f:
                    # What follows the name: state, parent, group and, as the 18th, the number of
                    # threads. A process whose first thread has ended shows Z while others run.
                    stat = f.read().rpartition(b")")[2].split()
                if len(stat) > 17 and int(stat[2]) == group:
                    if stat[0] not in (b"Z", b"X") or int(stat[17]) > 1:
                        return False
                    ended = True
    return ended


def _runs(proc):
    """Whether anything in proc's group is left. A leader that ended is waited for here, so that
    it does not count, and neither does a zombie."""
    with contextlib.suppress(OSError):
        if proc.poll() is None:
            return True
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, 0)
            # Twice: a process may have started another during the first look, and ended.
            return not (_only_zombies(proc.pid) and _only_zombies(proc.pid))
    return False


class Live:
    def __init__(self):
        self.ended = None  # why, once end() was called
        self._procs = set()
        self._asked = {}  # when a process was sent SIGTERM
        self._alone = set()  # those whose communicate() has no way to see the end
        # end() runs in a signal handler, so it can interrupt the thread that holds the lock.
        self._lock = threading.RLock()
        self._pid = os.getpid()

    def end(self, why):
        if self.ended is None:
            self.ended = why  # before the lock: start() looks at it after adding its process
        with self._lock:
            for proc in self._procs:
                if proc in self._alone:
                    _signal(proc, "SIGKILL")
                else:
                    self._ask(proc)

    def _ask(self, proc):
        if proc not in self._asked:  # once: some agents take a second one as "now"
            self._asked[proc] = time.monotonic()
            _signal(proc, "SIGTERM")

    def stop(self, proc):
        """End what is left of proc's group, within GRACE seconds and a bit. Whether anything
        was."""
        if not _runs(proc):
            return False
        with self._lock:
            self._ask(proc)
        while time.monotonic() < self._asked[proc] + GRACE:
            time.sleep(0.02)
            if not _runs(proc):
                return True
        _signal(proc, "SIGKILL")
        return True

    def start(self, argv, **popen):
        """Popen in a session of its own; done() must follow."""
        if self.ended:
            raise Ended(self.ended)
        proc = subprocess.Popen(argv, start_new_session=True, **popen)
        with self._lock:
            self._procs.add(proc)
            if self.ended:
                _signal(proc, "SIGKILL")
        return proc

    def done(self, proc):
        with self._lock:
            self._procs.discard(proc)
            self._alone.discard(proc)
            self._asked.pop(proc, None)

    def communicate(self, proc, data=None, timeout=None):
        """proc.communicate(), given up with Ended soon after end(): a process outside the group
        may still hold the output open. It runs whole in a thread of its own, since a second
        call after a timeout does not send the rest of `data`."""
        got = {}

        def talk():
            try:
                got["output"] = proc.communicate(data, timeout=timeout)
            except BaseException as e:  # noqa: BLE001  raised below, in the caller's thread
                got["error"] = e

        thread = threading.Thread(target=talk, daemon=True)
        try:
            thread.start()
        except RuntimeError:  # no thread to be had: wait here, and let end() kill it at once
            with self._lock:
                self._alone.add(proc)
                if self.ended:
                    _signal(proc, "SIGKILL")
            return proc.communicate(data, timeout=timeout)
        while thread.is_alive():
            thread.join(LOOK)
            if self.ended and thread.is_alive():
                self.stop(proc)
                thread.join(LOOK)
                if thread.is_alive():
                    raise Ended(self.ended)
        if "error" in got:
            raise got["error"]
        return got["output"]

    def run(self, argv, timeout=None, **popen):
        """subprocess.run() for a process that end() ends. When it returns or times out, nothing in
        its group is left; the result's `left` says whether something was when it returned."""
        proc = self.start(argv, **popen)
        try:
            out, err = self.communicate(proc, timeout=timeout)
        finally:
            left = self.stop(proc)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=10)
            self.done(proc)
        done = subprocess.CompletedProcess(argv, proc.returncode, out, err)
        done.left = left
        return done

    @contextlib.contextmanager
    def ended_by_signals(self):
        # Once the terminal is gone every print to it raises, which would cut the cleaning up
        # short, so what goes to it goes nowhere then. Output sent elsewhere is left alone.
        terminals = [fd for fd in (1, 2) if _is_terminal(fd)]

        def handler(number, frame):
            if os.getpid() != self._pid:  # a child between fork and exec: the parent ends it
                return
            if number == getattr(signal, "SIGHUP", None):
                _to_nowhere(terminals)
            self.end("interrupted by %s" % signal.Signals(number).name)

        old = {}
        try:
            if threading.current_thread() is threading.main_thread():
                for name in SIGNALS:
                    number = getattr(signal, name, None)
                    # None: a handler Python did not install and could not put back.
                    if number is not None and signal.getsignal(number) not in (signal.SIG_IGN,
                                                                               None):
                        old[number] = signal.signal(number, handler)
            yield
        finally:
            for number, before in old.items():
                signal.signal(number, before)


def _is_terminal(fd):
    try:
        return os.isatty(fd)
    except OSError:
        return False


def _to_nowhere(fds):
    with contextlib.suppress(OSError):
        null = os.open(os.devnull, os.O_WRONLY)
        try:
            for fd in fds:
                os.dup2(null, fd)
        finally:
            os.close(null)
