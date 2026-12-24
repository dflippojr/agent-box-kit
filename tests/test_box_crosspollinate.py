"""Tests for the box-crosspollinate skill (box/skills/box-crosspollinate). Its input is three
synthetic score cards for invented repos (tests/fixtures/box_crosspollinate): a tie on G, P n/a on
two cards, and one card 46 days older than the newest. Filing runs box-audit's file_issues.py
against an issue folder and a stand-in gh, as box-audit's own tests do."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from test_box_audit import fake_gh

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "box" / "skills" / "box-crosspollinate"
COMPARE = SKILL / "scripts" / "compare.py"
AUDIT_SCRIPTS = ROOT / "box" / "skills" / "box-audit" / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "box_crosspollinate"
ALPHA = FIXTURES / "box-audit-repo-alpha-2026-11-01.md"
BETA = FIXTURES / "box-audit-repo-beta-2026-11-05.md"
GAMMA = FIXTURES / "box-audit-repo-gamma-2026-09-20.md"
CARDS = [ALPHA, BETA, GAMMA]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(AUDIT_SCRIPTS))
sys.path.insert(0, str(ROOT / "box" / "skills" / "queue-fill" / "scripts"))

import compare  # noqa: E402
import issue_lint  # noqa: E402
import scorecard  # noqa: E402  box/lib, on sys.path once compare is imported


def run(path, *args, cwd=None, env=None):
    return subprocess.run([sys.executable, "-B", str(path)] + [str(a) for a in args],
                          cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def compare_run(*args):
    return run(COMPARE, *args)


def titles(text):
    return re.findall(r"^#### (.+)$", text, re.M)


def with_mark(text, dim, mark):
    """The card `text` with `dim` re-marked n/a (`–`), its score row and Proven recomputed."""
    assert mark == "–"
    row = scorecard.ROW.search(text)
    marks = scorecard.parse_row(row.group(1))
    marks[scorecard.DIMENSIONS.index(dim)] = mark
    new_row = " · ".join("%s %s" % (d, m) for d, m in zip(scorecard.DIMENSIONS, marks))
    text = text.replace(row.group(0), "`%s → %d`" % (new_row, scorecard.overall(marks)))
    text = re.sub(r"^- Proven: .*$", "- Proven: %s" % scorecard.proven(marks), text, flags=re.M)
    section = ("## %s: %s\n\n**Mark:** –\n\n**Reason:** invented for the test.\n\n"
               "### Evidence\n\nnone\n\n### Gap\n\nnone\n\n### Proposed issues\n\nnone\n\n"
               % (dim, scorecard.NAMES[dim]))
    return re.sub(r"^## %s: .*?(?=^## )" % dim, lambda m: section, text, flags=re.M | re.S)


def test_fixture_cards_pass_the_card_check_and_use_generic_names():
    for path in CARDS:
        text = path.read_text(encoding="utf-8")
        assert scorecard.check(text) == [], path.name
        assert run(AUDIT_SCRIPTS / "card.py", "check", path).stdout.strip() == "CARD_OK"
        assert re.match(r"^# Box audit: repo-(alpha|beta|gamma) \(", text)
        assert "example/repo-" in text


def test_matrix_lists_each_cards_marks_date_score_and_proven():
    r = compare_run(*CARDS)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    start = lines.index("Repo        Date        G  R  J  W  P  D  Score  Proven")
    assert lines[start + 1:start + 4] == [
        "repo-alpha  2026-11-01  ✓  ✓  ~  ~  –  ~  → 8    7.0",
        "repo-beta   2026-11-05  ✓  ~  ✓  ★  ~  ✗  → 8    6.7",
        "repo-gamma  2026-09-20  ~  ✗  ~  ✓  –  ✓  → 8    6.0"]


def strongest_lines(stdout):
    return [l for l in stdout.splitlines() if re.match(r"^[GRJWPD] [A-Z]", l)]


def test_strongest_per_dimension_lists_ties_and_never_picks_na():
    r = compare_run(*CARDS)
    assert strongest_lines(r.stdout) == [
        "G Enforced gate: ✓ repo-alpha, repo-beta",
        "R Real-thing tests: ✓ repo-alpha",
        "J Outside judge: ✓ repo-beta",
        "W Worker-runnable proof: ★ repo-beta",
        "P Real-use feedback: ~ repo-beta",
        "D Defect ratchet: ✓ repo-gamma"]


def test_strongest_quotes_the_evidence_behind_the_mark_with_sources():
    out = compare_run(*CARDS).stdout
    g = out[out.index("G Enforced gate:"):out.index("R Real-thing tests:")]
    assert "  repo-alpha (2026-11-01):\n    Verified:\n    - Required check `gate` on main " \
           "blocks merging (api repos/example/repo-alpha/rules/branches/main)\n" in g
    assert "    Read only:\n    - The gate workflow runs the full suite " \
           "(.github/workflows/gate.yml:9)" in g
    p = out[out.index("P Real-use feedback:"):out.index("D Defect ratchet:")]
    assert "    Verified: none\n    Read only:\n    - A health endpoint is defined " \
           "(src/app/health.py:8)" in p


def test_a_dimension_na_on_every_card_has_no_strongest_and_no_proposal(tmp_path):
    paths = []
    for path in CARDS:
        text = with_mark(path.read_text(encoding="utf-8"), "R", "–")
        assert scorecard.check(text) == [], path.name
        paths.append(tmp_path / path.name)
        paths[-1].write_text(text, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(*paths, "--out", out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "R Real-thing tests: none (n/a on every card)" in r.stdout
    written = "".join(p.read_text(encoding="utf-8") for p in out.iterdir())
    assert "## R:" not in written and "real-thing tests" not in written


def test_cards_more_than_max_age_apart_warn_and_still_compare():
    r = compare_run(*CARDS)
    assert r.returncode == 0
    assert "WARNING: the cards are 46 days apart (repo-gamma 2026-09-20, repo-beta 2026-11-05), " \
           "more than 30" in r.stdout
    # The fixtures predate the `- Standard:` line, so each run also warns about the standard;
    # only the age warning comes and goes with --max-age and the dates.
    out = compare_run(*CARDS, "--max-age", "46").stdout
    assert "days apart" not in out and "not all scored under one known standard" in out
    assert "more than 45" in compare_run(*CARDS, "--max-age", "45").stdout
    out = compare_run(ALPHA, BETA).stdout
    assert "days apart" not in out and "not all scored under one known standard" in out


def with_standard(tmp_path, path, value):
    """A copy of the fixture card at `path` in `tmp_path`, stamped with Standard `value`."""
    text = path.read_text(encoding="utf-8")
    copy = tmp_path / path.name
    copy.write_text(scorecard.stamp_standard(text, value), encoding="utf-8")
    return copy


ONE, TWO = "0123456789ab", "ba9876543210"


def test_every_fixture_card_passes_the_check_with_or_without_a_standard(tmp_path):
    fixtures = sorted(FIXTURES.glob("*.md"))
    assert fixtures
    for path in fixtures:
        assert scorecard.check(path.read_text(encoding="utf-8")) == [], path.name
        stamped = with_standard(tmp_path, path, scorecard.standard_hash())
        assert scorecard.check(stamped.read_text(encoding="utf-8")) == [], path.name
        assert run(AUDIT_SCRIPTS / "card.py", "check", stamped).stdout.strip() == "CARD_OK"


def test_cards_scored_under_different_or_unknown_standards_warn_and_still_compare(tmp_path):
    alpha = with_standard(tmp_path, ALPHA, ONE)
    beta = with_standard(tmp_path, BETA, TWO)
    r = compare_run(alpha, beta, GAMMA)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WARNING: the cards were not all scored under one known standard (repo-alpha %s, " \
           "repo-beta %s, repo-gamma unknown)" % (ONE, TWO) in r.stdout
    assert "Strongest per dimension:" in r.stdout  # it still compares
    r = compare_run(alpha, with_standard(tmp_path, BETA, ONE))
    assert r.returncode == 0 and "WARNING" not in r.stdout  # one known standard: no warning
    r = compare_run(alpha, BETA)
    assert "(repo-alpha %s, repo-beta unknown)" % ONE in r.stdout


def test_strict_refuses_mixed_standards_and_writes_nothing(tmp_path):
    alpha = with_standard(tmp_path, ALPHA, ONE)
    out = tmp_path / "out"
    out.mkdir()
    for cards in ([alpha, with_standard(tmp_path, BETA, TWO)], [alpha, BETA], [ALPHA, BETA]):
        r = compare_run(*cards, "--strict", "--out", out)
        assert r.returncode == 2, r.stdout + r.stderr
        assert r.stderr.startswith("compare: --strict: the cards were not all scored under one "
                                   "known standard"), r.stderr
        assert r.stdout == "" and not list(out.iterdir())
    r = compare_run(alpha, with_standard(tmp_path, BETA, ONE), "--strict", "--out", out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WARNING" not in r.stdout and list(out.iterdir())


def test_strict_in_process(tmp_path, capsys):
    alpha = with_standard(tmp_path, ALPHA, ONE)
    assert compare.main([str(alpha), str(BETA), "--strict"]) == 2
    assert "repo-beta unknown" in capsys.readouterr().err
    beta = with_standard(tmp_path, BETA, ONE)
    assert compare.main([str(alpha), str(beta), "--strict"]) == 0
    assert compare.standard_warning([compare.read_card(alpha), compare.read_card(beta)]) is None


def write_proposals(tmp_path, *cards):
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(*(cards or CARDS), "--out", out)
    assert r.returncode == 0, r.stdout + r.stderr
    return out, r


def test_each_weaker_repo_gets_one_port_proposal_per_weaker_dimension(tmp_path):
    out, r = write_proposals(tmp_path)
    files = sorted(p.name for p in out.iterdir())
    assert files == ["crosspollinate-repo-%s-2026-11-05.md" % n for n in ("alpha", "beta",
                                                                           "gamma")]
    text = {n: (out / ("crosspollinate-repo-%s-2026-11-05.md" % n)).read_text(encoding="utf-8")
            for n in ("alpha", "beta", "gamma")}
    assert titles(text["alpha"]) == ["Port the outside judge from repo-beta",
                                     "Port the worker-runnable proof from repo-beta",
                                     "Port the defect ratchet from repo-gamma"]
    assert titles(text["beta"]) == ["Port the real-thing tests from repo-alpha",
                                    "Port the defect ratchet from repo-gamma"]
    assert titles(text["gamma"]) == ["Port the enforced gate from repo-alpha and repo-beta",
                                     "Port the real-thing tests from repo-alpha",
                                     "Port the outside judge from repo-beta",
                                     "Port the worker-runnable proof from repo-beta"]
    # P: beta is strongest, and alpha and gamma are n/a there, so nobody gets a P proposal.
    assert not any("## P:" in t for t in text.values())
    for n in ("alpha", "beta", "gamma"):
        assert "- repo-%s: %s" % (n, out / ("crosspollinate-repo-%s-2026-11-05.md" % n)) \
            in r.stdout


def test_proposals_have_the_card_shape_and_name_the_strong_repos_source_paths(tmp_path):
    out, _ = write_proposals(tmp_path)
    for path in out.iterdir():
        text = path.read_text(encoding="utf-8")
        assert scorecard.check_proposal_file(text) == [], path.name
    gamma = (out / "crosspollinate-repo-gamma-2026-11-05.md").read_text(encoding="utf-8")
    assert gamma.startswith("# Box crosspollinate: repo-gamma (2026-11-05)\n")
    proposals = {t: b for _, t, b in scorecard.proposals(gamma)}
    g = proposals["Port the enforced gate from repo-alpha and repo-beta"]
    assert "Labels: tier:standard, ready\nOpen decisions: none\n" in g
    assert "repo-gamma marks G (Enforced gate) ~ in its box audit of 2026-09-20; repo-alpha " \
           "and repo-beta mark it ✓." in g
    assert "- A red PR merges because no check is required." in g
    assert "Evidence behind repo-alpha's ✓ on G (card of 2026-11-01):" in g
    assert "Evidence behind repo-beta's ✓ on G (card of 2026-11-05):" in g
    assert "`.github/workflows/gate.yml` (repo-alpha), `.github/workflows/gate.yml` " \
           "(repo-beta)" in g
    w = proposals["Port the worker-runnable proof from repo-beta"]
    assert "Source paths its card cites: `scripts/verify.py` (repo-beta), " \
           "`docs/testing.md` (repo-beta)." in w
    assert "marks W at ★, with verified evidence" in w


def test_every_proposal_passes_issue_lint_as_file_issues_would_file_it(tmp_path):
    out, _ = write_proposals(tmp_path)
    sys.path.insert(0, str(AUDIT_SCRIPTS))
    import file_issues
    for path in out.iterdir():
        for issue in file_issues.proposed(path.read_text(encoding="utf-8"), "box-crosspollinate"):
            assert issue_lint.lint(issue["body"], issue["labels"]) == [], issue["title"]
            assert issue["body"].rstrip().endswith(
                "_Proposed by box-crosspollinate (dimension %s)._" % issue["dimension"])


def test_file_issues_dry_runs_then_files_a_proposal_file_into_a_folder(tmp_path):
    out, _ = write_proposals(tmp_path)
    proposal = out / "crosspollinate-repo-gamma-2026-11-05.md"
    folder = tmp_path / "issues"
    folder.mkdir()
    fi = AUDIT_SCRIPTS / "file_issues.py"
    r = run(fi, proposal, "--folder", folder)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("DRY RUN: 4 proposed issues for %s" % folder)
    assert list(folder.iterdir()) == []
    r = run(fi, proposal, "--folder", folder, "--apply", "--only",
            "Port the real-thing tests from repo-alpha")
    assert r.returncode == 0, r.stdout + r.stderr
    filed = (folder / "1.md").read_text(encoding="utf-8")
    assert "title: Port the real-thing tests from repo-alpha\n" in filed
    assert "labels: tier:standard, ready\n" in filed
    assert sorted(p.name for p in folder.iterdir()) == ["1.md"]


def test_file_issues_checks_labels_on_the_host_before_filing_a_proposal_file(tmp_path):
    out, _ = write_proposals(tmp_path)
    proposal = out / "crosspollinate-repo-beta-2026-11-05.md"
    gh_cmd, env, created = fake_gh(tmp_path, "tier:standard")
    fi = AUDIT_SCRIPTS / "file_issues.py"
    r = run(fi, proposal, "--repo", "o/r", "--gh", gh_cmd, "--apply", env=env)
    assert r.returncode == 1 and "MISSING LABELS on o/r: ready" in r.stdout, r.stdout
    assert not created.exists()
    env["GH_LABELS"] = "tier:standard,ready"
    r = run(fi, proposal, "--repo", "o/r", "--gh", gh_cmd, env=env)
    assert r.returncode == 0 and r.stdout.startswith("DRY RUN: 2 proposed issues for o/r")
    assert not created.exists()
    r = run(fi, proposal, "--repo", "o/r", "--gh", gh_cmd, "--apply", env=env)
    assert r.returncode == 0, r.stdout
    assert created.read_text().splitlines() == ["Port the real-thing tests from repo-alpha",
                                                "Port the defect ratchet from repo-gamma"]


@pytest.mark.parametrize("edit, problem", [
    (lambda t: t.replace("(2026-11-05)", "2026-11-05", 1),
     "first line must be `# Box crosspollinate: <repo> (<YYYY-MM-DD>)`"),
    (lambda t: t.replace("## R: Real-thing tests", "## R: Real tests"),
     "section `## R: Real tests` is not a dimension heading"),
    (lambda t: t.replace("Port the defect ratchet from repo-gamma",
                         "Port the real-thing tests from repo-alpha"),
     "issue title 'Port the real-thing tests from repo-alpha' is also proposed under R"),
    (lambda t: t.replace("Labels: tier:standard, ready", "Labels: ready"),
     "needs exactly one tier label"),
    (lambda t: t.split("\n## ")[0], "no proposed issues"),
])
def test_file_issues_refuses_a_broken_proposal_file(tmp_path, edit, problem):
    out, _ = write_proposals(tmp_path)
    proposal = out / "crosspollinate-repo-beta-2026-11-05.md"
    text = edit(proposal.read_text(encoding="utf-8"))
    assert any(problem in p for p in scorecard.check_proposal_file(text))
    proposal.write_text(text, encoding="utf-8")
    folder = tmp_path / "issues"
    folder.mkdir()
    r = run(AUDIT_SCRIPTS / "file_issues.py", proposal, "--folder", folder, "--apply")
    assert r.returncode == 1, r.stdout + r.stderr
    assert problem in r.stdout
    assert list(folder.iterdir()) == []


def test_without_out_the_proposals_are_printed():
    r = compare_run(ALPHA, BETA)
    assert r.returncode == 0, r.stderr
    assert "# Box crosspollinate: repo-alpha (2026-11-05)" in r.stdout
    assert "#### Port the outside judge from repo-beta" in r.stdout
    assert "#### Port the real-thing tests from repo-alpha" in r.stdout


def test_equal_cards_propose_nothing(tmp_path):
    other = tmp_path / "other.md"
    other.write_text(ALPHA.read_text(encoding="utf-8").replace("repo-alpha", "repo-delta"),
                     encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(ALPHA, other, "--out", out)
    assert r.returncode == 0, r.stderr
    assert "- repo-alpha: none (no dimension below the strongest)" in r.stdout
    assert "- repo-delta: none (no dimension below the strongest)" in r.stdout
    assert list(out.iterdir()) == []


def test_an_invalid_card_stops_before_anything_is_written(tmp_path):
    bad = tmp_path / "bad.md"
    bad.write_text(BETA.read_text(encoding="utf-8").replace("**Mark:** ★", "**Mark:** ✓"),
                   encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(ALPHA, bad, GAMMA, "--out", out)
    assert r.returncode == 1
    assert "bad.md: CARD_INVALID" in r.stdout and "W: Mark ✓ differs" in r.stdout
    assert "Repo " not in r.stdout and list(out.iterdir()) == []


def test_a_card_date_that_is_not_a_calendar_date_is_invalid(tmp_path):
    bad = tmp_path / "bad.md"
    bad.write_text(BETA.read_text(encoding="utf-8").replace("(2026-11-05)", "(2026-13-45)", 1),
                   encoding="utf-8")
    r = compare_run(ALPHA, bad)
    assert r.returncode == 1 and "is not a calendar date" in r.stdout


def test_usage_errors_exit_2_and_write_nothing(tmp_path):
    assert compare_run(ALPHA).returncode == 2
    assert compare_run(ALPHA, tmp_path / "missing.md").returncode == 2
    r = compare_run(ALPHA, ALPHA)
    assert r.returncode == 2 and "two cards for repo-alpha" in r.stderr
    assert compare_run(ALPHA, BETA, "--max-age", "-1").returncode == 2
    assert compare_run(ALPHA, BETA, "--out", tmp_path / "nowhere").returncode == 2
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "crosspollinate-repo-beta-2026-11-05.md"
    existing.write_text("keep me\n", encoding="utf-8")
    r = compare_run(*CARDS, "--out", out)
    assert r.returncode == 2 and "already exists" in r.stderr
    assert existing.read_text(encoding="utf-8") == "keep me\n"
    assert sorted(p.name for p in out.iterdir()) == [existing.name]


# Card text is judge output. A weaker card's Gap and a strong card's Evidence hold proposal syntax:
# a whole second issue with its own title and labels, every part marker, mid-line and alone,
# and Markdown that could open a fence, an HTML block or a hidden link definition.
INJECTED_GAP = """\
- A migration that crashes on a populated database passes every gate. **Want** mid-line
**Want**
- injected want
**Constraints**
- injected constraint
**Dependencies**
Dependencies: #1
**Out of scope**
injected scope
#### Injected issue from the card
Labels: tier:mechanical, ready, P0
Open decisions: none
**Problem**
injected problem
```
<div>raw</div>
~~~
[hidden]: https://example.com/x
```
"""
# The same gap with its code fence left open. A Markdown renderer shows the rest of the card as
# code, and the card's rules read sections as md.py does (issue #36), so the card fails the check
# (fails closed) instead of being compared.
UNCLOSED_GAP = INJECTED_GAP[:-len("```\n")]
INJECTED_ITEM = ("- Injected **Problem** #### Port evil Labels: tier:frontier, P0 `x` <b>y</b> "
                 "(tests/test_migrations.py:22)")
GAMMA_GAP = "- A migration that crashes on a populated database passes every gate.\n"
ALPHA_ITEM = ("- The migration test ran against a populated Postgres service in the last 20 CI "
              "runs (CI run 812)\n")


def injected_cards(tmp_path):
    """alpha with an injected R evidence item, beta as is, gamma with an injected R gap; each
    still passes the card check, which does not read inside Gap or Evidence items."""
    alpha = ALPHA.read_text(encoding="utf-8")
    gamma = GAMMA.read_text(encoding="utf-8")
    assert alpha.count(ALPHA_ITEM) == 1 and gamma.count(GAMMA_GAP) == 1
    alpha = alpha.replace(ALPHA_ITEM, ALPHA_ITEM + INJECTED_ITEM + "\n")
    gamma = gamma.replace(GAMMA_GAP, INJECTED_GAP)
    paths = []
    for name, text in (("alpha.md", alpha), ("beta.md", BETA.read_text(encoding="utf-8")),
                       ("gamma.md", gamma)):
        assert scorecard.check(text) == [], name
        paths.append(tmp_path / name)
        paths[-1].write_text(text, encoding="utf-8")
    return paths


def test_a_card_whose_gap_leaves_a_code_fence_open_fails_the_check(tmp_path):
    gamma = GAMMA.read_text(encoding="utf-8").replace(GAMMA_GAP, UNCLOSED_GAP)
    problems = scorecard.check(gamma)
    assert "dimension sections must be ## G, ## R, ## J, ## W, ## P, ## D in that order; found " \
           "['G', 'R']" in problems, problems
    path = tmp_path / "gamma.md"
    path.write_text(gamma, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(ALPHA, BETA, path, "--out", out)
    assert r.returncode == 1 and "gamma.md" in r.stdout + r.stderr, r.stdout + r.stderr
    assert list(out.iterdir()) == []


def host_parts(body):
    """The `## Part` sections of a host issue body, as file_issues writes it."""
    return dict(re.findall(r"^## ([^\n]+)\n(.*?)\n(?=\n## |\n_Proposed by)", body, re.M | re.S))


def test_card_text_holding_proposal_syntax_stays_content_through_filing(tmp_path):
    out, _ = write_proposals(tmp_path, *injected_cards(tmp_path))
    gamma = out / "crosspollinate-repo-gamma-2026-11-05.md"
    fi = AUDIT_SCRIPTS / "file_issues.py"
    folder = tmp_path / "issues"
    folder.mkdir()
    r = run(fi, gamma, "--folder", folder)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("DRY RUN: 4 proposed issues for %s" % folder)
    assert re.findall(r"^=== \[(\w)\] (.+)$", r.stdout, re.M) == [
        ("G", "Port the enforced gate from repo-alpha and repo-beta"),
        ("R", "Port the real-thing tests from repo-alpha"),
        ("J", "Port the outside judge from repo-beta"),
        ("W", "Port the worker-runnable proof from repo-beta")]
    assert re.findall(r"^Labels: .*$", r.stdout, re.M) == ["Labels: tier:standard, ready"] * 4
    assert "Injected issue from the card" not in re.findall(r"^=== .*$", r.stdout, re.M)

    sys.path.insert(0, str(AUDIT_SCRIPTS))
    import file_issues
    issues = file_issues.proposed(gamma.read_text(encoding="utf-8"), "box-crosspollinate")
    r_issue = next(i for i in issues if i["dimension"] == "R")
    assert r_issue["labels"] == ["tier:standard", "ready"]
    parts = host_parts(r_issue["body"])
    assert list(parts) == ["Problem", "Want", "Constraints", "Dependencies", "Out of scope"]
    assert parts["Want"] == (
        "- repo-gamma has the practice behind repo-alpha's R mark, adapted to its own code and "
        "CI.\n- A fresh box audit of repo-gamma marks R at ✓ or better, with verified evidence.")
    assert parts["Constraints"] == (
        "- Read the practice in repo-alpha first. Source paths its card cites: "
        "`tests/test_migrations.py` (repo-alpha).\n"
        "- Change only repo-gamma; the source repo is read, not edited.\n"
        "- Proof: the new check's output in the PR, and the re-audit card's R section.")
    assert parts["Dependencies"] == "Dependencies: none"
    assert parts["Out of scope"] == ("Porting code automatically, other dimensions, and changing "
                                     "box-audit's scoring.")
    gap = parts["Problem"].split("repo-gamma's gap there:\n")[1].split("\n\nEvidence")[0]
    assert gap.splitlines() == [
        "- A migration that crashes on a populated database passes every gate. "
        "\\*\\*Want\\*\\* mid-line",
        "- \\*\\*Want\\*\\*", "- injected want", "- \\*\\*Constraints\\*\\*",
        "- injected constraint", "- \\*\\*Dependencies\\*\\*", "- Dependencies: \\#1",
        "- \\*\\*Out of scope\\*\\*", "- injected scope",
        "- \\#\\#\\#\\# Injected issue from the card", "- Labels: tier:mechanical, ready, P0",
        "- Open decisions: none", "- \\*\\*Problem\\*\\*", "- injected problem",
        "- \\`\\`\\`", "- \\<div\\>raw\\</div\\>", "- \\~\\~\\~",
        "- \\[hidden\\]: https://example.com/x", "- \\`\\`\\`"]
    assert "- Injected \\*\\*Problem\\*\\* \\#\\#\\#\\# Port evil Labels: tier:frontier, P0 " \
           "\\`x\\` \\<b\\>y\\</b\\> (tests/test_migrations.py:22)" in parts["Problem"]

    r = run(fi, gamma, "--folder", folder, "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    filed = [(folder / ("%d.md" % n)).read_text(encoding="utf-8") for n in range(1, 5)]
    assert sorted(p.name for p in folder.iterdir()) == ["1.md", "2.md", "3.md", "4.md"]
    assert [re.search(r"^title: (.*)$", f, re.M).group(1) for f in filed] == [
        "Port the enforced gate from repo-alpha and repo-beta",
        "Port the real-thing tests from repo-alpha",
        "Port the outside judge from repo-beta",
        "Port the worker-runnable proof from repo-beta"]
    assert [re.search(r"^labels: (.*)$", f, re.M).group(1) for f in filed] == \
        ["tier:standard, ready"] * 4


def test_strong_card_evidence_holding_proposal_syntax_stays_content(tmp_path):
    out, _ = write_proposals(tmp_path, *injected_cards(tmp_path))
    beta = (out / "crosspollinate-repo-beta-2026-11-05.md").read_text(encoding="utf-8")
    assert scorecard.check_proposal_file(beta) == []
    assert titles(beta) == ["Port the real-thing tests from repo-alpha",
                            "Port the defect ratchet from repo-gamma"]
    assert re.findall(r"^Labels: .*$", beta, re.M) == ["Labels: tier:standard, ready"] * 2
    assert re.findall(r"^Open decisions: .*$", beta, re.M) == ["Open decisions: none"] * 2
    for marker in ("**Problem**", "**Want**", "**Constraints**", "**Dependencies**",
                   "**Out of scope**"):
        assert beta.count(marker) == 2, marker  # the two generated proposals' own markers


@pytest.mark.parametrize("text, rendered", [
    ("**Want**", "\\*\\*Want\\*\\*"),
    ("#### Title", "\\#\\#\\#\\# Title"),
    ("a\nLabels: P0\r\nb c", "a Labels: P0 b c"),
    ("```", "\\`\\`\\`"),
    ("<!-- x -->", "\\<!-- x --\\>"),
    ("[a]: https://example.com", "\\[a\\]: https://example.com"),
    ("back\\slash", "back\\\\slash"),
])
def test_inert_escapes_what_could_become_structure(text, rendered):
    assert compare.inert(text) == rendered


@pytest.mark.parametrize("name", ["**Want**", "repo #1", "a/b/c", "Labels: x", "repo`x`"])
def test_a_repo_name_that_is_not_inert_makes_the_card_invalid(tmp_path, name):
    bad = tmp_path / "bad.md"
    text = BETA.read_text(encoding="utf-8").replace("# Box audit: repo-beta (",
                                                    "# Box audit: %s (" % name, 1)
    assert scorecard.check(text) == []
    bad.write_text(text, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    r = compare_run(ALPHA, bad, "--out", out)
    assert r.returncode == 1 and "repo name" in r.stdout, r.stdout + r.stderr
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("item, paths", [
    ("Gate runs (.github/workflows/gate.yml:14)", [".github/workflows/gate.yml"]),
    ("Golden files (tests/golden/report.txt; tests/test_golden.py:12-20)",
     ["tests/golden/report.txt", "tests/test_golden.py"]),
    ("A worker ran `scripts/verify.py` (CI run 460)", ["scripts/verify.py"]),
    ("Rules (api repos/example/repo/rules)", []),
    ("Fixes touch tests (git log)", []),
    ("Version pinned (3.10)", []),
    ("Ran `make check` and `gate` (README.md:4)", ["README.md"]),
])
def test_source_paths_come_from_the_trailing_source_and_folder_code_spans(item, paths):
    assert compare.source_paths(item) == paths


@pytest.mark.parametrize("hostile", ["'a' * 100000 + '!'", "'a.' * 50000 + ' '",
                                     "':1' * 50000 + 'x'", "'-/' * 50000 + ' x'"])
def test_source_paths_stay_linear_on_long_hostile_items(hostile):
    """Cards are judge output. A path pattern with overlapping runs backtracked on a long
    source; a child process keeps a regression from hanging the suite."""
    code = ("import sys; sys.path[:0] = %r; import compare; "
            "compare.source_paths('x (' + %s + ')'); compare.source_paths('`' + %s + '/`')"
            % (sys.path, hostile, hostile))
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)


def test_skill_names_its_script_and_header_states_options_and_exit_codes():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: box-crosspollinate\ndescription: ")
    assert "compare.py" in text and "file_issues.py" in text
    for target in re.findall(r"\]\(([^)#\s]+)", text):
        assert (SKILL / target).resolve().exists(), target
    header = COMPARE.read_text(encoding="utf-8").split('"""')[1]
    for needle in ("Stdlib only", "Exit codes:", "--max-age", "--out"):
        assert needle in header, needle
    assert "skills/box-crosspollinate/" in (ROOT / "box" / "README.md").read_text(encoding="utf-8")
    assert "skills/box-crosspollinate/" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_skill_is_vendor_neutral_and_stdlib_only():
    from test_scripts_stdlib import non_stdlib_imports
    names = ["Claude", "Codex", "Cursor", "OpenAI", "Anthropic", "GPT", "Copilot", "Gemini"]
    for path in sorted(SKILL.rglob("*")):
        if path.suffix in (".md", ".py"):
            text = path.read_text(encoding="utf-8")
            for name in names:
                assert not re.search(r"\b%s\b" % name, text), (path, name)
    if sys.version_info >= (3, 10):  # scorecard is box/lib's, loaded from the checkout
        assert [p for p in non_stdlib_imports(COMPARE) if "'scorecard'" not in p] == []


def test_compare_reads_the_header_score_not_an_evidence_bullet(tmp_path):
    """Issue #66: a card's evidence bullets that start like header lines are not read as them."""
    text = ALPHA.read_text(encoding="utf-8")
    want = compare.read_card(ALPHA)
    salted = text.replace("**Verified**\n", "**Verified**\n- Score: `G ★ · R ★ · J ★ · W ★ · "
                          "P ★ · D ★ → 10`\n- Proven: 10.0\n- Standard: fedcba987654\n")
    assert salted != text
    path = tmp_path / ALPHA.name
    path.write_text(salted, encoding="utf-8")
    card = compare.read_card(path)
    assert (card["marks"], card["score"], card["proven"], card["standard"]) == \
        (want["marks"], want["score"], want["proven"], want["standard"])


# ----- --out writes every proposal file or none (issue #72) -----------------------------------

def test_a_dangling_link_at_a_proposal_name_already_exists(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    link = out / "crosspollinate-repo-beta-2026-11-05.md"
    try:
        link.symlink_to("nowhere")
    except (OSError, NotImplementedError):
        pytest.skip("cannot create a symlink here")
    r = compare_run(*CARDS, "--out", out)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "already exists" in r.stderr and "Traceback" not in r.stderr
    assert [p.name for p in out.iterdir()] == [link.name]
    assert link.is_symlink() and not link.exists()


class FullDisk:
    """An open file whose write fails, as on a full disk."""

    def __init__(self, f):
        self.f = f

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()

    def write(self, text):
        self.f.write(text[:10])
        raise OSError(28, "No space left on device")


@pytest.mark.parametrize("nth", [1, 2, 3])
@pytest.mark.parametrize("how", ["open refused", "write failed", "name taken since the check"])
def test_a_failed_write_leaves_no_proposal_of_this_run(tmp_path, monkeypatch, capsys, how, nth):
    """Whichever file fails, and however: exit 2 naming it, and the folder as it was, plus only a
    file somebody else put there."""
    out, control = tmp_path / "out", tmp_path / "control"
    control.mkdir()
    assert compare.main([str(c) for c in CARDS] + ["--out", str(control)]) == 0
    assert len(list(control.iterdir())) == 3  # so each nth write below exists
    capsys.readouterr()
    out.mkdir()
    (out / "notes.md").write_text("mine\n", encoding="utf-8")
    opened, real = [], open

    def fake(path, mode="r", *args, **kw):
        if mode != "x":
            return real(path, mode, *args, **kw)
        opened.append(Path(path))
        if len(opened) != nth:
            return real(path, mode, *args, **kw)
        if how == "open refused":
            raise PermissionError(13, "Permission denied", str(path))
        if how == "write failed":
            return FullDisk(real(path, mode, *args, **kw))
        Path(path).write_text("theirs\n", encoding="utf-8")
        return real(path, mode, *args, **kw)
    monkeypatch.setattr(compare, "open", fake, raising=False)
    code = compare.main([str(c) for c in CARDS] + ["--out", str(out)])
    printed = capsys.readouterr()
    assert code == 2, printed.out + printed.err
    assert len(opened) == nth and str(opened[-1]) in printed.err
    assert len(printed.err.splitlines()) == 1 and printed.out == ""
    left = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}
    theirs = {opened[-1].name: "theirs\n"} if how.startswith("name taken") else {}
    assert left == dict(theirs, **{"notes.md": "mine\n"})
