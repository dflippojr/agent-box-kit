"""box-audit's workflow reader (collect.parse_workflow) against a real YAML parser. The script is
stdlib-only and line-based, so these tests hold it to PyYAML's reading of the triggers and job
names: for this repo's workflows, box-bootstrap's workflow templates and a synthetic corpus
(tests/fixtures/box_audit/workflows), and for each of them re-indented by 2, 4 and 8 spaces."""
import re
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "box" / "skills" / "box-audit" / "scripts"))

import collect  # noqa: E402

CORPUS = sorted(
    list((ROOT / ".github" / "workflows").glob("*.yml")) +
    [ROOT / "box" / "skills" / "box-bootstrap" / "templates" / "github" / name
     for name in ("gate.yml", "pr-checks.yml")] +
    list((ROOT / "tests" / "fixtures" / "box_audit" / "workflows").glob("*.yml")))


def text_of(path):
    # The bootstrap fills its placeholders before the workflow is used; `@` cannot start a YAML
    # scalar, so the template does not parse until then.
    return path.read_text(encoding="utf-8").replace("@@DEFAULT_BRANCH@@", "main")


def yaml_facts(text):
    """Triggers (sorted) and job names (in order) as a YAML parser reads them. YAML 1.1 reads a
    bare `on` key as true, which is how PyYAML returns it."""
    data = yaml.safe_load(text)
    on = data.get("on", data.get(True))
    if isinstance(on, str):
        on = [on]
    return sorted(on or []), list(data.get("jobs") or {})


def line_facts(text):
    facts = collect.parse_workflow(text)
    return facts["triggers"], facts["jobs"]


def reindent(text, width):
    """The same YAML with each nesting level `width` spaces deep. A line deeper than the one
    above opens a level; a `- ` entry opens one for the keys after it, which sit at its
    content's column. Block scalar bodies keep their lines but not their inner spacing."""
    out, stack = [], [(0, 0)]  # (old column, new column)
    for line in text.splitlines():
        body = line.lstrip(" ")
        if not body:
            out.append("")
            continue
        old = len(line) - len(body)
        if body.startswith("#"):
            # A comment, or a `#` line in a block scalar: it moves with the level it sits in,
            # and opens or closes none.
            col, new = next(e for e in reversed(stack) if e[0] <= old)
            out.append(" " * (new + old - col) + body)
            continue
        while stack[-1][0] > old:
            stack.pop()
        if stack[-1][0] < old:
            stack.append((old, stack[-1][1] + width))
        new = stack[-1][1]
        out.append(" " * new + body)
        dash = re.match(r"-( +)", body)
        if dash:
            stack.append((old + 1 + len(dash.group(1)), new + 1 + len(dash.group(1))))
    return "\n".join(out) + "\n"


def run_pairs(text):
    return [(job, cmd) for _, job, cmd in collect.parse_workflow(text)["runs"]]


def test_the_corpus_covers_the_cases_the_issue_names():
    names = {p.name for p in CORPUS}
    assert {"tests.yml", "sonar.yml", "gate.yml", "pr-checks.yml", "indent4.yml", "indent8.yml",
            "quoted_keys.yml", "flow_on.yml", "on_mapping_filters.yml",
            "block_run.yml"} <= names


@pytest.mark.parametrize("path", CORPUS, ids=lambda p: p.name)
def test_triggers_and_jobs_match_a_yaml_parser(path):
    text = text_of(path)
    triggers, jobs = yaml_facts(text)
    assert triggers and jobs, "a corpus file with no triggers or jobs tests nothing"
    assert line_facts(text) == (triggers, jobs)


@pytest.mark.parametrize("width", [2, 4, 8])
@pytest.mark.parametrize("path", CORPUS, ids=lambda p: p.name)
def test_reindenting_leaves_the_facts_unchanged(path, width):
    text = text_of(path)
    moved = reindent(text, width)
    # The re-indented file is the same workflow to a YAML parser, so the property is not vacuous.
    assert yaml_facts(moved) == yaml_facts(text)
    assert line_facts(moved) == line_facts(text)
    assert run_pairs(moved) == run_pairs(text)


PROBE = """\
name: ci
on:
  push:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: pytest
"""


@pytest.mark.parametrize("text, triggers", [
    (PROBE, ["pull_request", "push"]),
    (reindent(PROBE, 4), ["pull_request", "push"]),
    (PROBE.replace("  test:", '  "test":').replace("  push:\n  pull_request:\n", "  push:\n"),
     ["push"]),
    ("name: ci\non: push, pull_request\njobs:\n    test:\n        steps:\n"
     "            - run: pytest\n", ["pull_request", "push"]),
], ids=["2-space", "4-space", "quoted-job-key", "4-space-flow-on"])
def test_the_issues_probe_inputs(text, triggers):
    f = collect.parse_workflow(text)
    assert f["triggers"] == triggers
    assert f["jobs"] == ["test"]
    assert [job for _, job, cmd in f["runs"] if cmd == "pytest"] == ["test"]


# ----- which commands run --------------------------------------------------------------------

GATE = "python scripts/check.py"
STEPS = "on: push\njobs:\n  a:\n    steps:\n"


def block(header, *lines):
    """A workflow with one step whose script is `lines`."""
    return STEPS + "      - run: %s\n" % header + "".join(
        "          %s\n" % line if line else "\n" for line in lines)


def commands(text):
    return [cmd for _, _, cmd in collect.parse_workflow(text)["runs"]]


@pytest.mark.parametrize("text", [
    block("|", "# " + GATE),
    block("|", "true # " + GATE),
    block("|", "echo it's; echo '", "true # " + GATE),
    block(">", "# a note", GATE),
    block(">", "true # a note", GATE),
    block("|", "cat <<'EOF' > notes", GATE, "EOF"),
    block("|", "cat <<EOF", "don't", "EOF", "true # " + GATE),
    block("|", ": <<'EOF'", GATE, "EOF"),
    block("|", ": '", GATE, "'"),
    block("|", ": " + GATE),
    block("|", "<#", GATE, "#>"),
    block("|", "rem " + GATE),
    block("|", ":: " + GATE),
    block("|", "bash <<EOF", "true # " + GATE, "EOF"),
    STEPS + "      - run: true # %s\n" % GATE,
    STEPS + "      - run: \"true # %s\"\n" % GATE,
    STEPS + "      - run: # %s\n" % GATE,
], ids=["whole-line", "trailing", "after-an-odd-quote", "folded", "folded-trailing", "text-file",
        "after-text", "colon-text", "colon-string", "colon", "block-comment", "rem",
        "double-colon", "shell-text-trailing", "one-line", "one-line-quoted", "no-value"])
def test_a_comment_is_no_command(text):
    assert not [c for c in commands(text) if GATE in c]


@pytest.mark.parametrize("text", [
    block("|", "echo '# a' && " + GATE),
    block("|", 'echo "', "# a", '"', GATE),
    block("|", 'echo "a', 'b # c" && ' + GATE),
    block("|", "echo a#b && " + GATE),
    block("|", "echo \\# && " + GATE),
    block("|", "echo $# ${x#y} && " + GATE),
    block("|", "echo $'don\\'t # a' && " + GATE),
    block("|", "x=$((a<<b))", GATE),
    block("|", "# note", GATE),
    block(">", "true # a note", "", GATE),
    block("|", "bash <<EOF", GATE, "EOF"),
    block("|", "cat <<EOF", "don't", "EOF", GATE),
    block("|", ': "${X:=1}" && ' + GATE),
    STEPS + "      - run: %s # a note\n" % GATE,
    STEPS + "      - run: \"echo '# a' && %s\"\n" % GATE,
], ids=["quoted", "quoted-over-lines", "quoted-over-lines-same-line", "in-a-word", "escaped",
        "parameters", "ansi-quote", "shift", "line-before", "folded-new-line", "shell-text",
        "after-text", "colon-then", "one-line", "one-line-quoted"])
def test_a_hash_that_starts_no_comment_hides_nothing(text):
    assert [c for c in commands(text) if GATE in c]


@pytest.mark.parametrize("line", ["cat <<E", "echo '", "# a", "true # a", "<#", ": '", "a <<E <<E"])
def test_a_long_script_is_read_in_linear_time(line):
    start = time.perf_counter()
    collect.parse_workflow(block(">", *[line] * 40000))
    assert time.perf_counter() - start < 10  # well under a second; a rescan per line takes minutes


def with_if(job="", step="", before=False):
    cond = "        if: %s\n" % step if step else ""
    first = "      - if: %s\n        run: %s\n" % (step, GATE) if before else \
        "      - run: %s\n%s" % (GATE, cond)
    return ("on: push\njobs:\n  a:\n%s    steps:\n%s      - run: echo next\n"
            "  b:\n    steps:\n      - run: echo last\n" % (
                "    if: %s\n" % job if job else "", first))


NEVER = ["false", "False", "'false'", "${{ false }}", '"${{ false }}"', "false # for now",
         "${{ !true }}", "${{ 0 }}", "false && github.ref == 'x'", "always() && false",
         "${{ (false) }}", ">-\n          false"]
MAYBE = ["true", "github.ref == 'false'", "${{ inputs.a || false }}", "false || inputs.a",
         "${{ false }} && true", "${{ github.event.pull_request.draft == false }}",
         "!(inputs.a && false)", "contains(inputs.a, 'false')"]


@pytest.mark.parametrize("cond", NEVER)
def test_what_never_runs_is_listed_as_disabled(cond):
    for before in (False, True):
        f = collect.parse_workflow(with_if(step=cond, before=before))
        assert [c for _, _, c in f["runs"]] == ["echo next", "echo last"]
        assert [what for _, what, _ in f["disabled"]] == ["a step of job a"]
    f = collect.parse_workflow(with_if(job=cond))
    assert [c for _, _, c in f["runs"]] == ["echo last"]
    assert [what for _, what, _ in f["disabled"]] == ["job a"]
    assert f["jobs"] == ["a", "b"]


@pytest.mark.parametrize("cond", MAYBE)
def test_what_may_run_is_counted(cond):
    for text in (with_if(step=cond), with_if(step=cond, before=True), with_if(job=cond)):
        f = collect.parse_workflow(text)
        assert commands(text) == [GATE, "echo next", "echo last"] and f["disabled"] == []


@pytest.mark.parametrize("width", [2, 4, 8])
def test_an_if_belongs_to_the_step_or_job_it_stands_in(width):
    text = ("on: push\njobs:\n  a:\n    steps:\n    - uses: x/y@v1\n      with:\n"
            "        if: false\n      run: one\n    - run: two\n      if: false\n"
            "    - run: three\n    env:\n      if: false\n  b:\n    steps:\n    - run: four\n")
    assert commands(reindent(text, width)) == ["one", "three", "four"]


def test_the_audit_says_what_is_disabled(tmp_path):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_bytes(with_if(job="false").encode("utf-8"))
    ctx = {"repo": tmp_path, "files": [".github/workflows/ci.yml"]}
    said = [i["claim"] for i in collect.ci_config(ctx)["items"]]
    assert "job a is disabled (`if: false`): its commands never run and are not counted" in said


@pytest.mark.parametrize("text, reads", [
    (STEPS + "      - run: python scripts/pr_body_lint.py -\n", True),
    (STEPS + "      # - run: python scripts/pr_body_lint.py -\n      - run: true\n", False),
    (with_if(job="false").replace(GATE, "python scripts/pr_body_lint.py -"), False),
], ids=["runs", "comment", "disabled"])
def test_a_pr_body_lint_that_never_runs_is_not_listed(tmp_path, text, reads):
    ctx = {"repo": tmp_path, "files": [], "links": [],
           "workflows": {"w.yml": collect.parse_workflow(text)}}
    (tmp_path / "w.yml").write_bytes(text.encode("utf-8"))
    assert collect.proof_rules(ctx)["data"]["pr_body_lint"] == (["w.yml"] if reads else [])
