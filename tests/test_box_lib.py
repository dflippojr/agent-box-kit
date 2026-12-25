"""box/lib: the one home of the helpers box scripts share (issue #36). Pure stdlib; real files,
with a stat result faked only where a platform cannot make the file kind under test."""
import ast
import os
import platform
import re
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "box" / "skills" / "box-audit" / "scripts"
sys.path.insert(0, str(AUDIT))

import collect  # noqa: E402

REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT


def fake_reparse(monkeypatch, target):
    """os.lstat reports `target` as a plain file that is a Windows reparse point, as Windows does
    for a reparse point that is not a symlink or junction (os.readlink cannot read it)."""
    real = os.lstat

    def lstat(path, *args, **kw):
        if os.path.abspath(str(path)) == os.path.abspath(str(target)):
            return types.SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_nlink=1,
                                         st_file_attributes=REPARSE)
        return real(path, *args, **kw)
    monkeypatch.setattr(os, "lstat", lstat)


def test_collect_counts_any_reparse_point_as_a_link(tmp_path, monkeypatch):
    """Any reparse point is a link, the more conservative refusal judge.py and select.py made;
    collect.py once asked only whether os.readlink succeeds."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("x\n", encoding="utf-8")
    fake_reparse(monkeypatch, tmp_path / "docs")
    assert collect.linked(tmp_path, "docs/a.md")
    assert collect.read(tmp_path, "docs/a.md") is None


# box/lib, which collect.py put on sys.path.
import git_env  # noqa: E402
import isolation  # noqa: E402
import issue_folder  # noqa: E402
import paths  # noqa: E402


def test_any_reparse_point_is_a_link_to_every_caller(tmp_path, monkeypatch):
    """One link test for box/: paths.is_link. collect.py, judge.py's sweep (isolation), the issue
    folder reader and bootstrap all read it, so a reparse point is refused alike everywhere."""
    folder = tmp_path / "docs"
    folder.mkdir()
    assert not paths.is_link(folder) and not paths.linked(tmp_path, "docs/a.md")
    fake_reparse(monkeypatch, folder)
    assert paths.is_link(folder)
    assert paths.is_link_stat(os.lstat(str(folder)))
    assert paths.linked(tmp_path, "docs/a.md")
    assert collect.linked_files(tmp_path, ["docs/a.md", "b.md"]) == ["docs/a.md"]
    assert isolation.is_link is paths.is_link and collect.is_link is paths.is_link


def test_a_missing_path_is_not_a_link_and_an_unreadable_one_is_refused(tmp_path, monkeypatch):
    assert not paths.is_link(tmp_path / "missing")
    assert not paths.linked(tmp_path, "missing/a.md")
    real = os.lstat

    def lstat(path, *args, **kw):
        if os.path.basename(str(path)) == "locked":
            raise PermissionError(13, "Permission denied")
        return real(path, *args, **kw)
    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(PermissionError):
        paths.is_link(tmp_path / "locked")
    assert paths.linked(tmp_path, "locked/a.md")
    assert collect.linked_files(tmp_path, ["locked/a.md"]) == ["locked/a.md"]


@pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows reparse point")
def test_a_junction_is_a_link_to_every_caller(tmp_path):
    import _winapi
    target = tmp_path / "target"
    target.mkdir()
    (target / "1.md").write_text("---\nnumber: 1\ntitle: t\nstate: open\n---\nbody\n",
                                 encoding="utf-8")
    junction = tmp_path / "j"
    _winapi.CreateJunction(str(target), str(junction))
    assert paths.is_link(junction) and paths.linked(tmp_path, "j/1.md")
    assert collect.linked(tmp_path, "j/1.md") and collect.read(tmp_path, "j/1.md") is None
    with pytest.raises(issue_folder.InputError, match="link"):
        issue_folder.read_folder(junction)
    (target / ".git").mkdir()
    outer = tmp_path / "outer"
    outer.mkdir()
    _winapi.CreateJunction(str(target), str(outer / "inner"))
    assert not isolation.holds_checkout(outer)  # the sweep never walks through a junction


def test_inside_and_startup_bytecode_are_one_check(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    assert paths.inside(root / "sub", root) and paths.inside(root, root)
    assert not paths.inside(tmp_path, root)
    monkeypatch.setattr(sys, "pycache_prefix", str(root / "sub"), raising=False)
    if sys.flags.dont_write_bytecode:
        assert paths.startup_bytecode(root) is None
    else:
        assert "is inside the audited repo" in paths.startup_bytecode(root)
        assert "is inside %s," % root in paths.startup_bytecode(root, root)
    assert collect.startup_bytecode is paths.startup_bytecode


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_loop_of_links_is_resolved_without_an_error(tmp_path):
    """Path.resolve() raises RuntimeError for one before Python 3.13."""
    root = tmp_path / "repo"
    root.mkdir()
    for top in (tmp_path, root):
        (top / "loop").symlink_to(top / "pool")
        (top / "pool").symlink_to(top / "loop")
        assert paths.inside(top / "loop" / "x", root) == (top == root)
    assert isolation.unsafe_root(tmp_path / "loop").endswith("loop is not a directory")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("script,args", [
    ("audit.py", ["--bundle-only", "loop/out"]), ("audit.py", ["--out", "loop", "--", "true"]),
    ("collect.py", ["--out", "loop/evidence.md"])])
def test_an_output_path_through_a_loop_of_links_is_a_usage_error(repo, tmp_path, script, args):
    (tmp_path / "loop").symlink_to(tmp_path / "pool")
    (tmp_path / "pool").symlink_to(tmp_path / "loop")
    p = subprocess.run([sys.executable, "-B", str(AUDIT / script), str(repo), "--no-remote"] + args,
                       cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    assert p.returncode == 2 and "cannot write " in p.stderr and "Traceback" not in p.stderr, p


def test_unsafe_output_refuses_inside_and_hard_links(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert paths.unsafe_output(root / "x", root)
    outside = tmp_path / "out.txt"
    assert paths.unsafe_output(outside, root) is None
    paths.write_outside(outside, "hi\n", root)
    assert outside.read_text(encoding="utf-8") == "hi\n"
    if hasattr(os, "link"):
        os.link(str(outside), str(tmp_path / "other.txt"))
        assert "hard links" in paths.unsafe_output(outside, root)
        with pytest.raises(ValueError):
            paths.write_outside(outside, "x", root)


def test_git_env_drops_every_git_variable_but_the_keep_list(monkeypatch):
    for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_COUNT",
                 "GIT_AUTHOR_NAME", "GIT_COMMITTER_EMAIL", "git_index_file"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("OTHER", "kept")
    read = git_env.git_env()
    assert not [k for k in read if k.upper().startswith("GIT_") and k not in (
        "GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT", "GIT_TRACE2", "GIT_TRACE2_EVENT",
        "GIT_TRACE2_PERF")], read
    assert read["OTHER"] == "kept" and read["GIT_OPTIONAL_LOCKS"] == "0"
    write = git_env.git_env(keep=git_env.IDENTITY)
    assert write["GIT_AUTHOR_NAME"] == "x" and write["GIT_COMMITTER_EMAIL"] == "x"
    assert "GIT_COMMON_DIR" not in write and "GIT_DIR" not in write
    assert set(git_env.IDENTITY) == {"GIT_%s_%s" % (who, what) for who in ("AUTHOR", "COMMITTER")
                                     for what in ("NAME", "EMAIL", "DATE")}


import md  # noqa: E402
import scorecard  # noqa: E402

FENCED_EXAMPLE = """\
An example of the shape, not a section:

```markdown
### Proposed issues

#### Fake issue from an example
Labels: tier:mechanical
```

"""


def test_md_section_skips_headings_in_fenced_code():
    text = "```\n## Proof\nfenced\n```\n\n## Proof\n\nreal\n\n## Next\n"
    assert md.section(text, "Proof", 2) == "real"
    assert md.section(text, "proof", 2) == "real"
    assert md.section("~~~\n## Proof\n~~~\n", "Proof", 2) is None
    assert md.section("    ```\n## Proof\nx\n", "Proof", 2) == "x"  # not a fence md reads
    assert [h[:2] for h in md.headings("# A\n```\n# B\n```\n## C\n")] == [(1, "A"), (2, "C")]


def test_the_card_rules_skip_a_fenced_example_of_a_part():
    """A card's sections and parts are read with md.py, so a fenced example of `### Proposed
    issues` in a Gap is content, not a proposal the card must vouch for (issue #36)."""
    from test_box_audit import make_card
    card = make_card(["✓", "~", "✗", "~", "–", "~"])
    assert scorecard.check(card) == []
    before = [t for _, t, _ in scorecard.proposals(card)]
    gap = card.index("### Gap", card.index("## R: "))
    fenced = card[:gap] + FENCED_EXAMPLE + card[gap:]
    assert [t for _, t, _ in scorecard.proposals(fenced)] == before
    assert scorecard.check(fenced) == []
    assert [d for d, _, _ in scorecard.sections(
        "```\n## G: Enforced gate\n```\n" + card)] == scorecard.DIMENSIONS


# ----- issue files: what the kit writes it can read back (#60) --------------------------------

# Every character str.splitlines() ends a line at, except LF, which issue_file refuses.
SEPARATORS = [c for c in map(chr, range(sys.maxunicode + 1))
              if c != "\n" and len(("a%sb" % c).splitlines()) > 1]


def test_an_issue_title_with_any_line_separator_reads_back(tmp_path):
    """The reader ends a header line where the writer does, at LF only."""
    import filing
    assert {"\r", "\x85", "\u2028"} <= set(SEPARATORS) and len(SEPARATORS) >= 9
    titles = ["Fix it%snow: a test" % c for c in SEPARATORS]
    for n, title in enumerate(titles, 1):
        text = filing.issue_file(n, title, ["ready", "P1"], "Body%s.\n" % SEPARATORS[n - 1],
                                 "2026-10-19T00:00:00Z")
        (tmp_path / ("%d.md" % n)).write_bytes(text.encode("utf-8"))
    issues = {i["number"]: i for i in issue_folder.read_folder(tmp_path)}
    assert [ascii(issues[n]["title"]) for n in sorted(issues)] == [ascii(t) for t in titles]
    assert all(i["labels"] == ["ready", "P1"] and i["state"] == "OPEN" for i in issues.values())


@pytest.mark.parametrize("separator", [c for c in SEPARATORS if c != "\r"], ids=ascii)
def test_a_filed_title_with_a_line_separator_leaves_the_folder_readable(tmp_path, separator):
    """From a card to the folder and back, with the scripts themselves. A card's own line ends
    at CR, so a title cannot hold one."""
    from test_box_audit import make_card, script
    card, folder = tmp_path / "card.md", tmp_path / "q"
    folder.mkdir()
    text = make_card(["✓", "~", "✗", "~", "–", "~"])
    assert text.count("#### Fix R gap 0") == 1
    card.write_bytes(text.replace("#### Fix R gap 0", "#### Fix R%sgap 0" % separator)
                     .encode("utf-8"))
    assert script("card.py", "check", card).returncode == 0
    r = script("file_issues.py", card, "--folder", folder, "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    r = script("file_issues.py", card, "--folder", folder)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("SKIP: an open issue has this title") == r.stdout.count("=== [") > 0
    select = ROOT / "box" / "orchestrate" / "scripts" / "select.py"
    r = script(select, "--folder", folder)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_header_line_without_a_colon_is_still_refused_and_crlf_still_reads(tmp_path):
    text = "---\nnumber: 1\ntitle: a\u2028b\nstate: open\nlabels: ready, P1\n---\nLine one.\nTwo.\n"
    want = issue_folder.parse_issue_text("1.md", text)
    assert want["title"] == "a\u2028b" and want["labels"] == ["ready", "P1"]
    (tmp_path / "1.md").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    assert issue_folder.read_folder(tmp_path) == [want]
    for eol in ("\n", "\r\n"):
        bad = text.replace("state: open", "state: open\nno colon here").replace("\n", eol)
        with pytest.raises(issue_folder.InputError, match="without a colon: no colon here$"):
            issue_folder.parse_issue_text("1.md", bad)


# ----- the closing `#`s of a heading (#62) ----------------------------------------------------

@pytest.mark.parametrize("line, text", [
    ("#### Add tests for C#", "Add tests for C#"), ("## Title ##", "Title"),
    ("## Title ## \t ", "Title"), ("## Learn C# ##", "Learn C#"), ("## #", ""),
    ("## Title\t##", "Title"), ("## A # ##", "A #"), ("## # x", "# x"), ("## C# ", "C#")])
def test_a_closing_run_of_hashes_needs_a_space_before_it(line, text):
    assert [h[1] for h in md.headings(line + "\n")] == [text]


def test_headings_close_as_commonmark_says_on_every_short_line():
    """Every heading text of up to six characters from `C`, `#`, space and tab, against
    CommonMark's rule written as a regex (which is too slow for long lines, so md.py has none)."""
    import itertools
    import re
    rule = re.compile(r"[ \t]*(.*?)(?:(?:^|(?<=[ \t]))#+)?[ \t]*", re.S)
    wrong = []
    for size in range(7):
        for chars in itertools.product("C# \t", repeat=size):
            rest = "".join(chars)
            want = rule.fullmatch(rest).group(1).strip(" \t")
            got = [h[1] for h in md.headings("## " + rest + "\n")]
            if got != [want]:
                wrong.append((rest, got, want))
    assert wrong == []


@pytest.mark.parametrize("rest", [" " * 100000, "#" * 100000, " #" * 50000, "# " * 50000,
                                  " " * 100000 + "x", "#" * 100000 + "x"],
                         ids=["spaces", "hashes", "space-hash", "hash-space", "spaces-x",
                              "hashes-x"])
def test_a_long_heading_line_is_read_in_linear_time(rest):
    import time
    start = time.perf_counter()
    assert len(md.headings("## " + rest + "\n")) == 1
    assert time.perf_counter() - start < 2  # quadratic takes far longer; linear is milliseconds


@pytest.mark.parametrize("module", ["md", "live"])
def test_a_helper_names_the_scripts_that_import_it(module):
    """A change to the helper reaches each of them, so its docstring's first paragraph lists them:
    all of them, and no other script."""
    importers = set()
    for path in (ROOT / "box").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module] if isinstance(node, ast.ImportFrom) else [])
            if module in names:
                importers.add(path.name)
    doc = ast.get_docstring(ast.parse(
        (ROOT / "box" / "lib" / (module + ".py")).read_text(encoding="utf-8")))
    assert set(re.findall(r"\w+\.py\b", doc.split("\n\n")[0])) == importers


BARE_LOADS = {"live.py": ["libgcc_s.so.1"], "paths.py": ["kernel32"],
              "secret_guard.py": ["kernel32"]}
IMPORT_AS = """import ctypes, sys
sys.path.insert(0, sys.argv[2])
import subprocess, threading  # with the platform's own code
loaded = []
ctypes.CDLL = lambda name, *args, **kwargs: loaded.append(name)
sys.platform = sys.argv[1]
import live, isolation
print(loaded)
"""


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
def test_only_linux_loads_a_library_by_a_bare_name(platform):
    """The library is glibc's, so the other platforms load nothing when live.py is imported."""
    done = subprocess.run([sys.executable, "-c", IMPORT_AS, platform, str(ROOT / "box" / "lib")],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == ("['libgcc_s.so.1']" if platform == "linux" else "[]")


def test_the_kit_loads_no_other_library():
    """kernel32 is loaded only on Windows, where every process has it already."""
    found = {}
    for path in [p for top in ("box", "agent-ready") for p in (ROOT / top).rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and re.search(
                    r"DLL|LoadLibrary|find_library|dlopen", ast.dump(node.func))
                    and not isinstance(node.func.value, ast.Call)):
                found.setdefault(path.name, []).append(ast.literal_eval(node.args[0]))
    assert found == BARE_LOADS


# A parent that never reaps, as in a container without an init. The leader's child ends first, and
# is left to this process when the leader ends.
ZOMBIE = """import ctypes, os, sys, time
sys.path.insert(0, sys.argv[1])
import live
assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
begin = time.monotonic()
done = live.Live().run([sys.executable, "-c", sys.argv[2]])
print(done.left, time.monotonic() - begin < live.GRACE)
"""
LEFT = {
    "only a zombie": ("import os, time\nif os.fork():\n    time.sleep(0.5)\n", "False True"),
    "a zombie and a process": ("import os, time\nif os.fork():\n    if not os.fork():\n"
                               "        time.sleep(30)\n    time.sleep(0.5)\n", "True True"),
    # Its first thread has ended, so the process looks like a zombie, but another one runs.
    "a process without its first thread": (
        "import ctypes, os, threading, time\nif os.fork():\n    time.sleep(1)\nelse:\n"
        "    threading.Thread(target=time.sleep, args=(30,)).start()\n    time.sleep(0.2)\n"
        "    ctypes.CDLL(None).syscall(%d, 0)\n" % {"x86_64": 60}.get(platform.machine(), 93),
        "True True"),
}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux tells")
@pytest.mark.parametrize("code,said", LEFT.values(), ids=LEFT.keys())
def test_a_group_that_holds_only_zombies_has_ended(code, said):
    p = subprocess.run([sys.executable, "-c", ZOMBIE, str(ROOT / "box" / "lib"), code],
                       stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
    assert p.stdout.strip() == said


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs process groups")
def test_a_group_whose_processes_cannot_be_listed_still_counts(monkeypatch):
    import live
    done = subprocess.Popen(["true"], start_new_session=True)
    done.wait()
    monkeypatch.setattr(live.os, "killpg", lambda group, number: None)  # something is there
    assert live._runs(done)
    monkeypatch.setattr(live, "PROC", "/no-such-folder")
    assert live._runs(done)
