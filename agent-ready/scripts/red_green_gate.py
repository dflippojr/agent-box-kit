#!/usr/bin/env python3
"""Objective red->green gate: does a test really reproduce a bug? Stdlib only. CI runs it on Python 3.10 (Linux, macOS, Windows) and 3.8 (Linux); other versions and distributions are not verified.

Usage:
  red_green_gate.py --fix FIX.patch [--dir DIR] [--timeout SECONDS] [--red-pattern REGEX]
                    [--tail N] -- <test command and arguments>

Example:
  red_green_gate.py --fix fix.patch -- python -m pytest tests/test_bug.py -q

What it does
  --dir is any folder inside the repository (default: the current directory). The test command
  runs in --dir. The patch is always checked, applied and reverted from the repository's top
  level, so a fix that touches files outside --dir is applied whole. Its paths must therefore
  be relative to the top level, as `git diff` writes them.
  1. Preflight: the repo has no tracked changes (untracked files are allowed, because the
     test under evaluation is usually a new file) and the patch applies cleanly, with no file
     skipped.
  2. RED:   run the test command on the current (buggy) tree. It must FAIL.
  3. Apply the fix patch, confirm every hunk of it is in the tree, and run the command again.
  4. GREEN: it must PASS.
  5. Always revert the patch, and verify the tree is back to how it started.

Verdicts and exit codes
  0  RED->GREEN: PASS   red on the buggy tree, green after the fix
  1  RED->GREEN: FAIL   the test is green before the fix (a false reproduction), still red after
                        the fix, or red for a reason that does not match --red-pattern
  2  harness error      a bad option (an invalid --red-pattern too), preflight failed, git
                        skipped part of the patch, the patch is not fully in the tree after
                        applying it, command not found, timeout, a signal stopped the gate, or the
                        tree could not be restored. Never treated as red: a broken harness
                        proves nothing.

On a timeout, Ctrl+C, SIGTERM or a closed terminal (SIGHUP) the gate stops the command and
restores the tree; another signal does not cut that short. A signal it was started to ignore
(nohup) stays ignored. The command runs in its own process group: on POSIX everything in it is
stopped too, also when the command returned.
Not covered: kill -9 and Ctrl+\\ leave the command running and the patch in the tree; Ctrl+Z stops
only the gate; a process that moved to another group or session runs on; and on Windows only the
command itself is stopped, so what it started can go on writing to the tree.

The command is run without a shell (pass arguments after `--`). The model never decides the
verdict; only the exit code of your command does.
Python subprocesses inherit an empty temporary bytecode-cache location and disabled cache
writes, so same-size fixes in the same timestamp second cannot reuse stale bytecode (Python 3.8+).
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


class HarnessError(Exception):
    pass


class Interrupted(BaseException):
    """A signal told the gate to stop."""


class Signals:
    """After watch(), SIGINT, SIGTERM and SIGHUP are noted, and raise Interrupted only out of
    `with signals:`, the wait for the command, or at check(). So git, and the clean-up after the
    first signal, always finish."""

    def __init__(self):
        self.name, self.waiting = None, False

    def watch(self):
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) not in (signal.SIG_IGN, None):
                signal.signal(number, self.note)
        return self

    def note(self, number, frame):
        self.name = self.name or signal.Signals(number).name
        if self.waiting:
            self.check()

    def check(self):
        if self.name:
            self.waiting = False
            raise Interrupted("interrupted by %s" % self.name)

    def __enter__(self):
        self.waiting = True
        self.check()

    def __exit__(self, *exc):
        self.waiting = False


# git's messages are localised; the "Skipped patch" check below must read the English ones.
GIT_ENV = dict(os.environ, LC_ALL="C", LANGUAGE="C")


def run_git(root, *args):
    # Its own session: Ctrl+C must not end git halfway through a patch.
    return subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True,
                          env=GIT_ENV, start_new_session=True)


def top_level(folder):
    """The repository's top level for any folder inside its work tree."""
    proc = run_git(folder, "rev-parse", "--show-toplevel")
    top = proc.stdout.strip()
    if proc.returncode != 0 or not top:
        raise HarnessError("%s is not a git working tree" % folder)
    return top


def skipped(proc):
    """Paths git skipped without an error (git apply -v ignores paths outside its cwd)."""
    return re.findall(r"^Skipped patch '(.*)'\.$", proc.stderr, re.M)


def assert_fully_applied(top, patch):
    """Every hunk of the patch must be in the tree: a step that exits 0 having done less than
    asked must never lead to a verdict."""
    proc = run_git(top, "apply", "-v", "-R", "--check", str(patch))
    if proc.returncode != 0 or skipped(proc):
        raise HarnessError("git reported success, but the fix patch is not fully in the tree: %s"
                           % proc.stderr.strip())


def tracked_dirty(root):
    proc = run_git(root, "status", "--porcelain", "--untracked-files=no")
    if proc.returncode != 0:
        raise HarnessError("git status failed: %s" % proc.stderr.strip())
    return proc.stdout.strip()


def stop(proc):
    """Stop the command and, on POSIX, the process group it leads. The group's id is the command's
    process id, which stays taken while the command or anything else in the group is there."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:  # nothing in the group is left to stop
            pass
        proc.wait()
    elif proc.returncode is None:
        proc.kill()
        proc.communicate()  # as subprocess.run does there: let its pipe readers finish


def run_command(cmd, root, timeout, signals):
    try:
        # Disabling writes alone still permits reading existing stale bytecode.
        with tempfile.TemporaryDirectory(prefix="red-green-pyc-") as cache:
            env = os.environ.copy()
            env["PYTHONPYCACHEPREFIX"] = cache
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            # Its own session, so its own process group; Windows ignores the argument.
            with subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, errors="replace", env=env,
                                  start_new_session=True) as proc:
                try:
                    with signals:
                        out, err = proc.communicate(timeout=timeout)
                finally:  # also when it returned: what it left running could change the tree
                    stop(proc)
    except FileNotFoundError:
        raise HarnessError("command not found: %s" % cmd[0])
    except subprocess.TimeoutExpired:
        raise HarnessError("command timed out after %ss" % timeout)
    signals.check()  # the same signal may have ended the command: its exit code proves nothing
    return proc.returncode, out + err


def tail(text, n):
    lines = text.strip().splitlines()
    return "\n".join("    " + line for line in lines[-n:])


def gate(root, patch, cmd, timeout, red_pattern, tail_lines, signals=None):
    signals = signals or Signals()
    root = Path(root).resolve()
    patch = Path(patch).resolve()
    if not patch.is_file():
        raise HarnessError("patch not found: %s" % patch)
    # git apply run below the top level skips, with exit 0, every file outside its folder (#54).
    # All git work happens at the top level; only the test command runs in --dir.
    top = top_level(root)
    dirty = tracked_dirty(top)
    if dirty:
        raise HarnessError("tracked files have uncommitted changes; commit or stash them first:\n"
                           + tail(dirty, 10))
    check = run_git(top, "apply", "-v", "--check", str(patch))
    if check.returncode != 0:
        raise HarnessError("fix patch does not apply to the current tree: %s" % check.stderr.strip())
    if skipped(check):
        raise HarnessError("git would skip part of the fix patch: %s" % ", ".join(skipped(check)))

    code, out = run_command(cmd, root, timeout, signals)
    if code == 0:
        print("RED->GREEN: FAIL")
        print("  The test PASSED on the buggy tree, so it does not reproduce the bug "
              "(false reproduction).")
        return 1
    if red_pattern and not re.search(red_pattern, out):
        print("RED->GREEN: FAIL")
        print("  The test failed on the buggy tree, but its output does not match "
              "--red-pattern, so it may be red for the wrong reason:")
        print(tail(out, tail_lines))
        return 1
    print("  [red]   failed on the buggy tree, as expected (exit %d)" % code)

    applied = run_git(top, "apply", str(patch))
    if applied.returncode != 0:
        raise HarnessError("could not apply the fix patch: %s" % applied.stderr.strip())
    try:
        assert_fully_applied(top, patch)
        code, out = run_command(cmd, root, timeout, signals)
    finally:
        reverted = run_git(top, "apply", "-R", str(patch))
        leftover = tracked_dirty(top)
        # A patch that never landed cannot be reverted; the tree is restored if it is clean
        # and the patch still applies forward, as it did before.
        untouched = (reverted.returncode != 0 and not leftover
                     and run_git(top, "apply", "--check", str(patch)).returncode == 0)
        if (reverted.returncode != 0 and not untouched) or leftover:
            print("RED->GREEN: harness error: the tree was NOT restored. Inspect with "
                  "'git status' and 'git diff' before doing anything else.", file=sys.stderr)
            if leftover:
                print(tail(leftover, 10), file=sys.stderr)
            # Do not mask an in-flight exception; the caller sees exit 2 either way.
            raise SystemExit(2)

    signals.check()
    if code != 0:
        print("RED->GREEN: FAIL")
        print("  The test still FAILS after the fix (exit %d). Either the test asserts the wrong "
              "thing, it fails for an unrelated reason such as a compile error, or the patch is "
              "wrong:" % code)
        print(tail(out, tail_lines))
        return 1
    print("  [green] passed after the fix, as expected")
    print("RED->GREEN: PASS")
    return 0


def flush():
    """Send what a closed terminal or pipe does not take nowhere: Python would fail on it at
    exit, and change the exit code."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except OSError:
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, stream.fileno())
            os.close(null)


def regex(text):
    """An argparse type: a bad pattern is a usage error (exit 2) before the test runs, never
    exit 1, which is a verdict."""
    try:
        return re.compile(text)
    except (re.error, OverflowError, RecursionError) as exc:
        raise argparse.ArgumentTypeError("not a valid regex: %s" % exc)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("red_green_gate: put the test command after '--'", file=sys.stderr)
        return 2
    split = argv.index("--")
    opts, cmd = argv[:split], argv[split + 1:]
    if not cmd:
        print("red_green_gate: empty test command", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fix", required=True, help="unified diff that fixes the bug")
    ap.add_argument("--dir", default=".", help="folder to run the test command in: the repository's top level or any "
                    "folder inside it; the patch is always applied from the top level "
                    "(default: current directory)")
    ap.add_argument("--timeout", type=int, default=600, help="seconds per test run")
    ap.add_argument("--red-pattern", type=regex, help="regex the failing output must match")
    ap.add_argument("--tail", type=int, default=20, help="output lines to show on failure")
    args = ap.parse_args(opts)
    try:
        return gate(args.dir, args.fix, cmd, args.timeout, args.red_pattern, args.tail,
                    Signals().watch())
    except (HarnessError, Interrupted, OSError) as exc:  # OSError: nobody reads the output, say
        try:
            print("RED->GREEN: harness error: %s" % exc, file=sys.stderr)
        except OSError:
            pass
        return 2
    finally:
        flush()


if __name__ == "__main__":
    sys.exit(main())
