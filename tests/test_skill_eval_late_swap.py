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
from test_skill_eval import (GOOD_SKILL, env, fake_profile, report, run_eval, runner,  # noqa: F401
                             task_set, variant)
from test_skill_eval_links import outside  # noqa: F401

MARKER = "OUTSIDE-MARKER-7f3a"
SENTINEL = "exit-zero-ran.txt"
HANDLES = bool(getattr(os, "O_DIRECTORY", 0) and getattr(os, "O_NOFOLLOW", 0)
               and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
               and os.listdir in os.supports_fd and hasattr(os, "fchdir"))
needs_handles = pytest.mark.skipif(not HANDLES, reason="no folder handles on this platform")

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
