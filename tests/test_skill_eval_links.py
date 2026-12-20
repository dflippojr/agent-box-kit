"""skill-eval's post-session readers read only regular files inside the run and never follow a
link: not the snapshot, not the fixture diffs, not the file checks, and not the copy of the skill
folder under test. Each test links to an existing regular file outside the run that holds a
marker string, and checks the marker reaches no record, judge prompt or session home, while the
link itself is recorded by name."""
import json
import os

import pytest

from conftest import write
from test_skill_eval import (GOOD_SKILL, env, fake_profile, report, run_eval, runner,  # noqa: F401
                             skill_eval, variant)

MARKER = "OUTSIDE-MARKER-7f3a"
LINK = "(link, not read)"
JUDGED = ("--no-trigger", "--repeats", "1", "--timeout", "20")


@pytest.fixture
def outside(env):
    """A regular file and a folder outside the run root and the skill folders, each holding the
    marker; skipped where links need privilege."""
    probe = env["tmp"] / "symlink-probe"
    try:
        os.symlink("probe-target", str(probe))
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks without privilege on this platform")
    probe.unlink()
    folder = env["tmp"] / "elsewhere"
    write(folder, "app.py", "print('%s')\n" % MARKER)
    return {"file": write(env["tmp"], "elsewhere.txt", "%s\n" % MARKER), "folder": folder}


def rows(out, version=None):
    got = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    return [r for r in got if version is None or r["version"] == version]


def judged_end_to_end(env, b):
    """Run A against B with the judge on; return (exit code, out, runs.jsonl text, prompts)."""
    code, out = run_eval(env, b, *JUDGED)
    prompts = [p.read_text(encoding="utf-8") for p in sorted((out / "judge").glob("*/prompt.md"))]
    assert len(prompts) == 5  # every pair reached the judge
    return code, out, (out / "runs.jsonl").read_text(encoding="utf-8"), prompts


def test_a_link_left_in_the_workspace_is_named_not_read(env, outside):
    b = variant(env, "link-out", GOOD_SKILL + "\nLINK-OUT %s\n" % outside["file"])
    code, out, runs, prompts = judged_end_to_end(env, b)
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    results = json.loads((out / "results.json").read_text())
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and code == 0
    for r in rows(out, "B"):
        assert r["error"] is None and r["files"]["notes.txt"] == LINK
    assert all("#### notes.txt\n````\n%s" % LINK in p for p in prompts)


def test_a_fixture_replaced_by_a_link_is_named_not_read(env, outside):
    b = variant(env, "swap", GOOD_SKILL + "\nSWAP-FIXTURE %s\n" % outside["file"])
    code, out, runs, prompts = judged_end_to_end(env, b)
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    for r in rows(out, "B"):
        assert MARKER not in json.dumps(r["diffs"])
        assert "README.md" not in r["diffs"] and "README.md" not in r["deleted"]
        assert r["files"]["README.md"] == LINK and r["error"] is None
    results = json.loads((out / "results.json").read_text())
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and code == 0


def test_a_fixture_folder_replaced_by_a_link_is_named_not_read(env, outside):
    b = variant(env, "swap-src", GOOD_SKILL + "\nSWAP-SRC %s\n" % outside["folder"])
    code, out, runs, prompts = judged_end_to_end(env, b)
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    for r in rows(out, "B"):
        assert "src/app.py" not in r["diffs"] and "src/app.py" not in r["deleted"]
        assert r["files"]["src"] == LINK and r["error"] is None
    results = json.loads((out / "results.json").read_text())
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and code == 0


# --- the copy of the skill folder under test --------------------------------------------------

def skill_session(env, skill_dir):
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    return runner.session(profile, "Make widget number 1.", env["root"], "widget-maker",
                          skill_dir, {"README.md": "a repo\n"},
                          [{"type": "file_exists", "path": "out.txt"}], timeout=20)


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_a_skill_folder_holding_a_link_that_leaves_it_is_refused(env, outside, kind):
    skill = variant(env, "skill-link-" + kind, GOOD_SKILL + "\nSHOW-HOME\n")
    os.symlink(str(outside[kind]), str(skill / "extra"))
    record = skill_session(env, skill)
    assert MARKER not in json.dumps(record)
    assert record["infra"] is True and report.infra(record)
    assert record["error"] == ("could not start: ValueError: the skill folder holds a link that "
                               "leaves it: extra")
    assert list(env["root"].iterdir()) == []


def test_a_skill_folder_link_that_stays_inside_is_copied_as_a_link(env, outside):
    skill = variant(env, "skill-inner", GOOD_SKILL + "\nSHOW-HOME\n")
    write(skill, "docs/notes.md", "inner notes\n")
    os.symlink(os.path.join("docs", "notes.md"), str(skill / "notes.md"))
    record = skill_session(env, skill)
    assert record["error"] is None and record["infra"] is False
    assert [c["pass"] for c in record["checks"]] == [True]
    assert "inner notes" in record["result"]
    assert "Home links: ['notes.md']" in record["result"]  # kept as a link, not its contents


# --- the file checks ---------------------------------------------------------------------------

def test_file_checks_on_a_link_fail_without_reading_it(tmp_path, outside):
    work = tmp_path / "work"
    write(work, "real.txt", "%s\n" % MARKER)
    os.symlink(str(outside["file"]), str(work / "out.txt"))
    os.symlink(str(outside["folder"]), str(work / "src"))
    os.symlink("does-not-exist", str(work / "gone.txt"))
    fixtures = {"out.txt": "%s\n" % MARKER, "src/app.py": "print('%s')\n" % MARKER}
    checks = [
        {"type": "file_contains", "path": "out.txt", "pattern": MARKER},
        {"type": "file_not_contains", "path": "out.txt", "pattern": "nothing-like-this"},
        {"type": "file_exists", "path": "out.txt"},
        {"type": "file_absent", "path": "out.txt"},
        {"type": "file_unchanged", "path": "out.txt"},
        {"type": "file_contains", "path": "src/app.py", "pattern": MARKER},
        {"type": "file_unchanged", "path": "src/app.py"},
        {"type": "file_absent", "path": "gone.txt"},
        {"type": "file_contains", "path": "real.txt", "pattern": MARKER},
    ]
    got = runner.grade(checks, work, "", [], files=fixtures)
    assert [(g["pass"], g["detail"]) for g in got] == [(False, "is a symlink")] * 8 + [(True, "")]
    assert runner.deletions(work, fixtures) == ([], {})


def test_file_checks_on_a_folder_and_a_missing_parent(tmp_path):
    write(tmp_path, "dir/inner.txt", "x\n")
    write(tmp_path, "crlf.txt", "GOOD\r\nnext\r\n")
    fixtures = {"dir": "was a file\n", "plain/sub.txt": "y\n"}
    checks = [
        {"type": "file_exists", "path": "dir"}, {"type": "file_absent", "path": "dir"},
        {"type": "file_unchanged", "path": "dir"},
        {"type": "file_not_contains", "path": "plain/sub.txt", "pattern": "y"},
        {"type": "file_contains", "path": "crlf.txt", "pattern": "^GOOD$"},
    ]
    got = runner.grade(checks, tmp_path, "", [], files=fixtures)
    assert [(g["pass"], g["detail"]) for g in got] == [
        (False, ""), (False, ""), (False, "deleted"), (True, "no such file"), (True, "")]
    deleted, diffs = runner.deletions(tmp_path, fixtures)
    assert deleted == ["dir", "plain/sub.txt"] and sorted(diffs) == ["dir", "plain/sub.txt"]


def test_file_checks_under_a_file_or_a_locked_folder(tmp_path):
    write(tmp_path, "afile.txt", "x\n")
    locked = write(tmp_path, "locked/inner.txt", "x\n").parent
    shut = write(tmp_path, "shut.txt", "x\n")
    os.chmod(str(locked), 0)
    os.chmod(str(shut), 0)
    try:
        try:
            os.lstat(str(locked / "inner.txt"))
            open(str(shut), "rb").close()
            pytest.skip("modes are not enforced here (running as root?)")
        except OSError:
            pass
        checks = [
            {"type": "file_absent", "path": "afile.txt/sub.txt"},
            {"type": "file_exists", "path": "locked/inner.txt"},
            {"type": "file_exists", "path": "shut.txt"},
            {"type": "file_contains", "path": "shut.txt", "pattern": "x"},
        ]
        got = runner.grade(checks, tmp_path, "", [])
        assert [(g["pass"], g["detail"]) for g in got] == [
            (True, ""), (False, "could not be checked"), (True, ""), (False, "could not be read")]
    finally:
        os.chmod(str(locked), 0o700)
        os.chmod(str(shut), 0o600)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
def test_a_named_pipe_at_a_checked_or_fixture_path_is_not_read(tmp_path):
    os.mkfifo(str(tmp_path / "pipe"))
    got = runner.grade([{"type": "file_contains", "path": "pipe", "pattern": "x"},
                        {"type": "file_absent", "path": "pipe"}], tmp_path, "", [])
    assert [(g["pass"], g["detail"]) for g in got] == [(False, "is not a regular file")] * 2
    assert runner.deletions(tmp_path, {"pipe": "was a file\n"}) == ([], {})
    assert runner.read_under(tmp_path, "") == (None, None)


def test_a_fixture_under_a_folder_that_cannot_be_looked_into_is_named(tmp_path):
    locked = write(tmp_path, "locked/inner.txt", "x\n").parent
    os.chmod(str(locked), 0)
    try:
        try:
            os.lstat(str(locked / "inner.txt"))
            pytest.skip("modes are not enforced here (running as root?)")
        except OSError:
            pass
        assert runner.deletions(tmp_path, {"locked/inner.txt": "x\n"}) == (
            [], {"locked/inner.txt": "(could not be checked, not read)"})
    finally:
        os.chmod(str(locked), 0o700)


def test_a_skill_folder_entry_that_cannot_be_checked_counts_as_leaving(tmp_path, monkeypatch):
    write(tmp_path, "SKILL.md", "x\n")
    os.symlink("SKILL.md", str(tmp_path / "inner"))
    assert runner.links_leaving(tmp_path) == []

    def broken(path):
        raise PermissionError("cannot look")

    monkeypatch.setattr(runner.paths, "is_link", broken)
    assert runner.links_leaving(tmp_path) == ["SKILL.md", "inner"]


def test_a_linked_skill_md_is_not_read_for_its_name_and_hash(env, outside, capsys):
    target = write(env["tmp"], "elsewhere-skill.md", GOOD_SKILL + "\n%s\n" % MARKER)
    linked = env["tmp"] / "linked-skill" / "widget-maker"
    linked.mkdir(parents=True)
    os.symlink(str(target), str(linked / "SKILL.md"))
    with pytest.raises(ValueError, match=r"SKILL\.md is a link; not read"):
        skill_eval.skill_meta(linked)
    code, _out = run_eval(env, linked)
    assert code == 2 and "SKILL.md is a link; not read" in capsys.readouterr().err
    assert skill_eval.skill_meta(env["a"])[0] == "widget-maker"  # a plain SKILL.md still reads
