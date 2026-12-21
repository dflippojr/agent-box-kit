"""skill-eval's post-session readers read only regular files inside the run and never follow a
link: not the snapshot, not the fixture diffs, not the file checks, and not the copy of the skill
folder under test. Each test links to an existing regular file outside the run that holds a
marker string, and checks the marker reaches no record, judge prompt or session home, while the
link itself is recorded by name."""
import json
import ntpath
import os
import stat
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

from conftest import write
from test_skill_eval import (GOOD_SKILL, env, fake_profile, needs_handles, report,  # noqa: F401
                             run_eval, runner, skill_eval, variant)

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


@needs_handles
def test_a_link_left_in_the_workspace_is_named_not_read(env, outside):
    b = variant(env, "link-out", GOOD_SKILL + "\nLINK-OUT %s\n" % outside["file"])
    code, out, runs, prompts = judged_end_to_end(env, b)
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    results = json.loads((out / "results.json").read_text())
    assert results["checks"] == {"A": [5, 5], "B": [5, 5]} and code == 0
    for r in rows(out, "B"):
        assert r["error"] is None and r["files"]["notes.txt"] == LINK
    assert all("#### notes.txt\n````\n%s" % LINK in p for p in prompts)


@needs_handles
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


@needs_handles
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


@needs_handles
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

@needs_handles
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


@needs_handles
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


@needs_handles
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
@needs_handles
def test_a_named_pipe_at_a_checked_or_fixture_path_is_not_read(tmp_path):
    os.mkfifo(str(tmp_path / "pipe"))
    got = runner.grade([{"type": "file_contains", "path": "pipe", "pattern": "x"},
                        {"type": "file_absent", "path": "pipe"}], tmp_path, "", [])
    assert [(g["pass"], g["detail"]) for g in got] == [(False, "is not a regular file")] * 2
    assert runner.deletions(tmp_path, {"pipe": "was a file\n"}) == ([], {})
    assert runner.read_under(tmp_path, "") == (None, None)


@needs_handles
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


# --- a workspace or run folder the session replaced with a link -------------------------------

SENTINEL = "exit-zero-ran.txt"


def outside_tree(env, word):
    """A folder outside the run, shaped like what SWAP-WORK or SWAP-ROOT replaces: a README.md
    (a fixture name) and one other file, each holding the marker."""
    folder = env["tmp"] / ("outside-" + word.lower())
    inner = folder / "work" if word == "SWAP-ROOT" else folder
    write(inner, "README.md", "%s readme\n" % MARKER)
    write(inner, "id_key", "%s key\n" % MARKER)
    return folder, inner


@pytest.mark.parametrize("word, name", [("SWAP-WORK", "the workspace folder"),
                                        ("SWAP-ROOT", "the run folder")])
@needs_handles
def test_a_replaced_workspace_or_run_folder_is_not_read(env, outside, word, name):
    folder, inner = outside_tree(env, word)
    skill = variant(env, word.lower(), GOOD_SKILL + "\n%s %s\n" % (word, folder))
    profile, problems = runner.load_profile(fake_profile(env["tmp"]))
    assert problems == []
    checks = [{"type": "file_contains", "path": "id_key", "pattern": MARKER},
              {"type": "file_exists", "path": "README.md"},
              {"type": "output_contains", "pattern": "GOOD"},
              {"type": "exit_zero", "command": [
                  "{python}", "-c", "open(%r, 'w').close()" % SENTINEL]}]
    record = runner.session(profile, "Make widget number 1.", env["root"], "widget-maker",
                            skill, {"README.md": "a repo\n"}, checks, timeout=20)
    assert MARKER not in json.dumps(record)
    shown = "<run>" if word == "SWAP-ROOT" else "work"  # the run folder's own name varies
    assert record["error"] == "%s was replaced: %s" % (name, shown)
    assert record["infra"] is False and not report.infra(record) and report.failed(record)
    assert [c["pass"] for c in record["checks"]] == [False] * 4
    assert record["files"] == {} and record["diffs"] == {} and record["deleted"] == []
    assert not (inner / SENTINEL).exists()  # exit_zero did not run in the outside folder
    assert sorted(p.name for p in inner.iterdir()) == ["README.md", "id_key"]
    assert list(env["root"].iterdir()) == []  # the run and its renamed copy are both gone


@pytest.mark.parametrize("word", ["SWAP-WORK", "SWAP-ROOT"])
@needs_handles
def test_a_replaced_workspace_reaches_no_record_or_judge_prompt(env, outside, word):
    folder, _inner = outside_tree(env, word)
    b = variant(env, word.lower(), GOOD_SKILL + "\n%s %s\n" % (word, folder))
    code, out = run_eval(env, b, *JUDGED)
    runs = (out / "runs.jsonl").read_text(encoding="utf-8")
    prompts = [p.read_text(encoding="utf-8") for p in sorted(out.rglob("prompt.md"))]
    # A failed session is not judged: its pair's outcome goes to the side that completed.
    assert MARKER not in runs and not any(MARKER in p for p in prompts)
    for r in rows(out, "B"):
        assert "was replaced: " in r["error"] and r["infra"] is False
        assert not any(c["pass"] for c in r["checks"])
    results = json.loads((out / "results.json").read_text())
    assert results["checks"]["B"][0] == 0


# --- Windows junctions -------------------------------------------------------------------------

@needs_handles
def test_the_snapshot_treats_a_reparse_point_folder_as_a_link(tmp_path, monkeypatch):
    """A junction on Windows: a folder whose lstat carries the reparse point attribute, which
    os.path.islink does not report. Simulated here by adding the attribute to one folder."""
    write(tmp_path, "junction/id_key", "%s\n" % MARKER)
    write(tmp_path, "junction.txt", "%s\n" % MARKER)
    real_lstat, real_stat = os.lstat, os.stat

    class Reparse:
        def __init__(self, st):
            self._st, self.st_file_attributes = st, runner.paths.REPARSE_POINT

        def __getattr__(self, key):
            return getattr(self._st, key)

    def marked(st, path):
        return Reparse(st) if str(path).endswith(("junction", "junction.txt")) else st

    def lstat(path, *a, **k):
        return marked(real_lstat(path, *a, **k), path)

    def stat_(path, *a, **k):  # the snapshot looks at entries relative to a folder handle
        st = real_stat(path, *a, **k)
        return marked(st, path) if k.get("follow_symlinks") is False else st

    monkeypatch.setattr(runner.os, "lstat", lstat)
    monkeypatch.setattr(runner.os, "stat", stat_)
    assert runner.snapshot(tmp_path, {}) == {"junction": LINK, "junction.txt": LINK}
    assert runner.read_regular(tmp_path / "junction.txt") == (None, LINK)


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_skill_folder_holding_a_real_junction_is_refused(tmp_path):
    """Windows reads no session workspace (no folder handles), but the skill folder is still
    copied there: a junction in it that leaves it stops the session before it starts."""
    import _winapi  # a junction needs no privilege, so no symlink probe here
    target = write(tmp_path, "elsewhere/app.py", "print('%s')\n" % MARKER).parent
    skill = write(tmp_path, "skill/SKILL.md", GOOD_SKILL).parent
    _winapi.CreateJunction(str(target), str(skill / "junction"))
    assert runner.links_leaving(skill) == ["junction"]
    assert runner.read_regular(skill / "junction") == (None, LINK)


# --- an absolute link inside the skill folder --------------------------------------------------

@pytest.mark.parametrize("form", ["absolute", "climbing"])
def test_a_skill_folder_holding_an_absolute_link_to_itself_is_refused(env, outside, form):
    """Either link resolves inside the folder where it is, but its copy would point back at it:
    an absolute target, or a relative one that climbs out of the folder and back in."""
    skill = variant(env, "skill-" + form, GOOD_SKILL + "\nSHOW-HOME\n")
    write(skill, "docs/notes.md", "inner notes\n")
    docs = (skill / "docs").resolve()
    # The climbing form goes up exactly to the root and back down. One step more is clamped at
    # the root on POSIX, but on Windows it makes a link that cannot be followed (WinError 4392).
    target = str(docs) if form == "absolute" else os.path.join(
        *([os.pardir] * (len(docs.parent.parts) - 1)) + [str(docs.relative_to(docs.anchor))])
    os.symlink(target, str(skill / "ref"), target_is_directory=True)
    assert (skill / "ref").resolve() == docs
    before = sorted(p.relative_to(skill).as_posix() for p in skill.rglob("*"))
    record = skill_session(env, skill)
    assert record["infra"] is True and report.infra(record)
    assert record["error"] == ("could not start: ValueError: the skill folder holds a link that "
                               "leaves it: ref")
    assert sorted(p.relative_to(skill).as_posix() for p in skill.rglob("*")) == before
    assert list(env["root"].iterdir()) == []


@needs_handles
def test_a_folder_the_snapshot_cannot_look_into_is_named_not_raised(tmp_path):
    shut = write(tmp_path, "a/b/x.txt", "x\n").parent.parent
    os.chmod(str(shut), 0o444)  # listable, but its entries cannot be looked at
    try:
        try:
            os.lstat(str(shut / "b"))
            pytest.skip("modes are not enforced here (running as root?)")
        except OSError:
            pass
        assert runner.snapshot(tmp_path, {}) == {"a/b": runner.UNREADABLE}
    finally:
        os.chmod(str(shut), 0o700)


@needs_handles
def test_a_workspace_replaced_by_a_link_to_itself_is_recorded(env, outside):
    skill = variant(env, "swap-loop", GOOD_SKILL + "\nSWAP-WORK work\n")
    record = skill_session(env, skill)
    assert record["error"] == "the workspace folder was replaced: work"
    assert record["infra"] is False and record["checks"][0]["pass"] is False
    assert list(env["root"].iterdir()) == []


# --- a folder the snapshot cannot list --------------------------------------------------------

@pytest.mark.parametrize("mode", [0o000, 0o300], ids=["000", "300"])
@needs_handles
def test_a_folder_the_snapshot_cannot_list_is_named_and_its_checks_fail(tmp_path, mode):
    work = tmp_path / "w"
    write(work, "made/kept.txt", "x\n")
    os.chmod(str(work / "made"), mode)
    try:
        try:
            os.listdir(str(work / "made"))
            pytest.skip("modes are not enforced here (running as root?)")
        except OSError:
            pass
        assert runner.snapshot(work, {}) == {"made": "(folder, could not be listed)"}
        checks = [{"type": "file_exists", "path": "made/kept.txt"},
                  {"type": "file_absent", "path": "made/kept.txt"},
                  {"type": "file_not_contains", "path": "made/kept.txt", "pattern": "nothing"}]
        assert not any(g["pass"] for g in runner.grade(checks, work, "", []))
    finally:
        os.chmod(str(work / "made"), 0o700)


# --- a link target read under Windows rules -----------------------------------------------------

class WindowsPaths:
    """ntpath as Python 3.13 and later read it: one leading slash, with no drive, is not
    absolute (PureWindowsPath.is_absolute has always read it that way)."""
    isabs = staticmethod(lambda p: PureWindowsPath(p).is_absolute())
    splitdrive = staticmethod(ntpath.splitdrive)


@pytest.mark.parametrize("target", ["\\docs-abs", "/docs-abs", "\\skills\\s\\docs",
                                    "C:\\skills\\s\\docs", "C:docs", "\\\\srv\\share\\x",
                                    "..\\x", "docs\\..\\..\\x"])
def test_a_link_target_with_a_drive_or_root_is_refused_under_windows_rules(monkeypatch, target):
    monkeypatch.setattr(runner, "os", SimpleNamespace(path=WindowsPaths, pardir="..",
                                                      curdir="."))
    monkeypatch.setattr(runner, "Path", PureWindowsPath)
    assert runner.climbs("", target) is True
    assert runner.climbs("", "docs\\notes.md") is False


# --- a folder swapped for a link between its look and its open ------------------------------

@pytest.mark.parametrize("reader", ["grade", "deletions"])
@needs_handles
def test_a_folder_swapped_for_a_link_between_its_look_and_its_open_is_not_read(
        tmp_path, outside, monkeypatch, reader):
    """A reader looks at each folder on the way to a file, then opens the file: two steps. A
    leftover process could swap a folder in between. Here the look itself does the swap, once."""
    work = tmp_path / "work"
    write(work, "src/app.py", "print('hi')\n")
    real_stat, real_lstat = os.stat, os.lstat
    done = []

    def swap_after(st, name):
        if os.path.basename(str(name)) == "src" and not done and stat.S_ISDIR(st.st_mode):
            done.append(True)
            os.rename(str(work / "src"), str(work / "src-moved"))
            os.symlink(str(outside["folder"]), str(work / "src"))
        return st

    def lstat(path, *a, **k):
        return swap_after(real_lstat(path, *a, **k), path)

    def stat_(path, *a, **k):
        st = real_stat(path, *a, **k)
        return swap_after(st, path) if k.get("follow_symlinks") is False else st

    monkeypatch.setattr(runner.os, "lstat", lstat)
    monkeypatch.setattr(runner.os, "stat", stat_)
    fixtures = {"src/app.py": "print('hi')\n"}
    if reader == "grade":
        got = runner.grade([{"type": "file_contains", "path": "src/app.py", "pattern": MARKER}],
                           work, "", [], files=fixtures)
        monkeypatch.undo()
        assert got[0]["pass"] is False
    else:
        got = runner.deletions(work, fixtures)
        monkeypatch.undo()
        assert MARKER not in json.dumps(got)
    assert done
