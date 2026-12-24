"""Box-audit scripts on malformed repo content, output paths that cannot be written and inputs
that cannot be read (issue #65). An uncaught exception exits 1, which audit.py and judge.py
document as a verdict, so each of these is skipped (repo content) or a usage error: exit 2 and one
line that names the path."""
import json
import os
import sys
from pathlib import Path

import pytest

from conftest import write
from test_box_audit import audit, commit, judge, owner, script  # noqa: F401  (owner: a fixture)

posix_permissions = pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs file permissions that bind: not Windows, not root")

# Runs in place of the judge and leaves a file behind, so a test can tell whether it ran.
TOUCH = "import sys; open(sys.argv[1], 'w').close()"


def assert_usage_error(code, stderr, path):
    assert code == 2, stderr
    assert "Traceback" not in stderr
    lines = stderr.splitlines()
    assert len(lines) == 1 and str(path) in lines[0], stderr


# ----- repo content: skipped -----------------------------------------------------------------

MALFORMED = {
    "deep arrays": "[" * 100000,
    "deep objects": '{"a":' * 30000,
    "closed deep arrays": "[" * 90000 + "]" * 90000,
    "deep scripts": '{"scripts": ' + "[" * 100000,
    "truncated": '{"scripts": {"check": "x"',
    "not json": "scripts: check\n",
    "empty": "",
    "top level is a list": '["scripts"]',
    "scripts is a list": '{"scripts": ["check"]}',
    "script name is half a character": '{"scripts": {"check:\\ud800": "x"}}',
}


@pytest.mark.parametrize("text", list(MALFORMED.values()), ids=list(MALFORMED))
def test_a_malformed_package_json_is_skipped(repo, tmp_path, text):
    """The class: no tracked package.json, however malformed, stops an audit. A good one beside
    it is still read."""
    write(repo, "package.json", text)
    write(repo, "web/package.json", '{"scripts": {"verify": "x"}}')
    commit(repo, "packages")
    r = script("collect.py", repo, "--no-remote", "--out", tmp_path / "ev.json")
    assert r.returncode == 0, r.stderr[-500:]
    evidence = json.loads((tmp_path / "ev.json").read_text(encoding="utf-8"))
    ci = next(c for c in evidence["collectors"] if c["name"] == "ci_config")
    assert ci["data"]["local_gate"] == [["web/package.json", "npm run verify"]]
    r = script("collect.py", repo, "--no-remote", "--format", "md", "--out", tmp_path / "ev.md")
    assert r.returncode == 0, r.stderr[-500:]
    r = script("audit.py", repo, "--no-remote", "--bundle-only", tmp_path / "bundle")
    assert r.returncode == 0, r.stderr[-500:]
    assert {p.name for p in (tmp_path / "bundle").iterdir()} == {"evidence.md", "prompt.md"}


# ----- output paths: usage errors ------------------------------------------------------------

@pytest.fixture(params=["is a file", "under a file",
                        pytest.param("read-only", marks=posix_permissions),
                        pytest.param("under read-only", marks=posix_permissions)])
def bad_folder(request, tmp_path):
    """An output folder that cannot be made or written to."""
    base = tmp_path / "outputs"
    if "file" in request.param:
        write(tmp_path, "outputs", "a file\n")
    else:
        base.mkdir()
        base.chmod(0o555)
    yield base / "sub" if request.param.startswith("under") else base
    if base.is_dir():
        base.chmod(0o755)


def test_collect_out_that_cannot_be_written_is_a_usage_error(repo, bad_folder):
    out = bad_folder / "ev.json"
    r = script("collect.py", repo, "--no-remote", "--out", out)
    assert_usage_error(r.returncode, r.stderr, out)


def test_audit_bundle_that_cannot_be_written_is_a_usage_error(repo, bad_folder):
    r = script("audit.py", repo, "--no-remote", "--bundle-only", bad_folder)
    assert_usage_error(r.returncode, r.stderr, bad_folder)


def audit_out(repo, owner, out, code, *args):  # noqa: F811
    """audit.py's exit code with `python -c code args` as the judge, in a work root it accepts."""
    return audit.main([str(repo), "--no-remote", "--out", str(out), "--work-root",
                       str(owner["root"]), "--", sys.executable, "-c", code]
                      + [str(a) for a in args])


def test_audit_out_that_cannot_be_written_is_refused_before_the_judge(
        repo, bad_folder, owner, capsys):  # noqa: F811
    ran = owner["tmp"] / "judge-ran"
    code = audit_out(repo, owner, bad_folder, TOUCH, ran)
    assert not ran.exists()
    assert_usage_error(code, capsys.readouterr().err, bad_folder)
    # Control: with a good folder the same command does run the judge.
    audit_out(repo, owner, owner["tmp"] / "cards", TOUCH, ran)
    assert ran.exists()


def test_audit_out_lost_while_the_judge_ran_is_a_usage_error(repo, owner, capsys):  # noqa: F811
    out = owner["tmp"] / "cards"
    swap = ("import os, sys; p = sys.argv[1]\n"
            "if os.path.isdir(p): os.rmdir(p); open(p, 'w').close()\n"
            "print('# Box audit: x')")
    code = audit_out(repo, owner, out, swap, out)
    assert out.is_file()  # the judge ran
    assert_usage_error(code, capsys.readouterr().err, out)


# ----- judge.py probe --instructions: a usage error, never LEAK ------------------------------

def probe(instructions, ran):
    return ["probe", "--instructions", str(instructions), "--", sys.executable, "-c", TOUCH,
            str(ran)]


@posix_permissions
@pytest.mark.parametrize("locked", ["file", "folder"])
def test_probe_with_unreadable_instructions_is_a_usage_error(tmp_path, locked):
    path = write(tmp_path, "locked/instr.md", "one two three four five six seven eight nine\n")
    target = path if locked == "file" else path.parent
    target.chmod(0)
    try:
        r = script("judge.py", *probe(path, tmp_path / "ran"))
    finally:
        target.chmod(0o755)
    assert_usage_error(r.returncode, r.stderr, path)
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("check", ["is_file", "read_text"])
def test_probe_whose_read_is_refused_is_a_usage_error(tmp_path, monkeypatch, capsys, check):
    """The same on every platform. Before Python 3.14, is_file raises too, for a file in a folder
    that cannot be searched."""
    path = write(tmp_path, "instr.md", "one two three four five six seven eight nine\n")
    real = getattr(Path, check)

    def refuse(self, *args, **kw):
        if self == path:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kw)
    monkeypatch.setattr(Path, check, refuse)
    code = judge.main(probe(path, tmp_path / "ran"))
    assert_usage_error(code, capsys.readouterr().err, path)
    assert not (tmp_path / "ran").exists()


def test_probe_with_missing_instructions_is_a_usage_error(tmp_path):
    path = tmp_path / "none.md"
    r = script("judge.py", *probe(path, tmp_path / "ran"))
    assert_usage_error(r.returncode, r.stderr, path)
    assert not (tmp_path / "ran").exists()
