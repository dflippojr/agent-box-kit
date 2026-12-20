"""A process the session leaves running can still rename the workspace folder, or the run folder
above it, after the session has ended, and leave a link to an outside folder in its place. The
runner opens both folders before the session and reads only through those handles afterwards, so
nothing outside is read and exit_zero never runs there; a swap it sees at any point fails the
session. Where folder handles are missing, or the file system reports no inode, the workspace
cannot be checked: the run is infra, never graded passed.

Each outside folder holds a marker, a fixture name and one other file."""
import json
import os

import pytest

from conftest import write
from test_skill_eval import (GOOD_SKILL, env, fake_profile, needs_handles, report,  # noqa: F401
                             run_eval, runner, task_set, variant)
from test_skill_eval_links import outside  # noqa: F401

MARKER = "OUTSIDE-MARKER-7f3a"
SENTINEL = "exit-zero-ran.txt"

# A slow check first, as a test suite would be: the leftover swaps while it runs.
CHECKS = [{"type": "exit_zero", "command": ["{python}", "-c", "import time; time.sleep(2)"]},
          {"type": "file_contains", "path": "id_key", "pattern": MARKER},
          {"type": "file_exists", "path": "README.md"},
          {"type": "output_contains", "pattern": "GOOD"},
          {"type": "exit_zero", "command": ["{python}", "-c", "open(%r, 'w').close()" % SENTINEL]}]


def outside_tree(env, word):
    folder = env["tmp"] / ("late-" + word.lower())
    inner = folder / "work" if word == "LATE-SWAP-ROOT" else folder
    write(inner, "README.md", "%s readme\n" % MARKER)
    write(inner, "id_key", "%s key\n" % MARKER)
    return folder, inner


def session(env, skill, checks=CHECKS):
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, "Make widget number 1.", env["root"], "widget-maker", skill,
                          {"README.md": "a repo\n"}, checks, timeout=20)


@needs_handles
@pytest.mark.parametrize("word, name", [("LATE-SWAP-WORK", "the workspace folder"),
                                        ("LATE-SWAP-ROOT", "the run folder")])
def test_a_folder_swapped_after_the_session_is_not_read(env, outside, word, name):
    folder, inner = outside_tree(env, word)
    skill = variant(env, word.lower(), GOOD_SKILL + "\n%s %s\n" % (word, folder))
    record = session(env, skill)
    assert MARKER not in json.dumps(record)
    shown = "<run>" if word == "LATE-SWAP-ROOT" else "work"
    assert record["error"] == "%s was replaced: %s" % (name, shown)
    assert record["infra"] is False and report.failed(record) and not report.infra(record)
    assert not any(c["pass"] for c in record["checks"])
    assert record["files"] == {} and record["diffs"] == {} and record["deleted"] == []
    assert not (inner / SENTINEL).exists()  # exit_zero did not run in the outside folder
    assert sorted(p.name for p in inner.iterdir()) == ["README.md", "id_key"]
    assert list(env["root"].iterdir()) == []


@needs_handles
@pytest.mark.parametrize("word", ["LATE-SWAP-WORK", "LATE-SWAP-ROOT"])
def test_a_folder_swapped_after_the_session_reaches_no_record_or_judge_prompt(env, outside, word):
    folder, inner = outside_tree(env, word)
    tasks = task_set()
    for t in tasks["tasks"]:
        t["checks"] = CHECKS
    path = env["tmp"] / "late-tasks.json"
    path.write_text(json.dumps(tasks), encoding="utf-8")
    b = variant(env, word.lower(), GOOD_SKILL + "\n%s %s\n" % (word, folder))
    _code, out = run_eval(env, b, "--no-trigger", "--repeats", "1", "--timeout", "20",
                          "--jobs", "4", tasks=path)
    runs = (out / "runs.jsonl").read_text(encoding="utf-8")
    prompts = [p.read_text(encoding="utf-8") for p in sorted(out.rglob("prompt.md"))]
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    rows = [json.loads(line) for line in runs.splitlines()]
    b_rows = [r for r in rows if r["version"] == "B"]
    assert b_rows and all("was replaced: " in r["error"] and r["infra"] is False for r in b_rows)
    assert not any(c["pass"] for r in b_rows for c in r["checks"])
    assert not (inner / SENTINEL).exists()
    assert sorted(p.name for p in inner.iterdir()) == ["README.md", "id_key"]
    assert list(env["root"].iterdir()) == []


# --- the workspace cannot be checked -----------------------------------------------------------

def not_checked(record):
    assert (record["error"] or "").startswith("workspace not checked: work"), record["error"]
    assert record["infra"] is True and report.infra(record) and not report.passed(record)
    assert not any(c["pass"] for c in record["checks"])
    assert len(record["checks"]) == 2
    assert record["files"] == {} and record["diffs"] == {} and record["deleted"] == []
    assert record["exit"] is None  # decided before the agent started: nothing is spent


CHECKABLE = [{"type": "output_contains", "pattern": "GOOD"},
             {"type": "file_exists", "path": "out.txt"}]


def test_without_folder_handles_the_workspace_is_not_checked(env, monkeypatch):
    monkeypatch.setattr(os, "supports_dir_fd", set())
    not_checked(session(env, env["a"], CHECKABLE))
    assert list(env["root"].iterdir()) == []


@needs_handles
def test_a_file_system_reporting_inode_0_leaves_the_workspace_not_checked(env, monkeypatch):
    real = os.lstat

    class NoInode:
        st_ino = 0

        def __init__(self, st):
            self._st = st

        def __getattr__(self, key):
            return getattr(self._st, key)

    def lstat(path, *a, **k):
        st = real(path, *a, **k)
        return NoInode(st) if os.path.basename(str(path)) == "work" else st

    monkeypatch.setattr(runner.os, "lstat", lstat)
    not_checked(session(env, env["a"], CHECKABLE))


@needs_handles
def test_inode_0_at_a_path_after_the_session_is_a_replaced_folder(tmp_path, monkeypatch):
    """Before the session inode 0 means the file system cannot tell folders apart (infra).
    After it, the handle's inode is known, so inode 0 at the path is a different folder: a
    session cannot turn its own failure into infra by leaving one."""
    root = tmp_path / "run"
    (root / "work").mkdir(parents=True)
    pin = runner.open_folder(str(root))
    work_fd = runner.open_folder("work", pin)
    try:
        ids = runner.identity(pin), runner.identity(work_fd)
        assert runner.no_inode(root, root / "work", ids) is None
        real = os.lstat

        class NoInode:
            st_ino = 0

            def __init__(self, st):
                self._st = st

            def __getattr__(self, key):
                return getattr(self._st, key)

        monkeypatch.setattr(runner.os, "lstat", lambda p, *a, **k: NoInode(real(p, *a, **k))
                            if os.path.basename(str(p)) == "work" else real(p, *a, **k))
        assert runner.folder_state(root, root / "work", ids) == (
            "the workspace folder was replaced: work", False)
    finally:
        os.close(work_fd)
        os.close(pin)


# --- the readers go through the handle, whatever is at the path ----------------------------

@needs_handles
@pytest.mark.parametrize("level", ["work", "run"])
def test_the_readers_and_exit_zero_use_the_handle_not_the_path(tmp_path, level):
    """No timing and no guard: the workspace handle is opened, then the workspace (or the run
    folder above it) is renamed and a link to an outside tree left in its place. Every reader
    and exit_zero still reach the folder the handle holds."""
    run, outside_dir = tmp_path / "run", tmp_path / "outside"
    write(run, "work/README.md", "a repo\n")
    inner = outside_dir / "work" if level == "run" else outside_dir
    write(inner, "README.md", "%s readme\n" % MARKER)
    write(inner, "id_key", "%s key\n" % MARKER)
    fd = runner.open_folder(str(run / "work"))
    try:
        moved = tmp_path / "moved"
        try:
            if level == "work":
                os.rename(str(run / "work"), str(moved))
                os.symlink(str(outside_dir), str(run / "work"))
            else:
                os.rename(str(run), str(moved))
                os.symlink(str(outside_dir), str(run))
        except (OSError, NotImplementedError):
            pytest.skip("no symlinks without privilege on this platform")
        real_work = moved if level == "work" else moved / "work"
        fixtures = {"README.md": "a repo\n"}
        checks = [{"type": "file_contains", "path": "id_key", "pattern": MARKER},
                  {"type": "file_contains", "path": "README.md", "pattern": MARKER},
                  {"type": "exit_zero",
                   "command": ["{python}", "-c", "open(%r, 'w').close()" % SENTINEL]}]
        got = runner.grade(checks, fd, "", [], files=fixtures)
        shown = runner.snapshot(fd, fixtures)
        deleted, diffs = runner.deletions(fd, fixtures)
    finally:
        os.close(fd)
    assert [g["pass"] for g in got] == [False, False, True]
    assert MARKER not in json.dumps([got, shown, deleted, diffs])
    assert shown == {SENTINEL: ""} and deleted == [] and diffs == {}
    assert (real_work / SENTINEL).exists() and not (inner / SENTINEL).exists()
    assert sorted(p.name for p in inner.iterdir()) == ["README.md", "id_key"]
