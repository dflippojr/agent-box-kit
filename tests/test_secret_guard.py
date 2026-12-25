import io
import json
import os
import random
import sys
import tracemalloc

import pytest

from conftest import git, py, run, write

# Secret-shaped values are assembled at runtime so this file never contains one itself.
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
SLACK = "xoxb-" + "1234567890-abcdefghij"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0NTY3ODkw" + "." + "abcdefghijklmnop"
SKKEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
GOOGLE = "AI" + "za" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r"
HF = "hf" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7"
NPM = "npm" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
ASIA = "AS" + "IA" + "ABCDEFGHIJKLMNOP"
LIVE = "sk" + "_live_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
RLIVE = "rk" + "_live_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
PRIVKEY = "-----BEGIN RSA PRIV" + "ATE KEY-----"
ASSIGNED = "pass" + "word = 'hunter2hunter2X9'"

POSITIVE = [
    ("AWS access key id", "key = " + AWS),
    ("GitHub token", "gh = " + GITHUB),
    ("Slack token", "s = " + SLACK),
    ("JWT", "auth: " + JWT),
    ("API key (sk-/pa- prefix)", "k = " + SKKEY),
    ("Private key block", PRIVKEY),
    ("Google API key", "g = " + GOOGLE),
    ("Hugging Face token", "h = " + HF),
    ("npm token", "//registry.npmjs.org/:_authToken=" + NPM),
    ("AWS access key id", "tmp = " + ASIA),
    ("Live payment key", "p = " + LIVE),
    ("Live payment key", "p = " + RLIVE),
    ("Assigned secret", ASSIGNED),
]


def stage(repo, name, text):
    write(repo, name, text)
    git(repo, "add", name)


@pytest.mark.parametrize("label,line", POSITIVE)
def test_detects_each_pattern_in_staged_diff(repo, label, line):
    stage(repo, "a.txt", "one\n" + line + "\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1, r.stdout + r.stderr
    assert label in r.stdout
    assert "a.txt:2:" in r.stdout


def test_clean_change_passes(repo):
    stage(repo, "a.txt", "just some ordinary text\nx = 42\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 0
    assert "clean" in r.stdout


@pytest.mark.parametrize("line", [
    "API_KEY=your-api-key-here",
    "token = os.environ.get('SERVICE_TOKEN_NAME1')",
    "aws = AKIAIOSFODNN7EXAMPLE",
    "password: changeme12345",
    "secret_key = <put-real-value-here-1>",
    "token = some_function_name_here",  # identifier: no digit, so not a plausible secret
])
def test_placeholders_and_identifiers_are_not_flagged(repo, line):
    stage(repo, "a.txt", line + "\n")
    assert py("secret_guard.py", "--staged", "--dir", str(repo)).returncode == 0


def test_placeholder_word_elsewhere_on_line_does_not_hide_a_real_secret(repo):
    # The original line-level allowlist would have skipped this line because of "sample".
    stage(repo, "a.txt", "# sample config\nk = " + SKKEY + "  # sample\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1


def test_inline_allow_marker_suppresses_one_line(repo):
    stage(repo, "a.txt", "k = " + SKKEY + "  # secret-guard: allow public test vector\n")
    assert py("secret_guard.py", "--staged", "--dir", str(repo)).returncode == 0


def test_only_added_staged_lines_are_scanned(repo):
    write(repo, "old.txt", "k = " + SKKEY + "\n")
    git(repo, "add", "old.txt")
    git(repo, "commit", "-q", "-m", "old secret already in history")
    write(repo, "unstaged.txt", "k = " + SKKEY + "\n")  # never staged
    stage(repo, "new.txt", "nothing secret\n")
    assert py("secret_guard.py", "--staged", "--dir", str(repo)).returncode == 0


def test_removing_a_secret_is_not_flagged(repo):
    write(repo, "old.txt", "k = " + SKKEY + "\n")
    git(repo, "add", "old.txt")
    git(repo, "commit", "-q", "-m", "add")
    git(repo, "rm", "-q", "old.txt")
    assert py("secret_guard.py", "--staged", "--dir", str(repo)).returncode == 0


@pytest.mark.parametrize("decoy", ["++ /dev/null", "++ b/other.txt"])
def test_added_line_that_looks_like_a_file_header_is_content(repo, decoy):
    stage(repo, "a.txt", "notes\n%s\nk = %s\n" % (decoy, SKKEY))
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1
    assert "a.txt:3:" in r.stdout


@pytest.mark.parametrize("sep", ["\u2028", "\r"])
def test_line_separator_inside_added_text_cannot_forge_a_header(repo, sep):
    """git ends diff lines with LF only; a CR or U+2028 inside one added line is still content."""
    stage(repo, "a.txt", "note%sdiff --git a/a.txt b/a.txt\nk = %s\n" % (sep, SKKEY))
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "a.txt:2:" in r.stdout


def test_line_numbers_are_correct_in_a_later_hunk(repo):
    write(repo, "big.txt", "".join("line %d\n" % i for i in range(1, 31)))
    git(repo, "add", "big.txt")
    git(repo, "commit", "-q", "-m", "big")
    lines = ["line %d\n" % i for i in range(1, 31)]
    lines[19] = "k = " + SKKEY + "\n"  # line 20
    stage(repo, "big.txt", "".join(lines))
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert "big.txt:20:" in r.stdout


def test_output_never_contains_the_full_secret(repo):
    stage(repo, "a.txt", "k = " + SKKEY + "\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert SKKEY not in r.stdout + r.stderr
    assert SKKEY[4:] not in r.stdout + r.stderr


def test_tree_scan_covers_tracked_files_only(repo):
    write(repo, "tracked.txt", "k = " + SKKEY + "\n")
    git(repo, "add", "tracked.txt")
    write(repo, "untracked.txt", "k = " + SKKEY + "\n")
    (repo / "bin.dat").write_bytes(b"\0\0" + ("k = " + SKKEY).encode())
    git(repo, "add", "bin.dat")
    r = py("secret_guard.py", "--tree", "--dir", str(repo))
    assert r.returncode == 1
    assert "tracked.txt:1:" in r.stdout
    assert "untracked.txt" not in r.stdout
    assert "bin.dat:1:" in r.stdout


def test_tree_scan_clean_repo(repo):
    assert py("secret_guard.py", "--tree", "--dir", str(repo)).returncode == 0


def test_config_extra_patterns_allowlist_and_ignore_paths(repo):
    ssn = "123-" + "45-6788"
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "SSN-shaped", "regex": r"\b\d{3}-\d{2}-\d{4}\b"}],
        "allow_substrings": ["000-00-0000"],
        "ignore_paths": ["fixtures/*"],
    }))
    stage(repo, "a.txt", "ssn " + ssn + "\n")
    stage(repo, "b.txt", "ssn 000-00-0000\n")
    stage(repo, "fixtures/c.txt", "ssn " + ssn + "\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1
    assert "a.txt:1: SSN-shaped" in r.stdout
    assert "b.txt" not in r.stdout
    assert "fixtures" not in r.stdout


@pytest.mark.parametrize("ending", ["\r\n", "\rnote\n", "\rnote\r", "\r\r\n"])
@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_end_anchored_extra_pattern_matches_before_any_cr(repo, mode, ending):
    """CRLF, an embedded bare CR, bare-CR endings: the value ends a line in all of them."""
    ssn = "123-" + "45-6788"
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "SSN-shaped", "regex": r"\b\d{3}-\d{2}-\d{4}$"}]}))
    (repo / "a.txt").write_bytes(("ssn " + ssn + ending).encode("utf-8"))
    git(repo, "add", "a.txt")
    r = py("secret_guard.py", mode, "--dir", str(repo))
    assert r.returncode == 1 and "a.txt:1: SSN-shaped" in r.stdout, r.stdout + r.stderr


def test_bad_config_is_an_error_not_a_silent_pass(repo):
    write(repo, ".secret-guard.json", "{not json")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode not in (0, 1)


@pytest.mark.parametrize("config", [
    {"extra_patterns": [{"label": "x", "regex": "("}]},
    {"extra_patterns": [{"label": "x", "regex": "a{4294967296}"}]},
    {"extra_patterns": [{"label": "x", "regex": "(" * 1000}]},
    {"extra_patterns": [{"label": "x"}]},
    {"extra_patterns": ["not an object"]},
    ["not", "an", "object"],
])
def test_invalid_config_values_exit_2_not_1(repo, config):
    write(repo, ".secret-guard.json", json.dumps(config))
    r = py("secret_guard.py", "--tree", "--dir", str(repo))
    assert r.returncode == 2, r.stdout + r.stderr
    assert "Traceback" not in r.stderr


LISTS = ("allow_substrings", "ignore_paths")
NOT_LISTS = ["text", "", 7, 0, True, False, None, {}, {"a": "b"}]
NOT_TEXT = [7, 0, True, None, "", ["x"], {"a": "b"}]
GOOD_PATTERN = {"label": "x", "regex": "zzz"}
BAD_SHAPES = (
    [(key, bad) for key in LISTS for bad in NOT_LISTS]
    + [(key, [bad]) for key in LISTS for bad in NOT_TEXT]
    + [(key, ["fine", bad]) for key in LISTS for bad in NOT_TEXT]
    + [("extra_patterns", bad) for bad in NOT_LISTS]
    + [("extra_patterns", [bad]) for bad in NOT_TEXT + ["text", {}]]
    + [("extra_patterns", [GOOD_PATTERN, bad]) for bad in NOT_TEXT]
    + [("extra_patterns", [{k: v for k, v in GOOD_PATTERN.items() if k != part}])
       for part in GOOD_PATTERN]
    + [("extra_patterns", [dict(GOOD_PATTERN, **{part: bad})])
       for part in GOOD_PATTERN for bad in NOT_TEXT if bad != ""])


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_every_wrongly_shaped_config_value_exits_2_and_names_its_key(repo, monkeypatch, capsys,
                                                                     mode):
    """The class of bug: a config value of the wrong type ends in exit 1, "findings", or is
    accepted without a word. Every key is given every wrong shape, with a finding in the repo."""
    guard = secret_guard_module()
    stage(repo, "a.txt", "k = " + AWS + "\n")
    wrong = []
    for key, value in BAD_SHAPES:
        write(repo, ".secret-guard.json", json.dumps({key: value}))
        try:
            code = guard.main([mode, "--dir", str(repo)])
        except SystemExit as exc:
            code = exc.code
        except Exception as exc:  # noqa: BLE001  a crash is exit 1, which means "findings"
            code = type(exc).__name__
        err = capsys.readouterr().err
        if code != 2 or key not in err or ".secret-guard.json" not in err:
            wrong.append((key, value, code))
    assert len(BAD_SHAPES) > 70 and wrong == []


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("text,needle", [
    ('{"allow_substrings": [123]}', "allow_substrings"),
    ('{"ignore_paths": [1]}', "ignore_paths"),
    # "nested too deeply", or, from a Python that parses this deep, that the lists never end.
    ("[" * 100000, "cannot read .secret-guard.json"),
    ("[" * 100000 + "]" * 100000, ".secret-guard.json"),
], ids=["allow_substrings", "ignore_paths", "deep", "deep and closed"])
def test_a_bad_config_prints_no_traceback(repo, mode, text, needle):
    """As a user runs it. Exit 1 would read as "potential secrets found"."""
    write(repo, ".secret-guard.json", text)
    stage(repo, "a.txt", "k = " + AWS + "\n")
    r = py("secret_guard.py", mode, "--dir", str(repo))
    assert r.returncode == 2, r.stdout + r.stderr[-500:]
    assert needle in r.stderr and "Traceback" not in r.stderr and r.stdout == ""


@pytest.mark.parametrize("config", [
    {}, {"allow_substrings": [], "ignore_paths": [], "extra_patterns": []},
    {"allow_substrings": ["nope"], "ignore_paths": ["nope/*"], "extra_patterns": [GOOD_PATTERN]},
    {"extra_patterns": [dict(GOOD_PATTERN, note="why")]}, {"unknown": 1}])
def test_a_valid_config_scans_as_before(repo, config):
    write(repo, ".secret-guard.json", json.dumps(config))
    stage(repo, "a.txt", "k = " + AWS + "\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 1 and "a.txt:1: AWS access key id" in r.stdout


# The repository is untrusted input to the guard. With a one-character extra pattern, a file
# read through a link would print in full, one character per finding. None of these characters
# may reach the output: none of them is in "secret_guard: clean".
CANARY = "QZJ-9047-WVX"


def symlink_or_skip(target, link):
    try:
        os.symlink(str(target), str(link))
    except (OSError, NotImplementedError) as e:
        pytest.skip("cannot make a symlink here: %s" % e)


def assert_canary_absent(out):
    leaked = sorted(set(CANARY) & set(out))
    assert not leaked, "outside bytes reached the output: %s\n%s" % (leaked, out)


@pytest.mark.parametrize("layout", ["tracked link", "folder replaced by a link"])
def test_tree_scan_never_reads_through_a_link_out_of_the_repo(repo, tmp_path, layout):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_bytes((CANARY + "\n").encode())
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "char", "regex": "."}],
        "ignore_paths": ["README.md", ".secret-guard.json"]}))
    if layout == "tracked link":
        symlink_or_skip(outside / "notes.txt", repo / "notes.txt")
        git(repo, "add", "notes.txt")
    else:
        write(repo, "d/notes.txt", "")
        git(repo, "add", "d/notes.txt")
        (repo / "d" / "notes.txt").unlink()
        (repo / "d").rmdir()
        symlink_or_skip(outside, repo / "d")  # the index still lists d/notes.txt
    git(repo, "add", ".secret-guard.json")
    r = py("secret_guard.py", "--tree", "--dir", str(repo))
    assert_canary_absent(r.stdout + r.stderr)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_a_linked_config_is_refused_not_read(repo, tmp_path, mode):
    outside = tmp_path / "outside.json"
    outside.write_bytes(json.dumps({"extra_patterns": [{"label": CANARY, "regex": "("}]}).encode())
    symlink_or_skip(outside, repo / ".secret-guard.json")
    r = py("secret_guard.py", mode, "--dir", str(repo))
    assert r.returncode == 2 and "link" in r.stderr, r.stdout + r.stderr
    assert CANARY not in r.stdout + r.stderr


# A folder swapped for a link after the guard checked it, before it opens the file inside: the
# check must not be the only defence. The hook runs right after the guard's lstat of the folder.
def secret_guard_module():
    from conftest import SCRIPTS
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import secret_guard
    return secret_guard


def dir_link_or_skip(target, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        symlink_or_skip(target, link)


def proc_fd_path(fd):
    return os.readlink("/proc/self/fd/%d" % fd)


@pytest.mark.parametrize("opener", ["native", "fallback that can name a handle's path",
                                    "fallback that cannot"])
def test_tree_read_never_follows_a_folder_swapped_after_its_check(repo, tmp_path, monkeypatch,
                                                                  opener):
    sg = secret_guard_module()
    if opener == "fallback that can name a handle's path":
        if not os.path.isdir("/proc/self/fd"):
            pytest.skip("no /proc/self/fd to stand in for a handle's path")
        monkeypatch.setattr(sg, "WALK_FDS", False)
        monkeypatch.setattr(sg, "handle_path", proc_fd_path, raising=False)
    elif opener == "fallback that cannot":
        monkeypatch.setattr(sg, "WALK_FDS", False)
        monkeypatch.setattr(sg, "handle_path", lambda fd: None, raising=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_bytes((CANARY + "\n").encode())
    write(repo, "d/notes.txt", "inside\n")
    folder = repo / "d"
    root = sg.Path(str(repo)).resolve()
    real_lstat, done = os.lstat, []

    def lstat(path, *a, **kw):
        st = real_lstat(path, *a, **kw)
        if not done and os.path.normcase(str(path)) == os.path.normcase(str(root / "d")):
            done.append(True)
            folder.rename(tmp_path / "moved")
            dir_link_or_skip(outside, folder)
        return st

    monkeypatch.setattr(os, "lstat", lstat)
    try:
        data = sg.read_inside(root, "d/notes.txt", sg.MAX_FILE_BYTES)
    except SystemExit as e:
        assert opener == "fallback that cannot" and e.code == 2
        data = b""
    except (OSError, sg.Refused):
        data = b""
    assert done, "the hook never ran"
    assert_canary_absent(data.decode("utf-8", "replace"))
    assert opener != "fallback that cannot" or not data



@pytest.mark.parametrize("by_path", [False, True], ids=["native", "fallback"])
def test_read_inside_reads_a_plain_file_in_a_folder(repo, monkeypatch, by_path):
    sg = secret_guard_module()
    if by_path:
        if not os.path.isdir("/proc/self/fd"):
            pytest.skip("no /proc/self/fd to stand in for a handle's path")
        monkeypatch.setattr(sg, "WALK_FDS", False)
        monkeypatch.setattr(sg, "handle_path", proc_fd_path)
    write(repo, "d/e/notes.txt", "inside\n")
    root = sg.Path(str(repo)).resolve()
    assert sg.read_inside(root, "d/e/notes.txt", sg.MAX_FILE_BYTES) == b"inside\n"

# --- the user's git config never changes what --staged reads or how it names a file (issue #56) ---

def git_older_than(repo, *version):
    text = git(repo, "version").split()[2]
    return tuple(int(n) for n in text.split(".")[:2]) < version


def set_config(repo, settings):
    """In the test's own repository, never globally."""
    for key, value in settings:
        if key in ("diff.srcPrefix", "diff.dstPrefix") and git_older_than(repo, 2, 45):
            pytest.skip("git before 2.45 does not know %s" % key)
        git(repo, "config", key, value)


DIFF_CONFIGS = {
    "none": [],
    "mnemonicPrefix": [("diff.mnemonicPrefix", "true")],
    "noprefix": [("diff.noprefix", "true")],
    "src and dst prefix": [("diff.srcPrefix", "old/"), ("diff.dstPrefix", "new/")],
    "dst prefix /dev/": [("diff.dstPrefix", "/dev/")],
    "dst prefix empty": [("diff.dstPrefix", "")],
    "all prefixes": [("diff.mnemonicPrefix", "true"), ("diff.noprefix", "true"),
                     ("diff.srcPrefix", "x"), ("diff.dstPrefix", "y")],
    "color": [("color.ui", "always"), ("color.diff", "always")],
    "hunks joined": [("diff.interHunkContext", "9"), ("diff.context", "9")],
    "quotepath": [("core.quotepath", "true")],
}


@pytest.mark.parametrize("settings", DIFF_CONFIGS.values(), ids=DIFF_CONFIGS.keys())
def test_staged_names_and_ignores_files_as_tree_does(repo, settings):
    """The class of bug: output of git that the user's config shapes is parsed as if it had its
    default form. Whatever the config, --staged and --tree report the same lines."""
    write(repo, ".secret-guard.json", json.dumps({"ignore_paths": ["fixtures/*"]}))
    for name in ("fixtures/s.txt", "null", "a.txt", "b/x.txt", "i/y.txt", "new/z.txt",
                 "b/b/deep.txt", "caf\u00e9.txt"):
        write(repo, name, "one\nk = " + AWS + "\n")
    git(repo, "add", ".")
    set_config(repo, settings)
    tree = py("secret_guard.py", "--tree", "--dir", str(repo))
    staged = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert (tree.returncode, staged.returncode) == (1, 1), staged.stdout + staged.stderr
    assert sorted(staged.stdout.splitlines()) == sorted(tree.stdout.splitlines())
    named = {line.split(":")[0] for line in staged.stdout.splitlines()}
    # `null`: under the prefix /dev/ its header reads as "no file", and it went unscanned.
    assert {"a.txt", "b/x.txt", "b/b/deep.txt", "null"} <= named
    assert "fixtures/s.txt" not in named


@pytest.mark.parametrize("settings", DIFF_CONFIGS.values(), ids=DIFF_CONFIGS.keys())
def test_an_ignored_file_does_not_block_the_commit(repo, settings):
    write(repo, ".secret-guard.json", json.dumps({"ignore_paths": ["fixtures/*"]}))
    stage(repo, "fixtures/s.txt", "k = " + AWS + "\n")
    set_config(repo, settings)
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 0, r.stdout


# --- both modes read the same files, whatever git attributes, config or content say ---

def scan(repo, mode, folder="."):
    return py("secret_guard.py", mode, "--dir", str(repo / folder))


def assert_both_report(repo, *places):
    """Both modes exit 1 and print the same findings, one per place (`path:line`)."""
    tree, staged = scan(repo, "--tree"), scan(repo, "--staged")
    assert (tree.returncode, staged.returncode) == (1, 1), (tree, staged)
    lines = sorted(staged.stdout.splitlines())
    assert lines == sorted(tree.stdout.splitlines())
    assert [line.split(": ")[0] for line in lines] == sorted(places)


@pytest.mark.parametrize("attribute", ["-diff", "binary", "diff=conv", "-text", "diff=marked"])
def test_both_modes_scan_a_file_whatever_its_attributes(repo, attribute):
    git(repo, "config", "diff.conv.textconv", "echo converted")
    git(repo, "config", "diff.marked.binary", "true")
    write(repo, ".gitattributes", "*.dat %s\n" % attribute)
    write(repo, "a.dat", "one\nk = " + AWS + "\n")
    git(repo, "add", ".")
    assert_both_report(repo, "a.dat:2")


def test_staged_scan_reads_converted_text_as_well(repo):
    git(repo, "config", "diff.conv.textconv", "echo 'k = %s' #" % AWS)
    write(repo, ".gitattributes", "*.dat diff=conv\n")
    write(repo, "a.dat", "packed\nk = " + GITHUB + "\n")
    git(repo, "add", ".")
    r = scan(repo, "--staged")
    assert r.returncode == 1, r
    assert "a.dat:2: GitHub token" in r.stdout and "a.dat:1: AWS access key id" in r.stdout


def test_staged_scan_covers_the_whole_index_from_a_subfolder(repo):
    git(repo, "config", "diff.relative", "true")
    write(repo, "sub/in.txt", "k = " + AWS + "\n")
    write(repo, "out.txt", "k = " + AWS + "\n")
    git(repo, "add", ".")
    r = scan(repo, "--staged", "sub")
    assert r.returncode == 1 and "sub/in.txt:1:" in r.stdout and "out.txt:1:" in r.stdout, r
    assert "in.txt:1:" in scan(repo, "--tree", "sub").stdout


@pytest.mark.parametrize("setting", ["true", "copies"])
def test_both_modes_scan_a_file_at_its_new_path(repo, setting):
    """fixtures/ is ignored; the same content at a path that is not ignored is scanned."""
    git(repo, "config", "diff.renames", setting)
    write(repo, ".secret-guard.json", json.dumps({"ignore_paths": ["fixtures/*"]}))
    write(repo, "fixtures/s.txt", "k = " + AWS + "\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fixture")
    git(repo, "mv", "fixtures/s.txt", "moved.txt")
    assert_both_report(repo, "moved.txt:1")


def test_staged_scan_reads_the_blob_that_will_be_committed(repo):
    stage(repo, "a.txt", "k = " + AWS + "\n")
    write(repo, "other.txt", "harmless\n")
    blob = git(repo, "rev-parse", ":a.txt").strip()
    git(repo, "replace", blob, git(repo, "hash-object", "-w", "other.txt").strip())
    write(repo, "a.txt", "harmless\n")  # else git may read the unchanged working file instead
    r = scan(repo, "--staged")
    assert r.returncode == 1 and "a.txt:1:" in r.stdout, r


BIG = b"filler\n" * 200000  # 1.4 MB
CONTENTS = {
    "NUL first": (b"\0\0\nk = %s\n", 2),
    "NUL next to the value": (b"one\nk = \0%s\0tail\n", 2),
    "NUL after 8000 bytes": (b"one\nk = %s\n" + b"x" * 9000 + b"\0\n", 2),
    "over 1 MB": (BIG + b"k = %s\n", 200001),
    "over 1 MB with a NUL": (b"\0\n" + BIG + b"k = %s\n", 200002),
}


@pytest.mark.parametrize("content,line", CONTENTS.values(), ids=CONTENTS.keys())
def test_both_modes_scan_every_size_and_content(repo, content, line):
    (repo / "a.bin").write_bytes(content.replace(b"%s", AWS.encode()))
    git(repo, "add", "a.bin")
    assert_both_report(repo, "a.bin:%d" % line)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_both_modes_scan_wide_text(repo, encoding):
    (repo / "a.env").write_bytes(("one\r\nk = " + AWS + "\r\n").encode(encoding))
    git(repo, "add", "a.env")
    assert_both_report(repo, "a.env:2")


def test_a_value_split_by_nul_bytes_is_reported_once(repo):
    """A record is read as it is and with its NUL bytes left out; one value is one finding."""
    (repo / "a.bin").write_bytes(b"\0 k = " + AWS.encode() + b" \0\n")
    git(repo, "add", "a.bin")
    assert_both_report(repo, "a.bin:1")


WIDE = ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
STRING_TABLES = {
    "string before": ("name\0%s\0\0", AWS),
    "string after": (" %s\0Next\0", AWS),
    "string after a token": (" %s\0Next\0", HF),
    "strings on both sides": ("name\0%s\0Next\0", SKKEY),
    "two terminators": ("name\0\0%s\0\0Next\0", GITHUB),
}


@pytest.mark.parametrize("encoding", ["ascii"] + WIDE)
@pytest.mark.parametrize("table,value", STRING_TABLES.values(), ids=STRING_TABLES.keys())
def test_both_modes_read_nul_terminated_strings_one_by_one(repo, encoding, table, value):
    (repo / "a.bin").write_bytes((table % value).encode(encoding))
    git(repo, "add", "a.bin")
    assert_both_report(repo, "a.bin:1")
    assert "(%d chars)" % len(value) in scan(repo, "--tree").stdout


# Characters with a byte that is an ASCII letter, digit, underscore or hyphen, and a few without.
NEIGHBOURS = "\u3000\u3001\u3002\u300c\u300d\u3010\u3011\u3042\u302d\u2d30\u5f00\u4e5f\u0130\u0301" \
             "\u00e9\u0100\uff1d\uffff\U0001f511\U00010000\U00013000"


@pytest.mark.parametrize("encoding", WIDE)
def test_both_modes_find_a_wide_value_between_any_two_characters(repo, encoding):
    lines = ["one"] + [c + value + c for c in NEIGHBOURS for value in (AWS, GOOGLE)]
    (repo / "a.txt").write_bytes("\n".join(lines + [""]).encode(encoding))
    git(repo, "add", "a.txt")
    assert_each_mode_prints(repo, *(
        "a.txt:%d: %s... (%d chars)" % (n, found, size) for n, (found, size) in enumerate(
            [("AWS access key id: AKIA", 20), ("Google API key: AIza", 39)] * len(NEIGHBOURS), 2)))


@pytest.mark.parametrize("ending", ["", "\n"])
@pytest.mark.parametrize("encoding", WIDE)
def test_a_wide_value_at_the_end_of_a_file_is_found(repo, encoding, ending):
    (repo / "a.txt").write_bytes(("one\n\u3000" + AWS + ending).encode(encoding))
    git(repo, "add", "a.txt")
    assert_each_mode_prints(repo, "a.txt:2: AWS access key id: AKIA... (20 chars)")


@pytest.mark.parametrize("way,encoding", [(2, "utf-16-be"), (3, "utf-16-le"),
                                          (4, "utf-32-be"), (5, "utf-32-le")])
def test_wide_text_is_read_as_its_decoding_is(monkeypatch, way, encoding):
    """Random text. The way to read an encoding finds what the patterns find in the text itself,
    with one sign for each character that is not ASCII, on the line that git counts. All ways
    together find it too, and the same in pieces of any size."""
    guard = secret_guard_module()
    cfg = {"extra_patterns": [], "allow_substrings": [], "ignore_paths": []}
    rnd, ways, total = random.Random(encoding), guard.WIDE, 0
    parts = [AWS, SKKEY, HF, JWT, GOOGLE, ASSIGNED, "token=", VALUE, " ", "-", "x", "=", "'", "\0",
             "\r", "\n", "\r\n"]
    for _ in range(300):
        text = "".join(rnd.choice(rnd.choice([parts, parts, NEIGHBOURS])) if rnd.random() < 0.8
                       else chr(rnd.randint(0x80, 0xd7ff)) for _ in range(rnd.randint(1, 25)))
        raw, want = text.encode(encoding), []
        for m in guard.re.finditer(r"[^\0\r\n]+", text):
            line = guard.re.sub(r"[^\x01-\x7f]", "\ufffd", m.group())
            for label, rx in guard.PATTERNS:
                for hit in rx.finditer(line):
                    before = text[:m.start() + hit.start()].encode(encoding)
                    value = guard.value_of(label, hit, cfg)
                    want += [(before.count(b"\n") + 1, label, value)] if value else []
        monkeypatch.setattr(guard, "WIDE", [ways[way]])
        assert findings_in(guard, raw, 1 << 20, 1 << 16, monkeypatch) == sorted(want), text
        monkeypatch.setattr(guard, "WIDE", ways)
        got = findings_in(guard, raw, 1 << 20, 1 << 16, monkeypatch)
        assert {hit[:2] for hit in want} <= {hit[:2] for hit in got}, text
        for piece in (1, 7, 64):
            assert findings_in(guard, raw, piece, 700, monkeypatch) == got, (piece, text)
        total += len(want)
    assert total > 300


# --- a record is read in pieces ---

PIECE = 1 << 20


def assert_each_mode_prints(repo, *lines):
    for mode in ("--staged", "--tree"):
        assert scan(repo, mode).stdout.splitlines() == list(lines), mode


@pytest.mark.parametrize("encoding", ["ascii", "utf-16-le", "utf-32-be"])
@pytest.mark.parametrize("pieces", [1, 2])
def test_a_value_across_two_pieces_is_reported_once_on_its_line(repo, encoding, pieces):
    width = len("x".encode(encoding))
    start = pieces * PIECE - 10 * width
    line = " " * (start // width) + SKKEY + " " * 3000
    (repo / "a.txt").write_bytes((line + "\nplain\nk = " + AWS + "\n").encode(encoding))
    git(repo, "add", "a.txt")
    assert_each_mode_prints(
        repo, "a.txt:1: API key (sk-/pa- prefix): sk-a... (%d chars)" % len(SKKEY),
        "a.txt:3: AWS access key id: AKIA... (20 chars)")


@pytest.mark.parametrize("sign", ["added", "removed"])
def test_a_later_piece_of_a_diff_line_is_content(repo, sign):
    """The second piece starts with text that has the form of a diff header or an added line."""
    first = "x" * (PIECE - 1)
    stage(repo, "a.txt", first + "diff --git a/b b/b\n")
    stage(repo, "b.txt", first + "+k = " + AWS + "\n")
    if sign == "added":
        assert_both_report(repo, "b.txt:1")
        return
    git(repo, "commit", "-q", "-m", "long lines")
    stage(repo, "a.txt", "short\nk = " + AWS + "\n")
    stage(repo, "b.txt", "short\n")
    assert_both_report(repo, "a.txt:2")


def test_an_allow_marker_counts_for_its_whole_line(repo):
    stage(repo, "a.txt", "k = " + SKKEY + " " * (2 * PIECE) + "# secret-guard: allow test vector\n"
          "k = " + AWS + "\n")
    assert_both_report(repo, "a.txt:2")


MARKER = "# secret-guard: allow test vector"


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("encoding,strings", [
    ("ascii", AWS + "\0\0" + MARKER),
    ("utf-16-le", AWS + "\0" + MARKER),
], ids=["ascii", "utf-16-le"])
def test_an_allow_marker_counts_for_every_string_on_its_line(repo, mode, encoding, strings):
    (repo / "a.bin").write_bytes((strings + "\n").encode(encoding))
    git(repo, "add", "a.bin")
    r = scan(repo, mode)
    assert (r.returncode, r.stdout) == (0, "secret_guard: clean\n"), r


@pytest.mark.parametrize("encoding", ["ascii"] + WIDE)
@pytest.mark.parametrize("end", ["\n", "\r"])
def test_an_allow_marker_ends_with_its_line(repo, encoding, end):
    (repo / "a.bin").write_bytes(
        ("name\0\0" + MARKER + end + "k = " + AWS + "\0\0").encode(encoding))
    git(repo, "add", "a.bin")
    assert_both_report(repo, "a.bin:%d" % (2 if end == "\n" else 1))


def findings_in(guard, raw, piece, overlap, monkeypatch, patterns=()):
    monkeypatch.setattr(guard, "PIECE", piece, raising=False)
    monkeypatch.setattr(guard, "OVERLAP", overlap, raising=False)
    cfg = {"extra_patterns": [(p, guard.re.compile(p)) for p in patterns],
           "allow_substrings": [], "ignore_paths": []}
    stream = io.BytesIO(raw)
    out, lineno = [], 0
    for first in iter(lambda: stream.readline(guard.PIECE), b""):
        lineno += 1
        out += [(lineno,) + hit for hit in guard.scan_record(first, stream, cfg)]
    return sorted(out)


@pytest.mark.parametrize("encoding", ["utf-8"] + WIDE)
def test_reading_in_pieces_finds_what_reading_whole_finds(monkeypatch, encoding):
    """Random records, several piece sizes: the findings and their lines are the same."""
    guard = secret_guard_module()
    rnd = random.Random(encoding)
    parts = [AWS, SKKEY, HF, SLACK, ASSIGNED, "k = ", " ", "-", "x", "\u00e9", "\0", "\0\0", "\r",
             "\u2028", "\n", "word word", "=", "'", "# secret-guard: allow y", "sk-"]
    patterns = [r"^k = \w+", r"\w+word$", r"(?<=k = )\w{3}"]
    found = 0
    for _ in range(300):
        raw = "".join(rnd.choice(parts) for _ in range(rnd.randint(1, 25))).encode(encoding)
        whole = findings_in(guard, raw, 1 << 20, 1 << 16, monkeypatch, patterns)
        found += len(whole)
        for piece in (1, 7, 64, 501):
            assert findings_in(guard, raw, piece, 700, monkeypatch, patterns) == whole, (piece, raw)
        # An overlap that is shorter than the record, and longer than any of these values.
        if encoding == "utf-8" and b"word word" * 2 not in raw:
            short = findings_in(guard, raw, 40, 150, monkeypatch)
            assert short == findings_in(guard, raw, 1 << 20, 1 << 16, monkeypatch), raw
    assert found > 300


@pytest.mark.parametrize("fill", [b"\0", b" ", b"x", b"a\0", b"\xff", b"plain text\r"])
def test_memory_does_not_grow_with_the_length_of_a_record(monkeypatch, fill):
    guard = secret_guard_module()
    peaks = []
    for size in (1 << 17, 1 << 19):
        raw = (fill * size)[:size] + b" k = " + AWS.encode() + b"\n"
        tracemalloc.start()
        try:
            base = tracemalloc.get_traced_memory()[0]
            hits = findings_in(guard, raw, 1 << 14, 1 << 10, monkeypatch)
            peaks.append(tracemalloc.get_traced_memory()[1] - base)
        finally:
            tracemalloc.stop()
        assert [(line, label) for line, label, _ in hits] == [(1, "AWS access key id")]
    # BytesIO shares the buffer it is given, so the records themselves are not in the peak.
    assert peaks[1] < 1.5 * peaks[0] and peaks[1] < 1 << 20, peaks


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("error", [MemoryError(), OSError(12, "Cannot allocate memory")],
                         ids=["MemoryError", "ENOMEM"])
def test_running_out_of_memory_exits_2(repo, monkeypatch, capsys, mode, error):
    guard = secret_guard_module()
    stage(repo, "a.txt", "k = " + AWS + "\n")

    def fail(*args, **kwargs):
        raise error

    if isinstance(error, MemoryError):
        monkeypatch.setattr(guard, "scan_line", fail)
    else:
        monkeypatch.setattr(guard.subprocess, "Popen", fail)
    with pytest.raises(SystemExit) as stop:
        guard.main([mode, "--dir", str(repo)])
    out, err = capsys.readouterr()
    assert stop.value.code == 2 and "memory" in err and "clean" not in out, (out, err)


# --- the time for one line grows with its length ---

VALUE = "hunter2hunter2X9"
LONG_LINES = {
    "one name of keywords": ("token", " " + ASSIGNED, "Assigned secret: hunt... (16 chars)"),
    "one name with underscores": ("password_", " " + ASSIGNED, "Assigned secret: hunt... (16 chars)"),
    "one run with hyphens": ("eyJ-", " " + JWT, "JWT: eyJh... (%d chars)" % len(JWT)),
}


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("unit,tail,finding", LONG_LINES.values(), ids=LONG_LINES.keys())
def test_a_line_of_1_mb_is_scanned_in_seconds(repo, mode, unit, tail, finding):
    stage(repo, "a.txt", unit * (1000000 // len(unit)) + tail + "\nk = " + AWS + "\n")
    r = py("secret_guard.py", mode, "--dir", str(repo), timeout=20)
    assert r.stdout.splitlines() == ["a.txt:1: " + finding,
                                     "a.txt:2: AWS access key id: AKIA... (20 chars)"], r


# What the two patterns with a run of any length mean, each as one regular expression.
MEANING = {
    "JWT": r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "Assigned secret":
        r"(?i)(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)\w*[\"']?"
        r"\s*[=:]\s*[\"']?([A-Za-z0-9/+_.\-]{12,})",
}
WORDS = {
    "JWT": ["eyJ", "eyJ", "-eyJ", "-", ".", ".", " ", "_", "a" * 9, "b" * 10, "\u00e9",
            "eyJ" + "c" * 10 + ".", "d" * 10 + ".", "d" * 10 + "."],
    "Assigned secret": [
        "token", "Secret", "passwd", "password", "api", "access", "key", "-key", "_key", "api-key",
        "access-key", "-", "_", "=", "=", ":", " ", "\t", "'", '"', "a1", "x" * 11, "y" * 12, ".",
        "\u017fecret", "to\u212aen", "\u00e9", "\x1c"],
}


@pytest.mark.parametrize("label", MEANING)
def test_a_pattern_with_a_long_run_matches_what_it_means(label):
    guard = secret_guard_module()
    found = dict(guard.PATTERNS)[label]
    meant = guard.re.compile(MEANING[label])
    rnd, matches = random.Random(label), 0
    for _ in range(30000):
        text = "".join(rnd.choice(WORDS[label]) for _ in range(rnd.randint(1, 14)))
        at = rnd.randint(0, len(text)) if rnd.random() < 0.3 else 0
        want = [(m.span(), m.groups()) for m in meant.finditer(text, at)]
        assert [(m.span(), m.groups()) for m in found.finditer(text, at)] == want, (text, at)
        matches += len(want)
    assert matches > 1000


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("length", [64, 65, 5000])
def test_a_long_name_before_the_value_is_read(repo, mode, length):
    stage(repo, "a.txt", "token" + "_x" * length + " = " + VALUE + "\n")
    assert scan(repo, mode).stdout == "a.txt:1: Assigned secret: hunt... (16 chars)\n"


def test_line_numbers_count_context_lines(repo, monkeypatch):
    lines = ["line %d\n" % i for i in range(1, 13)]
    stage(repo, "a.txt", "".join(lines))
    git(repo, "commit", "-q", "-m", "a")
    lines[3], lines[7] = "changed\n", "k = " + AWS + "\n"
    stage(repo, "a.txt", "".join(lines))
    git(repo, "config", "diff.interHunkContext", "9")
    assert "a.txt:8:" in scan(repo, "--staged").stdout
    monkeypatch.setenv("GIT_DIFF_OPTS", "--unified=3")
    assert "a.txt:8:" in scan(repo, "--staged").stdout


# --- a tracked path that was not read is named ---

def test_tree_scan_names_each_tracked_path_it_did_not_read(repo):
    for name in ("gone.txt", "swapped/x.txt", "read.txt"):
        stage(repo, name, "harmless\n")
    (repo / "gone.txt").unlink()
    (repo / "swapped" / "x.txt").unlink()
    (repo / "swapped" / "x.txt").mkdir()
    r = scan(repo, "--tree")
    assert r.returncode == 0, r
    assert "not scanned: gone.txt: " in r.stderr and "not scanned: swapped/x.txt: " in r.stderr
    assert "read.txt" not in r.stderr
    assert "2 tracked path(s) not scanned" in r.stdout


def test_tree_scan_names_a_tracked_link(repo):
    symlink_or_skip("README.md", repo / "link.md")
    git(repo, "add", "link.md")
    r = scan(repo, "--tree")
    assert r.returncode == 0 and "not scanned: link.md: " in r.stderr, r
    assert "1 tracked path(s) not scanned" in r.stdout


def test_unread_paths_are_named_next_to_findings_too(repo):
    stage(repo, "gone.txt", "harmless\n")
    (repo / "gone.txt").unlink()
    stage(repo, "a.txt", "k = " + AWS + "\n")
    r = scan(repo, "--tree")
    assert r.returncode == 1 and "a.txt:1:" in r.stdout and "gone.txt" in r.stderr, r


def test_staged_scan_names_an_unmerged_path(repo):
    base = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "other")
    write(repo, "README.md", "theirs\n")
    git(repo, "commit", "-q", "-am", "theirs")
    git(repo, "checkout", "-q", base)
    write(repo, "README.md", "ours\n")
    git(repo, "commit", "-q", "-am", "ours")
    assert run(["git", "-C", str(repo), "merge", "other"]).returncode != 0
    r = scan(repo, "--staged")
    assert r.returncode == 0 and "not scanned: README.md: " in r.stderr, r
    assert "1 tracked path(s) not scanned" in r.stdout


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_a_full_scan_says_only_clean(repo, mode):
    stage(repo, "a.txt", "harmless\n")
    r = scan(repo, mode)
    assert (r.returncode, r.stdout, r.stderr) == (0, "secret_guard: clean\n", "")


# --- names git quotes, and patterns whose first group may not take part ---

ODD_NAMES = ['quo"te.txt', "tab\there.txt", "trailing ", " leading", "back\\slash.txt",
             "new\nline.txt", "a b.txt", "caf\u00e9 \"x\".txt", "\"b/x\"", "bell\a.txt"]


@pytest.mark.skipif(os.name == "nt", reason="Windows allows none of these names")
@pytest.mark.parametrize("name", ODD_NAMES)
def test_both_modes_name_and_ignore_an_odd_path_alike(repo, name):
    stage(repo, name, "k = " + AWS + "\n")
    tree, staged = scan(repo, "--tree"), scan(repo, "--staged")
    assert (tree.returncode, staged.returncode) == (1, 1), (tree, staged)
    assert staged.stdout == tree.stdout and len(staged.stdout.splitlines()) == 1
    write(repo, ".secret-guard.json", json.dumps({"ignore_paths": [name]}))
    assert [scan(repo, m).returncode for m in ("--tree", "--staged")] == [0, 0]


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file system that takes any bytes")
def test_both_modes_scan_a_file_whose_name_is_not_utf_8(repo):
    with open(os.path.join(os.fsencode(str(repo)), b"bad\xff.txt"), "wb") as f:
        f.write(("k = " + AWS + "\n").encode())
    git(repo, "add", ".")
    assert_both_report(repo, "bad\\udcff.txt:1")


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_output_escapes_control_characters_in_a_value(repo, mode):
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "after mark", "regex": "mark(.{6,})"}]}))
    stage(repo, "a.txt", "mark\x1b[2Jabcdef\n")
    r = scan(repo, mode)
    assert r.returncode == 1 and "\x1b" not in r.stdout and "\\x1b[2J" in r.stdout, r


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_output_escapes_control_characters_in_a_label(repo, mode):
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "x\x1b[2K\nnext line", "regex": "marked"}]}))
    stage(repo, "a.txt", "marked\n")
    r = scan(repo, mode)
    assert r.stdout == "a.txt:1: x\\x1b[2K\\nnext line: mark... (6 chars)\n", r
    assert r.returncode == 1


def test_output_escapes_control_characters_in_a_config_error(repo):
    write(repo, ".secret-guard.json", json.dumps({
        "extra_patterns": [{"label": "x", "regex": "(?\x1b)"}]}))
    r = scan(repo, "--tree")
    assert r.returncode == 2 and "\x1b" not in r.stderr and "extra_patterns" in r.stderr, r


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
@pytest.mark.parametrize("regex,text,shown", [
    ("(alpha)|(kilo)", "a kilo b", "kilo... (4 chars)"),
    ("(alpha)|(kilo)", "a alpha b", "alph... (5 chars)"),
    ("(?:id=(\\d+)|code-\\d+)", "code-77", "code... (7 chars)"),
])
def test_a_first_group_that_takes_no_part_falls_back_to_the_match(repo, mode, regex, text, shown):
    write(repo, ".secret-guard.json", json.dumps({
        "ignore_paths": [".secret-guard.json"],
        "extra_patterns": [{"label": "word", "regex": regex}]}))
    stage(repo, "a.txt", text + "\n")
    r = scan(repo, mode)
    assert r.returncode == 1 and "Traceback" not in r.stderr, r
    assert r.stdout == "a.txt:1: word: %s\n" % shown


def test_not_a_git_repo_is_an_error(tmp_path):
    # The ceiling stops git's walk up at the temp dir, so a checkout around pytest's base temp
    # dir (a sandbox that keeps scratch files in the working copy) is not found instead.
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(tmp_path.resolve().parent))
    r = py("secret_guard.py", "--staged", "--dir", str(tmp_path), env=env)
    assert r.returncode not in (0, 1)


@pytest.mark.parametrize("mode", ["--staged", "--tree", "--install-hook"])
def test_without_git_it_exits_2_in_one_line(repo, tmp_path, mode):
    """Exit 1 says that a secret was found."""
    (tmp_path / "empty").mkdir()
    r = py("secret_guard.py", mode, "--dir", str(repo),
           env=dict(os.environ, PATH=str(tmp_path / "empty")))
    assert (r.returncode, r.stdout) == (2, ""), r
    assert r.stderr.startswith("secret_guard: cannot run git: ") and r.stderr.count("\n") == 1


# ---- the installed pre-commit hook, exercised with real `git commit` ----

def test_hook_blocks_a_secret_commit_and_allows_a_clean_one(repo):
    assert py("secret_guard.py", "--install-hook", "--dir", str(repo)).returncode == 0
    before = git(repo, "rev-parse", "HEAD").strip()

    stage(repo, "a.txt", "k = " + SKKEY + "\n")
    blocked = run(["git", "-C", str(repo), "commit", "-m", "add secret"])
    assert blocked.returncode != 0
    assert git(repo, "rev-parse", "HEAD").strip() == before

    git(repo, "reset", "-q")
    stage(repo, "b.txt", "harmless\n")
    ok = run(["git", "-C", str(repo), "commit", "-m", "harmless"])
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert git(repo, "rev-parse", "HEAD").strip() != before


def test_no_verify_bypasses_the_hook_which_is_why_ci_is_needed(repo):
    py("secret_guard.py", "--install-hook", "--dir", str(repo))
    stage(repo, "a.txt", "k = " + SKKEY + "\n")
    r = run(["git", "-C", str(repo), "commit", "--no-verify", "-m", "bypass"])
    assert r.returncode == 0
    # The whole-tree scan is what catches it afterwards.
    assert py("secret_guard.py", "--tree", "--dir", str(repo)).returncode == 1


def test_install_refuses_to_overwrite_a_foreign_hook_unless_forced(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho mine\n")
    assert py("secret_guard.py", "--install-hook", "--dir", str(repo)).returncode == 2
    assert "echo mine" in hook.read_text()
    assert py("secret_guard.py", "--install-hook", "--force", "--dir", str(repo)).returncode == 0
    assert "secret_guard.py" in hook.read_text()


def test_reinstall_replaces_our_own_hook(repo):
    assert py("secret_guard.py", "--install-hook", "--dir", str(repo)).returncode == 0
    assert py("secret_guard.py", "--install-hook", "--dir", str(repo)).returncode == 0


def test_hook_works_from_a_linked_worktree(repo, tmp_path):
    py("secret_guard.py", "--install-hook", "--dir", str(repo))
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "feature")
    write(wt, "a.txt", "k = " + SKKEY + "\n")
    git(wt, "add", "a.txt")
    r = run(["git", "-C", str(wt), "commit", "-m", "secret in worktree"])
    assert r.returncode != 0


# ---- bare vendor formats: tree mode, negatives, placeholders, output ----

NEW_FORMATS = [GOOGLE, HF, NPM, ASIA, LIVE, RLIVE]


@pytest.mark.parametrize("value", NEW_FORMATS)
def test_new_formats_are_flagged_in_tree_mode(repo, value):
    write(repo, "a.txt", "one\nv " + value + "\n")
    git(repo, "add", "a.txt")
    r = py("secret_guard.py", "--tree", "--dir", str(repo))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "a.txt:2:" in r.stdout


@pytest.mark.parametrize("value", NEW_FORMATS)
def test_new_formats_print_only_label_and_first_four_chars(repo, value):
    stage(repo, "a.txt", "v " + value + "\n")
    out =py("secret_guard.py", "--staged", "--dir", str(repo))
    text = out.stdout + out.stderr
    assert value[:4] + "... (%d chars)" % len(value) in text
    assert value[4:] not in text


@pytest.mark.parametrize("line", [
    "g = " + GOOGLE[:-1],               # Google: one character short
    "g = AIzb" + GOOGLE[4:],            # Google: wrong prefix
    "h = " + HF[:-1],                   # Hugging Face: too short
    "h = hg_" + HF[3:],                 # Hugging Face: wrong prefix
    "n = " + NPM[:-1],                  # npm: too short
    "n = nvm_" + NPM[4:],               # npm: wrong prefix
    "a = " + ASIA[:-1],                 # ASIA: too short
    "a = ASIB" + ASIA[4:],              # ASIA: wrong prefix
    "p = " + LIVE[:-8],                 # live key: too short
    "p = sk_test_" + LIVE[8:],          # test-mode key is not a live key
    "p = pk_live_" + LIVE[8:],          # publishable key is not secret
])
def test_new_formats_negative_cases_are_not_flagged(repo, line):
    stage(repo, "a.txt", line + "\n")
    r = py("secret_guard.py", "--staged", "--dir", str(repo))
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("value", [
    "AIza" + "example" + "A" * 28,
    "hf_" + "example" + "A" * 27,
    "npm_" + "example" + "A" * 29,
    "ASIA" + "EXAMPLE" + "A" * 9,
    "sk_live_" + "example" + "A" * 17,
])
def test_new_formats_documented_placeholders_are_not_flagged(repo, value):
    stage(repo, "a.txt", "v " + value + "\n")
    assert py("secret_guard.py", "--staged", "--dir", str(repo)).returncode == 0
