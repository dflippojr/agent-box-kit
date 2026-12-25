"""Tests for the box-bootstrap skill (box/skills/box-bootstrap). Sample Python repos are built in
temp folders with real git, bootstrap runs as a subprocess the way SKILL.md documents it, and the
result is judged with box-audit's collectors (collect.py), not with bootstrap's own report and not
with box-audit's judge. The scripts bootstrap writes into the sample (gate, tamper guard, PR-body
lint, ready) are run there too."""
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import git, write

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "box" / "skills" / "box-bootstrap"
BOOTSTRAP = SKILL / "scripts" / "bootstrap.py"
TEMPLATES = SKILL / "templates"
AGENT_READY = ROOT / "agent-ready" / "templates"
sys.path.insert(0, str(ROOT / "box" / "skills" / "box-audit" / "scripts"))

import collect  # noqa: E402

PROFILES = ["home", "corporate"]
DOCS = ["docs/README.md", "docs/architecture.md", "docs/data-model.md", "docs/runtime.md",
        "docs/testing.md"]
GOOD_BODY = """\
## What and why

Adds a thing.

## Proof

| Acceptance criterion | How verified | Evidence |
|---|---|---|
| the thing works | `python scripts/check.py` | GATE_PASS, 1 passed |

### Not verified

Nothing on Windows.

### Gate changes

none

Closes #7
"""


def run(args, cwd=None, env=None):
    # PYTEST_ADDOPTS belongs to the outer test run (a --basetemp inside a checkout, say). The
    # sample repo's gate runs its own pytest, which must not inherit those options.
    env = {k: v for k, v in (os.environ if env is None else env).items()
           if k != "PYTEST_ADDOPTS"}
    return subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


def bootstrap(repo, *args, env=None):
    return run([sys.executable, "-B", BOOTSTRAP, repo] + list(args), env=env)


def in_repo(repo, script, *args):
    """Run a script bootstrap wrote, from the sample repo, with this interpreter (it has pytest)."""
    return run([sys.executable, "scripts/%s" % script] + list(args), cwd=repo)


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def new_repo(root, files):
    root.mkdir()
    git(root, "init", "-q")
    for key, value in (("user.email", "test@example.com"), ("user.name", "Test"),
                       ("commit.gpgsign", "false"), ("tag.gpgsign", "false"),
                       ("core.autocrlf", "false")):
        git(root, "config", key, value)
    for name, text in files.items():
        write(root, name, text)
    commit(root, "init")
    git(root, "branch", "-M", "main")
    return root


def empty_project(root):
    """A Python project with no tests and no CI."""
    return new_repo(root, {"pyproject.toml": '[project]\nname = "demo"\nversion = "0.1.0"\n',
                           "src/demo/__init__.py": "def add(a, b):\n    return a + b\n",
                           "README.md": "# demo\n"})


def project_with_tests(root):
    """A Python project with tests but no CI, and an AGENTS.md without a proof section."""
    return new_repo(root, {"pyproject.toml": '[project]\nname = "calc"\nversion = "0.1.0"\n',
                           "calc.py": "def add(a, b):\n    return a + b\n",
                           "tests/test_calc.py": "from calc import add\n\n\n"
                                                 "def test_add():\n    assert add(2, 2) == 4\n",
                           "AGENTS.md": "# AGENTS.md\n\n## Layout\n\ncalc.py holds it all.\n"})


SAMPLES = {"empty": empty_project, "tested": project_with_tests}


def head(repo, ref="HEAD"):
    return git(repo, "rev-parse", ref).strip()


def evidence(repo):
    found = collect.collect(repo, no_remote=True)
    return dict((c["name"], c["data"]) for c in found["collectors"])


@pytest.fixture(params=[(s, p) for s in SAMPLES for p in PROFILES],
                ids=lambda sp: "%s-%s" % sp)
def built(request, tmp_path):
    """A sample repo after one bootstrap run: (repo, profile, main before, result)."""
    sample, profile = request.param
    repo = SAMPLES[sample](tmp_path / sample)
    main_before = head(repo, "main")
    result = bootstrap(repo, "--profile", profile)
    return repo, profile, main_before, result


# ----- the acceptance criteria --------------------------------------------------------------

def test_every_g_and_w_item_is_present_by_the_collectors(built):
    repo, profile, _, result = built
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BOOTSTRAP_DONE" in result.stdout
    ev = evidence(repo)
    ci, proof, prot = ev["ci_config"], ev["proof_rules"], ev["protection"]
    # W: one command, AGENTS.md proof naming it, docs layer, verify skill, instance contract,
    # PR template.
    assert ("scripts/check.py", "scripts/check.py") in ci["local_gate"]
    assert proof["proof_excerpt"] and "python scripts/check.py" in proof["proof_excerpt"]
    assert set(DOCS) <= set(proof["docs"])
    assert proof["verify"] == [".agents/skills/verify/SKILL.md"]
    assert proof["instance_contract"] == ["docs/disposable-instance.md"]
    assert list(proof["pr_templates"].values()) == [["Proof", "Not verified", "Gate changes",
                                                    "Closes"]]
    if profile == "home":
        # G: the gate workflow runs on PRs and on pushes, without cancelling default-branch
        # runs; the tamper guard and the PR-body lint run in a workflow.
        gate = ci["workflows"][".github/workflows/gate.yml"]
        assert {"pull_request", "push"} <= set(gate["triggers"])
        assert any("scripts/check.py" in cmd for _, _, cmd in gate["runs"])
        assert [v for _, v in gate["cancel_in_progress"]] == [
            "${{ github.event_name == 'pull_request' }}"]
        checks = ci["workflows"][".github/workflows/pr-checks.yml"]
        for script in ("scripts/tamper_guard.py", "scripts/pr_body_lint.py"):
            assert any(script in cmd for _, _, cmd in checks["runs"]), script
        assert proof["pr_body_lint"] == [".github/workflows/pr-checks.yml"]
        assert prot["ready_scripts"] == []
    else:
        assert prot["ready_scripts"] == ["scripts/ready.py"]
        assert ci["workflows"] == {}


@pytest.mark.parametrize("sample", sorted(SAMPLES))
def test_corporate_writes_nothing_github_only(tmp_path, sample):
    repo = SAMPLES[sample](tmp_path / sample)
    result = bootstrap(repo, "--profile", "corporate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (repo / ".github").exists()
    assert not [f for f in collect.tracked_files(repo) if f.startswith(".github/")]
    assert "github" not in result.stdout.lower()
    for name in ["AGENTS.md", ".agents/skills/verify/SKILL.md", "docs/pull_request_template.md"]:
        assert "github" not in (repo / name).read_text(encoding="utf-8").lower(), name


def test_the_work_is_on_a_new_branch_and_main_is_unchanged(built):
    repo, profile, main_before, result = built
    assert result.returncode == 0, result.stdout + result.stderr
    assert head(repo, "main") == main_before
    assert git(repo, "symbolic-ref", "--short", "HEAD").strip() == "box-bootstrap"
    assert git(repo, "rev-list", "--count", "main..box-bootstrap").strip() != "0"
    assert git(repo, "status", "--porcelain").strip() == ""
    assert (repo / ".box-profile").read_text(encoding="utf-8") == profile + "\n"
    assert ".box-profile" not in git(repo, "ls-tree", "--name-only", "main")


def test_a_second_run_changes_nothing(built):
    repo, profile, main_before, result = built
    assert result.returncode == 0, result.stdout + result.stderr
    before = head(repo)
    again = bootstrap(repo, "--profile", profile)
    assert again.returncode == 0, again.stdout + again.stderr
    assert head(repo) == before
    assert head(repo, "main") == main_before
    assert git(repo, "status", "--porcelain").strip() == ""
    # The profile is on the branch now, so it no longer needs the option.
    assert bootstrap(repo).returncode == 0
    assert head(repo) == before


def test_owner_steps_are_printed_never_done(built):
    repo, profile, _, result = built
    assert result.returncode == 0
    steps = result.stdout.split("Owner steps", 1)[1]
    if profile == "home":
        assert "Require the checks `gate`, `tamper-guard` and `pr-body` on main" in steps
    else:
        assert "merge into main only on `python scripts/ready.py --body FILE` exit 0" in steps
    assert "D: bug-hunt history" in result.stdout and "P: deploy signals" in result.stdout
    assert git(repo, "tag").strip() == ""
    assert git(repo, "remote").strip() == ""


def test_no_profile_is_a_usage_error(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    result = bootstrap(repo)
    assert result.returncode == 2
    assert "no profile" in result.stderr
    assert git(repo, "branch", "--list").strip() == "* main"


@pytest.mark.parametrize("files, args", [
    ({"package.json": "{}\n", "index.js": "\n"}, ["--profile", "home"]),
    ({"pyproject.toml": "[project]\n"}, ["--profile", "home", "--stack", "javascript"]),
    ({"pyproject.toml": "[project]\n", "go.mod": "module x\n"}, ["--profile", "home"]),
    ({"README.md": "words\n"}, ["--profile", "home"]),
], ids=["javascript", "explicit-other", "mixed", "unknown"])
def test_a_non_python_stack_is_a_usage_error(tmp_path, files, args):
    repo = new_repo(tmp_path / "r", files)
    result = bootstrap(repo, *args)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "supported stacks: python" in result.stderr
    assert git(repo, "branch", "--list").strip() == "* main"


def test_a_mixed_repo_can_name_python(tmp_path):
    repo = new_repo(tmp_path / "r", {"pyproject.toml": "[project]\n", "package.json": "{}\n"})
    result = bootstrap(repo, "--profile", "corporate", "--stack", "python")
    assert result.returncode == 0, result.stdout + result.stderr


# ----- the gate and the scripts it wrote ----------------------------------------------------

def test_the_gate_passes_with_tests_and_fails_without(tmp_path):
    tested = project_with_tests(tmp_path / "tested")
    empty = empty_project(tmp_path / "empty")
    for repo in (tested, empty):
        assert bootstrap(repo, "--profile", "home").returncode == 0
    ok = in_repo(tested, "check.py")
    assert ok.returncode == 0 and "GATE_PASS" in ok.stdout, ok.stdout + ok.stderr
    # A gate that runs nothing must not report green.
    none = in_repo(empty, "check.py")
    assert none.returncode == 1 and "GATE_FAIL: tests" in none.stdout, none.stdout


@pytest.fixture
def corporate(tmp_path):
    """The tested sample bootstrapped with the corporate profile, a body file outside it, and
    the bootstrap branch as the base for later changes."""
    repo = project_with_tests(tmp_path / "repo")
    assert bootstrap(repo, "--profile", "corporate").returncode == 0
    body = write(tmp_path, "body.md", GOOD_BODY)
    git(repo, "checkout", "-q", "-b", "change")
    return repo, body


def ready(repo, body):
    return in_repo(repo, "ready.py", "--body", body, "--base", "box-bootstrap")


def test_ready_runs_the_gate_the_tamper_guard_and_the_lint(corporate):
    repo, body = corporate
    write(repo, "calc.py", "def add(a, b):\n    return b + a\n")
    commit(repo, "harmless")
    result = ready(repo, body)
    assert result.returncode == 0, result.stdout + result.stderr
    for line in ("== gate", "GATE_PASS", "== tamper guard", "TAMPER_GUARD_PASS",
                 "== PR-body lint", "PR_BODY_PASS", "READY: merge %s" % head(repo)):
        assert line in result.stdout, line


def test_ready_fails_a_red_gate(corporate):
    repo, body = corporate
    write(repo, "calc.py", "def add(a, b):\n    return a - b\n")
    commit(repo, "break it")
    result = ready(repo, body)
    assert result.returncode == 1
    assert "NOT_READY at %s: gate" % head(repo) in result.stdout


def test_ready_fails_a_bad_description(corporate, tmp_path):
    repo, _ = corporate
    template = (repo / "docs" / "pull_request_template.md").read_text(encoding="utf-8")
    result = ready(repo, write(tmp_path, "unfilled.md", template))
    assert result.returncode == 1
    assert "PR-body lint" in result.stdout.splitlines()[-1]


def test_ready_needs_the_owners_tag_for_a_gate_change(corporate):
    repo, body = corporate
    write(repo, "tests/test_calc.py", "import pytest\nfrom calc import add\n\n\n"
                                      "@pytest.mark.skip\ndef test_add():\n"
                                      "    assert add(2, 2) == 4\n")
    write(repo, "tests/test_more.py", "def test_more():\n    assert True\n")
    commit(repo, "skip a test")
    result = ready(repo, body)
    assert result.returncode == 1
    assert "adds a skip, xfail or retry at tests/test_calc.py:5" in result.stdout
    assert result.stdout.splitlines()[-1].endswith(": tamper guard")
    git(repo, "tag", "gate-change-approved/%s" % head(repo))
    approved = ready(repo, body)
    assert approved.returncode == 0, approved.stdout
    assert "approved by the owner" in approved.stdout
    # A tag naming an older commit does not approve the new head.
    write(repo, "tests/test_more.py", "def test_more():\n    assert 1\n")
    commit(repo, "more")
    assert ready(repo, body).returncode == 1


def test_ready_refuses_changes_outside_the_head_commit(corporate):
    repo, body = corporate
    write(repo, "calc.py", "def add(a, b):\n    return 0\n")
    result = ready(repo, body)
    assert result.returncode == 1
    assert "not in the head commit" in result.stdout


@pytest.mark.parametrize("change, flagged", [
    (lambda r: git(r, "rm", "-q", "tests/test_calc.py"), "deletes test file tests/test_calc.py"),
    (lambda r: git(r, "mv", "tests/test_calc.py", "calc_check.py"),
     "deletes test file tests/test_calc.py"),
    (lambda r: write(r, "tests/test_calc.py", "from calc import add\n"),
     "removes test test_add from tests/test_calc.py"),
    (lambda r: write(r, "tests/conftest.py", "def pytest_collection_modifyitems(items):\n"
                                             "    import pytest\n"
                                             "    items[:] = [pytest.mark.xfail(i) for i in "
                                             "items]\n"),
     "adds a skip, xfail or retry at tests/conftest.py:3"),
    (lambda r: write(r, "pyproject.toml", '[project]\nname = "calc"\nversion = "0.1.0"\n\n'
                                          '[tool.coverage.report]\nfail_under = 10\n'),
     "edits gate config pyproject.toml"),
    (lambda r: write(r, "scripts/check.py", "print('GATE_PASS')\n"),
     "edits gate config scripts/check.py"),
    (lambda r: write(r, ".github/workflows/x.yml", "on: push\n"),
     "edits gate config .github/workflows/x.yml"),
], ids=["delete", "move-out", "remove-test", "xfail", "coverage", "gate-script", "workflow"])
def test_tamper_guard_flags_gate_weakening(corporate, change, flagged):
    repo, _ = corporate
    change(repo)
    commit(repo, "weaken")
    result = in_repo(repo, "tamper_guard.py", "--base", "box-bootstrap")
    assert result.returncode == 1, result.stdout + result.stderr
    assert flagged in result.stdout
    approved = in_repo(repo, "tamper_guard.py", "--base", "box-bootstrap", "--approved")
    assert approved.returncode == 0


@pytest.mark.parametrize("change", [
    lambda r: write(r, "calc.py", "def add(a, b):\n    return a + b  # same\n"),
    lambda r: write(r, "tests/test_extra.py", "def test_extra():\n    assert True\n"),
    lambda r: git(r, "mv", "tests/test_calc.py", "tests/test_adding.py"),
    lambda r: write(r, "pyproject.toml", '[project]\nname = "calc"\nversion = "0.2.0"\n'),
], ids=["product", "new-test", "rename-in-tests", "pyproject-version"])
def test_tamper_guard_passes_ordinary_changes(corporate, change):
    repo, _ = corporate
    change(repo)
    commit(repo, "ordinary")
    result = in_repo(repo, "tamper_guard.py", "--base", "box-bootstrap")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TAMPER_GUARD_PASS: no gate change" in result.stdout


def test_tamper_guard_reports_a_bad_ref(corporate):
    repo, _ = corporate
    assert in_repo(repo, "tamper_guard.py", "--base", "no-such-branch").returncode == 3


@pytest.mark.parametrize("edit, problem", [
    (lambda b: b, None),
    (lambda b: b.replace("## Proof", "## Evidence"), "no `## Proof` section"),
    (lambda b: b.replace("| the thing works | `python scripts/check.py` | GATE_PASS, 1 passed |\n",
                         ""), "has no table"),
    (lambda b: b.replace("GATE_PASS, 1 passed", ""), "proof row has an empty cell"),
    (lambda b: b.replace("Nothing on Windows.", ""), "`### Not verified` is empty"),
    (lambda b: b.replace("### Gate changes\n\nnone\n", ""), "no `### Gate changes` section"),
    (lambda b: b.replace("Closes #7", "Closes the loop"), "no closing reference"),
    (lambda b: b.replace("the thing works", "<criterion>"), "placeholder left in: <criterion>"),
    (lambda b: b.replace("Closes #7", "Fixes PROJ-12"), None),
    (lambda b: b.replace("Nothing on Windows.", "<!-- say what -->"), "is empty"),
    # The closing line right after it is not part of the section's content.
    (lambda b: b.replace("### Gate changes\n\nnone\n", "### Gate changes\n\n"),
     "`### Gate changes` is empty"),
    (lambda b: b.replace("Nothing on Windows.", "Fixes #7"), "`### Not verified` is empty"),
], ids=["good", "no-proof", "no-rows", "empty-cell", "empty-not-verified", "no-gate-changes",
        "no-closing", "placeholder", "issue-key", "comment-only", "empty-gate-changes",
        "closing-only-not-verified"])
def test_pr_body_lint(tmp_path, edit, problem):
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = write(tmp_path, "body.md", edit(GOOD_BODY))
    result = run([sys.executable, lint, body])
    if problem is None:
        assert result.returncode == 0, result.stdout
    else:
        assert result.returncode == 1 and problem in result.stdout, result.stdout
    piped = subprocess.run([sys.executable, str(lint), "-"], input=edit(GOOD_BODY),
                           capture_output=True, text=True)
    assert piped.returncode == result.returncode
    assert run([sys.executable, lint, tmp_path / "missing.md"]).returncode == 2


FENCED = ["```sh\n# run the check\n## twice\n```", "~~~\n# a\n```\n# b\n~~~",
          "````\n```\n# a\n```\n# b\n````", "1. ```sh\n# a\n   ```", "> ```\n# a\n> ```",
          "```\n### Gate changes\n```"]


@pytest.mark.parametrize("heading", ["## Proof", "### Not verified", "### Gate changes"])
@pytest.mark.parametrize("block", FENCED)
def test_pr_body_lint_a_hash_line_in_a_fence_ends_no_section(tmp_path, block, heading):
    """Issue #75. The section's own content comes after the block, and an empty one still fails."""
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = GOOD_BODY.replace(heading + "\n", "%s\n\n%s\n" % (heading, block))
    assert body != GOOD_BODY
    result = run([sys.executable, lint, write(tmp_path, "body.md", body)])
    assert result.returncode == 0, result.stdout


def lint_text(tmp_path, text):
    result = run([sys.executable, TEMPLATES / "scripts" / "pr_body_lint.py",
                  write(tmp_path, "body.md", text)])
    return result.returncode, result.stdout


GENERICS = ["```java\nList<String> a;\n```", "~~~\nMap<Key, Value>\n~~~",
            "- run:\n\n  ```\n  List<String> a;\n  ```", "1. ```\n   <what>\n   ```",
            "> ```\n> List<String> a;\n> ```"]


@pytest.mark.parametrize("heading", ["## Proof", "### Not verified", "### Gate changes"])
@pytest.mark.parametrize("block", GENERICS)
def test_pr_body_lint_reads_no_placeholder_in_a_fence(tmp_path, block, heading):
    body = GOOD_BODY.replace(heading + "\n", "%s\n\n%s\n" % (heading, block))
    assert body != GOOD_BODY
    assert lint_text(tmp_path, body) == (0, "PR_BODY_PASS\n")


@pytest.mark.parametrize("block", GENERICS)
def test_pr_body_lint_still_reports_a_placeholder_after_a_fence(tmp_path, block):
    body = GOOD_BODY.replace("Nothing on Windows.", block + "\n\n<say what>")
    code, out = lint_text(tmp_path, body)
    assert code == 1 and out.count("placeholder left in") == 1 and "in: <say what>" in out, out


@pytest.mark.parametrize("before,after", [
    ("- run:\n\n  ```\n", "\n  ```"), ("1. ```\n", "\n   ```"), ("> ```\n", "\n> ```"),
    ("```\n", "\n```")])
def test_pr_body_lint_takes_no_proof_from_a_fence(tmp_path, before, after):
    start, end = GOOD_BODY.index("|"), GOOD_BODY.rindex("|") + 1
    code, out = lint_text(tmp_path, GOOD_BODY[:start] + before + GOOD_BODY[start:end] + after
                          + GOOD_BODY[end:])
    assert code == 1 and "`## Proof` has no table" in out, out


@pytest.mark.parametrize("closing,passes", [
    ("Closes <br>", False), ("Closes #<b>7</b>", False), ("Closes <a href='x'>it</a>", False),
    ("Closes <mailto:ci@example.com>", False), ("Closes <https://example.com/issues/7>", True),
    # What follows the reference changes nothing: the host has read it by then.
    ("Closes #7<br>and more", True), ("Closes #7\n\nFixes <b>rounding</b>", True)])
def test_pr_body_lint_takes_no_tag_for_a_closing_reference(tmp_path, closing, passes):
    assert GOOD_BODY.count("Closes #7") == 1
    code, out = lint_text(tmp_path, GOOD_BODY.replace("Closes #7", closing))
    assert code == (0 if passes else 1) and ("no closing reference" in out) == (not passes), out


# (text, whether the host reads "Closes #7" in it as a reference) for issue #119. test_orchestrate.py
# reads the same list with handoff_check.py.
CLOSING_IN_TEXT = [
    ("```\nCloses #7\n```", False), ("~~~text\nCloses #7\n~~~", False),
    ("````\n```\nCloses #7\n````", False), ("```\nCloses #7", False),
    ("  ```\nCloses #7\n  ```", False), ("- a\n\n  ```\n  Closes #7\n  ```", False),
    ("1. ```\n   Closes #7\n   ```", False), ("> ```\n> Closes #7\n> ```", False),
    ("Like this:\n\n    Closes #7", False), ("Like this:\n\n\tCloses #7", False),
    ("Like this:\n\n    a\n\n    Closes #7", False), ("### Heading\n    Closes #7", False),
    ("Closes #7", True), ("  Closes #7", True), ("a\n    Closes #7", True),
    ("```\nCloses #7\n```\n\nCloses #7", True), ("```\nCloses #8\n```\nCloses #7", True),
    ("```a`b\nCloses #7", True), ("> ```\n> a\n\nCloses #7", True),
    ("- ```\n  a\n\nCloses #7", True), ("- a\n\n    Closes #7", True),
    ("1. a\n   - b\n\n     Closes #7", True), ("- a\n\nb\n\n    c\n\nCloses #7", True)]


@pytest.mark.parametrize("text,counts", CLOSING_IN_TEXT)
def test_pr_body_lint_takes_no_closing_reference_from_code(tmp_path, text, counts):
    code, out = lint_text(tmp_path, GOOD_BODY.replace("Closes #7", text))
    assert (code, "no closing reference" in out) == ((0, False) if counts else (1, True)), out


def test_pr_body_lint_a_heading_in_a_fence_starts_no_section(tmp_path):
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = GOOD_BODY.replace("### Gate changes\n\nnone\n",
                             "```\n### Gate changes\n\nnone\n```\n")
    assert body != GOOD_BODY
    result = run([sys.executable, lint, write(tmp_path, "body.md", body)])
    assert result.returncode == 1 and "no `### Gate changes` section" in result.stdout


def lint_evidence(tmp_path, evidence, text=None):
    """Lint the good body with this evidence cell; (exit code, output)."""
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = (text or GOOD_BODY).replace("GATE_PASS, 1 passed", evidence)
    assert evidence in body
    result = run([sys.executable, lint, write(tmp_path, "body.md", body)])
    return result.returncode, result.stdout


MARKDOWN = ["<https://ci.example.com/runs/1>", "see<br>log", "see<br/>log", "see<br />log",
            "`Optional<int>`", "``a ` <b c>``", "<mailto:ci@example.com>", "<kbd>Enter</kbd>",
            "<details><summary>log</summary>ok</details>", "H<sub>2</sub>O",
            '<img width="40" src="https://ci.example.com/a.png">', "<a href='x'>run</a>",
            "CI run <https://ci.example.com/runs/1><br>`dict<str, int>`"]


@pytest.mark.parametrize("evidence", MARKDOWN)
@pytest.mark.parametrize("where", ["evidence", "Not verified", "Gate changes"])
def test_pr_body_lint_accepts_ordinary_markdown(tmp_path, evidence, where):
    text = {"evidence": None, "Not verified": GOOD_BODY.replace("Nothing on Windows.", evidence),
            "Gate changes": GOOD_BODY.replace("\nnone\n", "\n%s\n" % evidence)}[where]
    code, out = lint_evidence(tmp_path, evidence if text is None else "GATE_PASS, 1 passed", text)
    assert code == 0, out


def template_placeholders():
    """Every placeholder the shipped template holds, read from the file."""
    text = (TEMPLATES / "pull_request_template.md").read_text(encoding="utf-8")
    return sorted(set(re.findall(r"<(?!!--)[^<>\n]+>", re.sub(r"<!--.*?-->", "", text,
                                                              flags=re.S))))


def test_the_template_holds_the_placeholders_these_tests_know():
    assert template_placeholders() == [
        "<command you ran, or what you observed>", "<criterion>", "<issue>",
        "<output, link or file>"]


@pytest.mark.parametrize("left", template_placeholders() + [
    "<a link to the run>", "<link>", "<summary of the run>", "<code you ran>", "<sub task>",
    "<see: the run>", "<TODO: say>", "<link:url>", "<result=?>", "<details open>"])
def test_pr_body_lint_still_reports_a_placeholder(tmp_path, left):
    """The class of bug: the lint cannot tell markup from a prompt. A prompt is reported alone,
    beside markup, and beside a code span."""
    for evidence in (left, "<br>%s `x<int>`" % left, "<https://ci.example.com/1> " + left):
        code, out = lint_evidence(tmp_path, evidence)
        assert code == 1 and "template placeholder left in: %s" % left in out, (evidence, out)


def test_pr_body_lint_reports_the_closing_placeholder(tmp_path):
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = write(tmp_path, "body.md", GOOD_BODY.replace("Closes #7", "Closes #<issue>"))
    result = run([sys.executable, lint, body])
    assert result.returncode == 1
    assert "template placeholder left in: <issue>" in result.stdout


def test_pr_body_lint_an_unclosed_backtick_hides_nothing(tmp_path):
    """Backticks in two different cells or lines are not one code span."""
    text = GOOD_BODY.replace("the thing works", "it `works").replace(
        "`python scripts/check.py`", "<command you ran, or what you observed>").replace(
        "GATE_PASS, 1 passed", "a ` b")
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    result = run([sys.executable, lint, write(tmp_path, "body.md", text)])
    assert result.returncode == 1 and "<command you ran" in result.stdout


@pytest.mark.parametrize("gate_changes, passes", [("", False), ("none", True)],
                         ids=["empty-gate-changes", "none"])
def test_pr_body_lint_on_the_filled_in_template(tmp_path, gate_changes, passes):
    """The real template, filled in except (or including) `### Gate changes`."""
    lint = TEMPLATES / "scripts" / "pr_body_lint.py"
    body = (TEMPLATES / "pull_request_template.md").read_text(encoding="utf-8")
    body = body.replace("Closes #<issue>", "Closes #7").replace(
        "| <criterion> | <command you ran, or what you observed> | <output, link or file> |",
        "| it works | `python scripts/check.py` | GATE_PASS |")
    body = re.sub(r"(### Not verified\n\n<!--.*?-->\n)", r"\1\nNothing on Windows.\n", body,
                  flags=re.S)
    body = re.sub(r"(### Gate changes\n\n<!--.*?-->\n)", r"\1\n%s\n" % gate_changes, body,
                  flags=re.S)
    result = run([sys.executable, lint, write(tmp_path, "body.md", body)])
    if passes:
        assert result.returncode == 0, result.stdout
    else:
        assert result.returncode == 1, result.stdout
        assert "`### Gate changes` is empty" in result.stdout


# ----- existing repos, the loop's verdict, and errors ---------------------------------------

def test_existing_files_are_kept_and_agents_md_gains_a_proof_section(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    write(repo, "docs/architecture.md", "# Our architecture\n")
    commit(repo, "docs")
    assert bootstrap(repo, "--profile", "home").returncode == 0
    assert (repo / "docs/architecture.md").read_text(encoding="utf-8") == "# Our architecture\n"
    agents = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith("# AGENTS.md\n\n## Layout\n\ncalc.py holds it all.\n\n")
    assert "## Proving a change" in agents and "python scripts/check.py" in agents


def test_an_ignored_target_leaves_the_item_missing(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    write(repo, ".gitignore", "docs/\n")
    commit(repo, "ignore docs")
    main_before = head(repo, "main")
    result = bootstrap(repo, "--profile", "corporate")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "BOOTSTRAP_INCOMPLETE: docs, instance, pr_template" in result.stdout
    assert "is ignored by git" in result.stdout
    assert head(repo, "main") == main_before
    assert len(re.findall(r"^Round \d", result.stdout, re.M)) <= 3


def test_an_existing_file_the_collectors_do_not_accept_is_reported(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    write(repo, ".github/pull_request_template.md", "## Summary\n")
    commit(repo, "own template")
    result = bootstrap(repo, "--profile", "home")
    assert result.returncode == 1
    assert "MISSING: its files exist (.github/pull_request_template.md)" in result.stdout
    assert "BOOTSTRAP_INCOMPLETE: pr_template" in result.stdout


def symlink(target, at):
    try:
        os.symlink(str(target), str(at), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create a symlink here")


def worktree_state(repo):
    """Everything git sees in the checkout: the branch, its commit, and every change, untracked
    and ignored files included."""
    return (git(repo, "symbolic-ref", "--short", "HEAD"), head(repo),
            git(repo, "status", "--porcelain", "--untracked-files=all", "--ignored"))


@pytest.mark.parametrize("folder, profile, tracked, target", [
    ("docs", "corporate", True, "outside"),
    ("scripts", "home", False, "outside"),
    ("docs", "home", True, "inside"),
], ids=["tracked-docs-out", "untracked-scripts-out", "tracked-docs-in-repo"])
def test_a_linked_folder_is_refused_before_anything_is_written(tmp_path, folder, profile,
                                                                tracked, target):
    repo = project_with_tests(tmp_path / "r")
    there = tmp_path / "outside" if target == "outside" else repo / "real"
    there.mkdir()
    write(there, "keep.txt", "x\n")
    symlink(there, repo / folder)
    if tracked:
        commit(repo, "link %s" % folder)
    git(repo, "checkout", "-q", "-b", "box-bootstrap")
    before = worktree_state(repo)
    # Creating and then deleting a file there would still change the folder's mtime.
    there_mtime = there.stat().st_mtime_ns
    result = bootstrap(repo, "--profile", profile)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "refusing to write" in result.stderr and "Nothing was written" in result.stderr
    assert "%s/" % folder in result.stderr and "is a link" in result.stderr, result.stderr
    assert sorted(p.name for p in there.iterdir()) == ["keep.txt"]
    assert there.stat().st_mtime_ns == there_mtime
    assert worktree_state(repo) == before
    # Once the link is gone, a run builds everything.
    (repo / folder).unlink() if not tracked else git(repo, "rm", "-q", folder)
    if tracked:
        git(repo, "commit", "-q", "-m", "unlink")
    assert bootstrap(repo, "--profile", profile).returncode == 0


def test_a_failed_commit_leaves_nothing_behind(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    hook = write(repo, ".git/hooks/pre-commit", "#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    git(repo, "checkout", "-q", "-b", "box-bootstrap")
    before = worktree_state(repo)
    result = bootstrap(repo, "--profile", "home")
    assert result.returncode == 3, result.stdout + result.stderr
    assert worktree_state(repo) == before
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == \
        "# AGENTS.md\n\n## Layout\n\ncalc.py holds it all.\n"


@pytest.mark.parametrize("ignored", [True, False], ids=["ignored", "untracked"])
def test_an_agents_md_git_does_not_track_is_left_alone(tmp_path, ignored):
    repo = empty_project(tmp_path / "r")
    if ignored:
        write(repo, ".gitignore", "AGENTS.md\n")
        commit(repo, "ignore AGENTS.md")
    private = "# My notes\n\nPRIVATE_CANARY\n"
    write(repo, "AGENTS.md", private)
    result = bootstrap(repo, "--profile", "home")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "AGENTS.md is untracked or ignored; bootstrap does not commit it" in result.stdout
    assert "BOOTSTRAP_INCOMPLETE: agents_proof" in result.stdout
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == private
    assert "AGENTS.md" not in collect.tracked_files(repo)
    assert "PRIVATE_CANARY" not in git(repo, "log", "-p", "box-bootstrap")
    assert git(repo, "status", "--porcelain", "--untracked-files=no").strip() == ""
    # The other items were built and committed.
    assert (repo / "scripts" / "check.py").is_file()
    assert "scripts/check.py" in collect.tracked_files(repo)


def refs(repo):
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)")


def test_a_callers_git_common_dir_does_not_redirect_the_commits(tmp_path):
    """The caller's GIT_COMMON_DIR points at another repository. Bootstrap's git runs without
    it (issue #36: box/lib's git environment), so the rounds commit to REPO's own branch and the
    other repository is untouched."""
    repo = project_with_tests(tmp_path / "r")
    other = empty_project(tmp_path / "other")
    other_before = refs(other)
    env = dict(os.environ, GIT_COMMON_DIR=str(other / ".git"),
               GIT_OBJECT_DIRECTORY=str(other / ".git" / "objects"))
    result = bootstrap(repo, "--profile", "home", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert git(repo, "log", "--format=%s", "main..box-bootstrap").startswith(
        "box-bootstrap round"), refs(repo)
    assert refs(other) == other_before


def test_a_callers_commit_identity_still_signs_the_commits(tmp_path):
    """Bootstrap writes, so its git keeps the caller's author and committer variables, the
    keep-list box/lib's git_env takes: dropping them would change who a commit is attributed
    to."""
    repo = project_with_tests(tmp_path / "r")
    env = dict(os.environ, GIT_AUTHOR_NAME="Owner Name", GIT_AUTHOR_EMAIL="owner@example.com",
               GIT_COMMITTER_NAME="Box Worker", GIT_COMMITTER_EMAIL="worker@example.com",
               GIT_AUTHOR_DATE="2026-01-02T03:04:05Z", GIT_COMMITTER_DATE="2026-01-02T03:04:06Z")
    result = bootstrap(repo, "--profile", "home", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    who = git(repo, "log", "--format=%an <%ae> %aI|%cn <%ce> %cI", "main..box-bootstrap")
    lines = set(who.splitlines())
    assert lines == {"Owner Name <owner@example.com> 2026-01-02T03:04:05Z|"
                     "Box Worker <worker@example.com> 2026-01-02T03:04:06Z"}, who


def test_the_gate_workflow_gives_each_default_branch_push_its_own_group(tmp_path):
    """GitHub cancels a pending run when a newer one joins its concurrency group, whatever
    cancel-in-progress says, so pushes to the default branch must not share a group."""
    repo = empty_project(tmp_path / "r")
    assert bootstrap(repo, "--profile", "home").returncode == 0
    text = (repo / ".github" / "workflows" / "gate.yml").read_text(encoding="utf-8")
    group = re.search(r"^  group: (.+)$", text, re.M).group(1)
    assert "github.sha" in group and "github.event.pull_request.number" in group, group
    assert re.search(r"github\.event_name == 'pull_request' &&\s*"
                     r"[^|]*github\.event\.pull_request\.number[^|]*\|\|\s*github\.sha", group)
    assert re.search(r"^  cancel-in-progress: \$\{\{ github\.event_name == 'pull_request' \}\}$",
                     text, re.M)


@pytest.mark.parametrize("setup, args, code", [
    (lambda r: write(r, "calc.py", "changed\n"), ["--profile", "home"], 3),
    (lambda r: None, ["--profile", "home", "--rounds", "4"], 2),
    (lambda r: None, ["--profile", "home", "--rounds", "0"], 2),
    (lambda r: None, ["--profile", "home", "--branch", "main"], 2),
    (lambda r: None, ["--profile", "home", "--base", "nope"], 2),
    (lambda r: None, ["--profile", "elsewhere-profile"], 2),
    (lambda r: write(r, ".box-profile", "home\n"), ["--profile", "corporate"], 2),
    (lambda r: write(r, ".box-profile", "laptop\n"), [], 2),
], ids=["dirty", "rounds-high", "rounds-low", "branch-is-base", "no-base", "unknown-profile",
        "profile-conflict", "invalid-box-profile"])
def test_usage_and_git_errors(tmp_path, setup, args, code):
    repo = project_with_tests(tmp_path / "r")
    setup(repo)
    if (repo / ".box-profile").exists():
        commit(repo, "profile")
    result = bootstrap(repo, *args)
    assert result.returncode == code, result.stdout + result.stderr


def test_a_repo_without_commits_is_a_git_error(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    write(repo, "app.py", "x = 1\n")
    assert bootstrap(repo, "--profile", "home", "--stack", "python").returncode == 3


def test_not_a_checkout_top_is_a_usage_error(tmp_path):
    repo = project_with_tests(tmp_path / "r")
    assert bootstrap(repo / "tests", "--profile", "home").returncode == 2
    assert bootstrap(tmp_path / "missing", "--profile", "home").returncode == 2


def test_elsewhere_prints_the_host_side_setting():
    """A mechanism set to `elsewhere` gets the host-neutral variant plus an owner step."""
    sys.path.insert(0, str(BOOTSTRAP.parent))
    import bootstrap as bs
    profile = bs.profiles.load_profile("corporate")
    profile["mechanisms"]["required_checks"] = "elsewhere"
    profile["mechanisms"]["tamper_guard_lint"] = "elsewhere"
    items, pr_template = bs.plan(profile)
    assert pr_template == "docs/pull_request_template.md"
    assert "scripts/ready.py" in dict((i[0], i[3]) for i in items)["gate"]
    steps = "\n".join(bs.owner_steps(profile, "main"))
    assert "In the host, run `python scripts/check.py` in a pipeline" in steps
    assert "In the host, add required pipeline jobs" in steps


# ----- templates and docs -------------------------------------------------------------------

def test_docs_templates_are_agent_readys():
    """Bootstrap ships agent-ready's five docs templates as copies, since each skill folder is
    used alone; the copies stay byte-identical, so an edit to one copy fails here (issue #36)."""
    for name in [d.split("/")[1] for d in DOCS]:
        assert (TEMPLATES / "docs" / name).read_bytes() == \
            (AGENT_READY / "docs" / name).read_bytes(), name


def test_agents_template_keeps_agent_readys_sections():
    ours = re.findall(r"^## .+$", (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8"), re.M)
    theirs = re.findall(r"^## .+$", (AGENT_READY / "AGENTS.md").read_text(encoding="utf-8"),
                        re.M)
    assert [h for h in theirs if h not in ours] == []


def test_every_template_is_used_and_every_script_states_its_exit_codes():
    import ast
    text = BOOTSTRAP.read_text(encoding="utf-8")
    for path in sorted(TEMPLATES.rglob("*")):
        if path.is_file():
            rel = path.relative_to(TEMPLATES).as_posix()
            assert '"%s"' % rel in text or rel.endswith("merge-gate.md") or \
                rel.endswith("pr-checks.md") or rel == "proving.md", "unused template " + rel
    for path in [BOOTSTRAP] + sorted(TEMPLATES.rglob("*.py")):
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
        assert doc and re.search(r"exit codes", doc, re.I), path


def test_readme_and_skill_point_at_box_bootstrap():
    readme = (ROOT / "box" / "README.md").read_text(encoding="utf-8")
    assert "](skills/box-bootstrap/SKILL.md)" in readme
    layout = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "skills/box-bootstrap/" in layout
    skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert re.match(r"---\nname: box-bootstrap\ndescription: \S", skill)
    for needed in ("bug-hunt", "deploy signals", "at most 3 rounds",
                   "python -B scripts/bootstrap.py"):
        assert needed in skill, needed


# ----- appending to an AGENTS.md of any encoding and line ending (issue #59) ------------------

def with_agents(root, data):
    """project_with_tests with the bytes `data` committed as its AGENTS.md."""
    repo = project_with_tests(root)
    (repo / "AGENTS.md").write_bytes(data)
    commit(repo, "agents")
    return repo


@pytest.mark.parametrize("data", [b"# Agents\n\nCaf\xe9 rule.\n", "# Agents\n".encode("utf-16"),
                                  b"# Agents\r\n\r\nCut short \xe2\x82"],
                         ids=["latin-1", "utf-16", "truncated"])
def test_an_agents_md_that_is_not_utf8_stops_the_round(tmp_path, data):
    repo = with_agents(tmp_path / "r", data)
    before = head(repo)
    result = bootstrap(repo, "--profile", "home", "--rounds", "1")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "AGENTS.md is not UTF-8" in result.stderr and "by hand" in result.stderr
    assert "Traceback" not in result.stderr and len(result.stderr.splitlines()) == 1
    assert (repo / "AGENTS.md").read_bytes() == data
    assert worktree_state(repo) == ("box-bootstrap\n", before, "")


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("end", [0, 1, 2], ids=["no-newline", "newline", "blank-line"])
def test_the_proof_section_is_appended_in_the_files_own_line_endings(tmp_path, eol, end):
    """The old bytes stay a prefix, and every byte added uses the file's line ending. One blank
    line separates the section, however the file ended."""
    lines = [b"# Agents", b"", "Caf\u00e9 rule one.".encode("utf-8"), b"Rule two."]
    old = eol.join(lines) + eol * end
    repo = with_agents(tmp_path / "r", old)
    result = bootstrap(repo, "--profile", "home", "--rounds", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    new = (repo / "AGENTS.md").read_bytes()
    assert new.startswith(old)
    added = new[len(old):]
    assert added.startswith(eol * (2 - end) + b"## Proving a change" + eol), added[:60]
    assert added.endswith(eol)
    assert added.count(b"\n") == added.count(eol) and added.count(b"\r") == added.count(b"\r\n")
    assert (b"\r" in added) == (eol == b"\r\n")
    assert git(repo, "show", "HEAD:AGENTS.md") and head(repo, "HEAD~1") == head(repo, "main")
    if end:  # else git counts the last line, which had no newline, as changed
        numstat = git(repo, "diff", "--numstat", "HEAD~1", "HEAD", "--", "AGENTS.md").split()
        assert numstat[1] == "0" and int(numstat[0]) > 3


@pytest.mark.parametrize("old, eol", [(b"# A\r\n\r\nOne.\r\nTwo.\n", b"\r\n"),
                                      (b"# A\n\nOne.\nTwo.\r\n", b"\n")], ids=["crlf", "lf"])
def test_a_file_with_both_line_endings_keeps_them_and_gets_the_common_one(tmp_path, old, eol):
    repo = with_agents(tmp_path / "r", old)
    result = bootstrap(repo, "--profile", "home", "--rounds", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    new = (repo / "AGENTS.md").read_bytes()
    assert new.startswith(old + eol + b"## Proving a change" + eol)
    assert (b"\r" in new[len(old):]) == (eol == b"\r\n")


# ----- a failed round names what it could not put back (issue #102) ---------------------------

sys.path.insert(0, str(BOOTSTRAP.parent))
import bootstrap as bootstrap_script  # noqa: E402

FAILED_ROUND = "; the round's files were removed again"


def failing_round(repo, monkeypatch, capsys, writes=(), restores=(), removes=()):
    """bootstrap's exit code and stderr when writing the files named in `writes` stops half way,
    putting back those in `restores` stops half way too, and removing those in `removes` (or
    every file, if None) is refused. With no `writes`, `git commit` is what fails."""
    real_write, real_unlink, seen = Path.write_bytes, Path.unlink, []

    def rel(path):
        return path.relative_to(repo.resolve()).as_posix() if repo.resolve() in path.parents else ""

    def write_bytes(self, data):
        name = rel(self)
        seen.append(name)
        if name in (writes if seen.count(name) == 1 else restores):
            real_write(self, data[:5])
            raise OSError(28, "No space left on device")
        return real_write(self, data)

    def unlink(self, *args, **kw):
        if rel(self) and (removes is None or rel(self) in removes):
            raise PermissionError(13, "Permission denied")
        return real_unlink(self, *args, **kw)
    if not writes:
        write(repo, ".git/hooks/pre-commit", "#!/bin/sh\nexit 1\n").chmod(0o755)
    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", write_bytes)
        m.setattr(Path, "unlink", unlink)
        code = bootstrap_script.main([str(repo), "--profile", "home"])
    return code, capsys.readouterr().err


def printed_commands(err):
    return [shlex.split(c) for c in re.findall(r"`(git [^`]+)`", err)]


def on_branch(root):
    repo = project_with_tests(root)
    git(repo, "checkout", "-q", "-b", "box-bootstrap")
    return repo, worktree_state(repo)


def test_an_agents_md_that_could_not_be_put_back_is_named(tmp_path, monkeypatch, capsys):
    repo, before = on_branch(tmp_path / "r")
    code, err = failing_round(repo, monkeypatch, capsys, ["AGENTS.md"], ["AGENTS.md"])
    assert (repo / "AGENTS.md").read_bytes() == b"# AGE"  # cut short, as the message must say
    assert code == 3 and len(err.splitlines()) == 1
    assert "No space left on device" in err and FAILED_ROUND not in err
    assert "AGENTS.md may be incomplete" in err
    assert printed_commands(err) == [["git", "checkout", "HEAD", "--", "AGENTS.md"]]
    git(repo, *printed_commands(err)[0][1:])
    assert worktree_state(repo) == before


def test_every_file_a_failed_round_leaves_behind_is_named(tmp_path, monkeypatch, capsys):
    """The class: whatever the round could not restore or remove, and nothing else, is named with
    a command that works. The commit fails, so every file of the round has been written."""
    repo, before = on_branch(tmp_path / "r")
    code, err = failing_round(repo, monkeypatch, capsys, restores=["AGENTS.md"], removes=None)
    assert code == 3 and "git commit" in err
    left = {line[3:] for line in git(repo, "status", "--porcelain",
                                     "--untracked-files=all").splitlines()}
    assert {"AGENTS.md", ".box-profile", "scripts/check.py"} < left
    commands = printed_commands(err)
    assert sorted(c[-1] for c in commands) == sorted(left)
    for command in commands:
        git(repo, *command[1:])
    assert worktree_state(repo) == before


def test_only_the_file_that_stayed_is_named(tmp_path, monkeypatch, capsys):
    repo, before = on_branch(tmp_path / "r")
    code, err = failing_round(repo, monkeypatch, capsys, removes=["scripts/check.py"])
    assert code == 3 and "scripts/check.py could not be removed" in err
    assert printed_commands(err) == [["git", "clean", "-f", "--", "scripts/check.py"]]
    git(repo, *printed_commands(err)[0][1:])
    assert worktree_state(repo) == before


def test_files_that_could_not_be_unstaged_are_told_too(tmp_path, monkeypatch, capsys):
    """`git reset` writes the index, so a full disk stops it as well."""
    repo, before = on_branch(tmp_path / "r")
    real = bootstrap_script.git

    def no_reset(repo, *args, **kw):
        return None if args[0] == "reset" else real(repo, *args, **kw)
    monkeypatch.setattr(bootstrap_script, "git", no_reset)
    code, err = failing_round(repo, monkeypatch, capsys, removes=["scripts/check.py"])
    assert code == 3 and "still staged" in err
    commands = printed_commands(err)
    assert commands == [["git", "reset", "-q"], ["git", "clean", "-f", "--", "scripts/check.py"]]
    for command in commands:  # in the order printed: clean does not remove a staged file
        git(repo, *command[1:])
    assert worktree_state(repo) == before


@pytest.mark.parametrize("writes", [["AGENTS.md"], ["scripts/check.py"], []],
                         ids=["agents", "new-file", "commit"])
def test_a_round_put_back_whole_says_what_it_said_before(tmp_path, monkeypatch, capsys, writes):
    repo, before = on_branch(tmp_path / "r")
    code, err = failing_round(repo, monkeypatch, capsys, writes)
    assert code == 3 and err.endswith(FAILED_ROUND + "\n") and printed_commands(err) == []
    assert worktree_state(repo) == before


def test_an_untouched_file_whose_restore_is_refused_is_not_named(tmp_path, monkeypatch, capsys):
    """Both opens refused, as for a read-only file: it still holds its old bytes."""
    repo, before = on_branch(tmp_path / "r")
    real = Path.write_bytes

    def refuse(self, data):
        if self.name == "AGENTS.md":
            raise PermissionError(13, "Permission denied")
        return real(self, data)
    monkeypatch.setattr(Path, "write_bytes", refuse)
    code = bootstrap_script.main([str(repo), "--profile", "home"])
    err = capsys.readouterr().err
    assert code == 3 and err.endswith(FAILED_ROUND + "\n") and printed_commands(err) == []
    assert worktree_state(repo) == before


def test_deep_json_from_the_collector_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap_script, "COLLECT",
                        write(tmp_path, "deep.py", "print('[' * 200000)\n"))
    with pytest.raises(bootstrap_script.Failure, match="collect.py failed") as failure:
        bootstrap_script.evidence(tmp_path)
    assert failure.value.code == 3
