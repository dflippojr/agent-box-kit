"""box-audit's workflow reader (collect.parse_workflow) against a real YAML parser. The script is
stdlib-only and line-based, so these tests hold it to PyYAML's reading of the triggers and job
names: for this repo's workflows, box-bootstrap's workflow templates and a synthetic corpus
(tests/fixtures/box_audit/workflows), and for each of them re-indented by 2, 4 and 8 spaces."""
import itertools
import json
import os
import random
import re
import shutil
import subprocess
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
STEPS = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"


def block(header, *lines):
    """A workflow with one step whose script is `lines`."""
    return STEPS + "      - run: %s\n" % header + "".join(
        "          %s\n" % line if line else "\n" for line in lines)


def commands(text):
    return [cmd for _, _, cmd in collect.parse_workflow(text)["runs"]]


def state(text, command=GATE):
    """What the reader says of the one line that holds `command`."""
    facts = collect.parse_workflow(text)
    lines = [n for n, _, cmd in facts["runs"] if command in cmd]
    assert len(lines) < 2
    return "never" if not lines else "unclear" if lines[0] in facts["unclear"] else "runs"


@pytest.mark.parametrize("text", [
    block("|", "# " + GATE),
    block("|", "true # " + GATE),
    block("|", "echo it's; echo '", "true # " + GATE),
    block("|", "if true; then", "  true # " + GATE, "fi"),
    STEPS + "      - run: true # %s\n" % GATE,
    STEPS + "      - run: \"true # %s\"\n" % GATE,
    STEPS + "      - run: # %s\n" % GATE,
], ids=["whole-line", "trailing", "after-a-quoted-part", "in-a-branch", "one-line",
        "one-line-quoted", "no-value"])
def test_a_plain_comment_never_runs(text):
    assert state(text) == "never"


@pytest.mark.parametrize("text", [
    block("|", GATE),
    block(">", GATE),
    block("|", "# note", "", GATE + " # a note"),
    block("|", "echo '# a' \"b # c\" a#b ${x#y} \\#; " + GATE),
    block("|", "X=1 " + GATE + " 2>&1 | tee log >&2"),
    block("|", "set -euo pipefail", "npm ci || true", 'if [ "$A" = b ]; then set -- c; fi',
          'echo "at $(date)" >> notes', GATE),
    STEPS + "      - run: %s # a note\n" % GATE,
    STEPS + "      - run: \"echo '# a'; %s\"\n" % GATE,
    STEPS + "      - run: %s\n        shell: bash\n" % GATE,
    STEPS + "      - run: echo a\u00a0# b; %s\n" % GATE,
    block("|", "echo a \u2003# b; " + GATE),
    STEPS + "      - name: \"it's\" # a\n        with: {a: [b, 'c]']}\n        run: %s\n" % GATE,
    "defaults:\n  run:\n    shell: bash\n" + STEPS + "      - run: %s\n" % GATE,
], ids=["literal", "folded", "comments", "hashes", "output", "lines-before", "one-line",
        "one-line-quoted", "shell", "no-break-space", "em-space", "closed-values", "default-shell"])
def test_a_plain_command_runs(text):
    assert state(text) == "runs"


def on(runner, shell="", job="", top=""):
    """A workflow whose one step runs the gate on `runner`, with a shell set on some level."""
    text = STEPS.replace("    runs-on: ubuntu-latest\n", runner and "    runs-on: %s\n" % runner)
    at = "defaults:\n%s  run:\n%s    shell: %s\n"
    return (at % ("", "", top) if top else "") + text.replace(
        "    steps", "    " + at % ("    ", "    ", job) + "    steps" if job else "    steps") + (
        "      - run: |\n          true # a\n          %s\n" % GATE) + (
        "        shell: %s\n" % shell if shell else "")


@pytest.mark.parametrize("text", [
    on("ubuntu-latest"), on("ubuntu-24.04-arm"), on("macos-14 # a"), on("'macos-latest'"),
    on("ubuntu-latest", shell="sh"), on("windows-latest", shell="bash"),
    on("${{ matrix.os }}", shell="bash"), on("", job="bash"), on("windows-latest", top="sh"),
    on("windows-latest", shell="bash", job="pwsh", top="cmd"),
    on("ubuntu-latest", job="bash", top="pwsh"),
])
def test_a_shell_is_known_by_its_name_or_by_the_runner(text):
    assert state(text) == "runs" and commands(text) == ["true", GATE]


@pytest.mark.parametrize("text", [
    on(""), on("windows-latest"), on("${{ matrix.os }}"), on("self-hosted"), on("ubuntu"),
    on("ubuntu-of-ours"), on("[self-hosted, linux]"), on("\n      group: ubuntu-latest"),
    on("ubuntu-latest", shell="pwsh"), on("ubuntu-latest", shell="powershell"),
    on("ubuntu-latest", shell="cmd"), on("ubuntu-latest", shell="python"),
    on("ubuntu-latest", shell="bash -n {0}"), on("ubuntu-latest", shell="${{ matrix.shell }}"),
    on("ubuntu-latest", job="pwsh"), on("ubuntu-latest", top="pwsh"),
    on("ubuntu-latest", job="pwsh", top="bash"), on("ubuntu-latest", shell="pwsh", job="bash"),
])
def test_in_any_other_shell_lines_are_whole_and_may_not_run(text):
    assert state(text) == "unclear" and commands(text) == ["true # a", GATE]


@pytest.mark.parametrize("line", [
    "# ${{ github.event.pull_request.body }}", "echo ok # ${{ github.event.pull_request.body }}",
    'echo "${{ github.event.pull_request.title }}"', "echo '${{ github.sha }}'",
    "echo ${{ github.ref }}"])
def test_a_line_that_is_filled_in_first_is_whole_and_what_follows_may_not_run(line):
    text = block("|", "echo before # a", line, "echo after # b", GATE)
    f = collect.parse_workflow(text)
    assert [(cmd, n in f["unclear"]) for n, _, cmd in f["runs"]] == [
        ("echo before", False), (line, True), ("echo after # b", True), (GATE, True)]
    one = STEPS + "      - run: '%s'\n      - run: %s\n" % (line.replace("'", "''"), GATE)
    assert commands(one) == [line, GATE] and state(one) == "runs"


# What is neither: the audit still counts it, and no gate rests on it.
@pytest.mark.parametrize("text", [
    block(">", "true # a note", GATE),
    block("|", ": " + GATE),
    block("|", ': "$(%s)"' % GATE),
    block("|", ": '", "'; " + GATE),
    block("|", 'echo "', "<# x", '"', GATE),
    block("|", "<#", GATE, "#>"),
    block("|", "cat <<EOF", "$(%s)" % GATE, "EOF"),
    block("|", "cat <<'EOF' |", GATE, "EOF", "bash"),
    block("|", "cat > x.sh <<'EOF'", GATE, "EOF", "bash x.sh"),
    block("|", "cat <<'EOF' > notes", "  EOF", GATE, "EOF"),
    block("|", "cat <<EOF.x > notes", "EOF", GATE, "EOF.x"),
    block("|", "cat <<'END OF' > notes", "END", GATE, "END OF"),
    block("|", "cat <<1 > notes", GATE, "1"),
    block("|", "cat <<EOF", "# $(%s)" % GATE, "EOF"),
    block("|", "exit 0", GATE),
    block("|", "if [ a = a ]; then exit 0; fi", GATE),
    block("|", "if [ a = b ]; then %s; fi" % GATE),
    block("|", "if false; then", GATE, "fi"),
    block("|", "false && " + GATE),
    block("|", "echo \\", GATE),
    block("|", "echo \\ # a; " + GATE),
    STEPS + "      - run: true\n          && %s\n" % GATE,
    STEPS + "      - run:\n          %s\n" % GATE,
    STEPS + "      - run: \"true #\\n%s\"\n" % GATE,
    STEPS + "      - run: %s\n        shell: cat {0}\n" % GATE,
    "defaults:\n  run:\n    shell: cat {0}\n" + STEPS + "      - run: %s\n" % GATE,
    STEPS + "      - uses: x/y@v1\n        with:\n          script: |\n"
            "            run: %s\n" % GATE,
    STEPS + "      - run: true\n        if: false\n      -\n        run: %s\n" % GATE,
    STEPS + "      -\n        if: false\n        run: %s\n" % GATE,
    STEPS + "      -\n        shell: pwsh\n        run: 'true # %s'\n" % GATE,
    STEPS + "      -\n        {run: %s}\n" % GATE,
    STEPS + "      - run: %s\n        <<: *other\n" % GATE,
    block("|", "\u00a0# a; " + GATE),
    block("|", "echo a\u00a0# it's; " + GATE, "'"),
    block("|", "echo $'a\\'' # '; " + GATE),
    STEPS + "      - {run: %s}\n" % GATE,
    STEPS + "      - {name: a,\n         run: %s}\n" % GATE,
    STEPS.rstrip() + " [{run: %s}]\n" % GATE,
    STEPS + "        [{run: %s}]\n" % GATE,
    "on: push\njobs:\n  a: {steps: [{run: %s}]}\n" % GATE,
    "on: push\njobs: {a: {steps: [{run: %s}]}}\n" % GATE,
    "{on: push, jobs: {a: {steps: [{run: %s}]}}}\n" % GATE,
    "defaults: {run: {shell: 'cat {0}'}}\n" + STEPS + "      - run: %s\n" % GATE,
    "defaults:\n  run: {shell: 'cat {0}'}\n" + STEPS + "      - run: %s\n" % GATE,
    STEPS.replace("    steps", "    defaults: {run: {shell: 'cat {0}'}}\n    steps") +
    "      - run: %s\n" % GATE,
    STEPS + "      - name: \"a\n        if: false\n        b\"\n        run: %s\n" % GATE,
    STEPS + "      - name: \"a\n        run: %s\"\n" % GATE,
    STEPS + "      - run: &a %s\n" % GATE,
    STEPS + "      - *a\n      - run: %s\n" % GATE,
    STEPS + "      -\trun: %s\n" % GATE,
    STEPS + "\t      - run: %s\n" % GATE,
    STEPS + "      - ? run\n        : %s\n" % GATE,
    STEPS + "      - run: %s\n        run: true\n" % GATE,
    STEPS.replace("steps", '"st\\x65ps"') + "      - {run: %s}\n" % GATE,
    STEPS.replace("steps", '"steps" ') + "      - \"run\" : echo \\\n          %s\n" % GATE,
], ids=["folded-comment", "colon", "colon-substitution", "colon-string", "remark-in-a-string",
        "remark", "text-substitution", "text-piped", "text-to-a-script", "text-indented-end",
        "text-dotted-end", "text-spaced-end", "text-digit-end", "text-comment", "after-exit",
        "after-a-branch-with-exit", "one-line-branch", "branch", "and", "continued",
        "escaped-space", "value-over-lines", "value-below", "yaml-escape", "shell",
        "default-shell", "text-of-an-input", "bare-dash", "bare-dash-if",
        "bare-dash-shell", "bare-dash-flow", "merged-keys",
        "no-break-space", "no-break-space-and-quote", "ansi-quote", "flow-step",
        "flow-step-over-lines",
        "flow-steps", "flow-steps-below",
        "flow-job", "flow-jobs", "flow-file", "flow-defaults", "flow-default-run",
        "flow-job-defaults", "open-quote", "open-quote-text", "anchor", "alias", "tab-after-dash",
        "tab", "explicit-key", "key-twice", "escaped-key", "space-after-key"])
def test_what_is_not_plain_may_run(text):
    assert state(text) == "unclear"


def with_if(job="", step="", before=False):
    cond = "        if: %s\n" % step if step else ""
    first = "      - if: %s\n        run: %s\n" % (step, GATE) if before else \
        "      - run: %s\n%s" % (GATE, cond)
    return ("on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n%s    steps:\n%s"
            "      - run: echo next\n  b:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: echo last\n" % (
                "    if: %s\n" % job if job else "", first))


CONDITIONS = [(value, "never") for value in ("false", "${{ false }}", "${{false}}",
                                             "false # for now")]
CONDITIONS += [(value, "runs") for value in ("true", "always()", "${{ !cancelled() }}",
                                             "'success()'")]
CONDITIONS += [(value, "unclear") for value in (
    "False", "'false'", "${{ !true }}", "false && github.ref == 'x'", "false || inputs.a",
    "false\n          || true", "${{ false }} && true", "|\n          ${{ false }}",
    ">-\n          false", "github.event_name == 'push'", "contains(github.ref, 'a && false && b')",
    '"!(github.event.pull_request.draft && false && true)"')]


@pytest.mark.parametrize("cond, expected", CONDITIONS)
def test_a_condition_decides_only_when_it_is_a_plain_constant(cond, expected):
    for text, what, others in ((with_if(step=cond), "a step of job a", "runs"),
                               (with_if(step=cond, before=True), "a step of job a", "runs"),
                               (with_if(job=cond), "job a", expected)):
        assert state(text) == expected
        assert (state(text, "echo next"), state(text, "echo last")) == (others, "runs")
        f = collect.parse_workflow(text)
        assert [w for _, w, _ in f["disabled"]] == ([what] if expected == "never" else [])
        assert f["jobs"] == ["a", "b"]


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_condition_in_the_text_of_a_value_disables_nothing(quote):
    name = "name: %sx\n    if: false\n    y%s\n" % (quote, quote)
    text = with_if().replace("  a:\n", "  a:\n    " + name)
    f = collect.parse_workflow(text)
    assert f["disabled"] == [] and state(text) == "unclear" and state(text, "last") == "runs"
    assert [cmd for n, _, cmd in f["runs"] if n in (4, 5, 6)] == [
        "name: %sx" % quote, "if: false", "y" + quote]


@pytest.mark.parametrize("text", [
    "x: &a\n  b: c\n" + with_if(job="false"),
    with_if(job="false") + "\tx: y\n",
    with_if(job="false") + "  c: 'open\n",
    with_if(job="false") + "    env:\n      x: |\n        a\u2028    if: false\n",
    with_if(job="false").replace("    steps:\n", "    if: true\n    steps:\n", 1),
], ids=["anchor", "tab", "never-closed", "line-separator", "key-twice"])
def test_nothing_is_disabled_for_sure_in_a_file_that_is_not_understood(text):
    assert collect.parse_workflow(text)["disabled"] == [] and state(text) == "unclear"


def test_a_job_that_needs_a_job_with_a_condition_may_not_run():
    text = with_if(job="false").replace("  b:\n", "  b:\n    needs: a\n")
    assert state(text, "echo last") == "unclear"
    assert state(text.replace("    if: false\n", ""), "echo last") == "runs"


@pytest.mark.parametrize("width", [2, 4, 8])
def test_an_if_belongs_to_the_step_or_job_it_stands_in(width):
    text = ("on: push\njobs:\n  a:\n    steps:\n    - uses: x/y@v1\n      with:\n"
            "        if: false\n      run: one\n    - run: two\n      if: false\n"
            "    - run: three\n    env:\n      if: false\n  b:\n    steps:\n    - run: four\n")
    assert commands(reindent(text, width)) == ["one", "three", "four"]


@pytest.mark.parametrize("line", ["cat <<E", "echo '", "# a", "true # a", "<#", ": '", "a; ",
                                  "X=1 ", "a   ", "if a; then ", "${{ a", '"$(a', "a | (", "\\",
                                  "- {a: ", "- ['a',", "- a: 'b"])
def test_a_long_script_is_read_in_linear_time(line):
    start = time.perf_counter()
    collect.parse_workflow(block(">", *[line] * 40000))
    collect.parse_workflow(block("|", *[line] * 40000))
    collect.parse_workflow(block("|", line * 40000))
    for end in ("\n", "\n      '}]\n"):
        collect.parse_workflow(STEPS + ("      " + line + end) * 20000)
        collect.parse_workflow(STEPS + "      - x: " + line * 20000 + end)
    assert time.perf_counter() - start < 10  # about a second; a rescan per line takes minutes


HOSTILE = """
import ast, itertools, re, sys, time
sys.path.insert(0, sys.argv[1])
import collect
found = {p.pattern: p for p in vars(collect).values() if isinstance(p, re.Pattern)}
for node in ast.walk(ast.parse(open(collect.__file__, encoding="utf-8").read())):
    if isinstance(node, ast.Call) and getattr(node.func, "value", None) is not None and \
            getattr(node.func.value, "id", "") == "re" and isinstance(node.args[0], ast.Constant):
        found.setdefault(node.args[0].value, re.compile(node.args[0].value))
# Those that repeat a group with alternatives.
found = [p for text, p in found.items() if "|" in text and re.search(r"[)][*+{]", text)]
assert collect.PLAIN in found and collect.LINE in found and len(found) > 5
units = [a + b for a, b in itertools.product(
    ["", *"&>|;<(){}[]$#:=-!@?*", '"', "'", "`", chr(92), " ", "a", "if a;"], repeat=2) if a + b]
for p in found:
    for unit in units:
        for start, end in (("", ""), ("a ", "("), ("a", chr(92)), ('"', "x")):
            line = start + unit * (80 // len(unit)) + end
            p.match(line)
            p.search(line)
for unit in units:
    collect.PLAIN.match("a " + unit * 1500 + "(")
    collect.LINE.match("a " + unit * 1500 + chr(92))
print(len(found))
"""


def test_no_pattern_takes_long_over_a_hostile_line():
    """In a process of its own: a pattern that tries every way cannot be stopped from inside."""
    done = subprocess.run([sys.executable, "-B", "-c", HOSTILE, str(Path(collect.__file__).parent)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert done.returncode == 0, done.stderr.decode()


def audited(tmp_path, text):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_bytes(text.encode("utf-8"))
    ctx = {"repo": tmp_path, "files": [".github/workflows/ci.yml"]}
    return [(i["claim"], i["source"]) for i in collect.ci_config(ctx)["items"]]


def test_the_audit_says_what_is_disabled_and_what_may_not_run(tmp_path):
    said = audited(tmp_path, with_if(job="false", step="always()") +
                   "      - run: npm test || true\n        if: github.ref == 'x'\n")
    at = ".github/workflows/ci.yml:%d"
    assert ("job a is disabled (`if: false`): its commands never run and are not counted",
            at % 5) in said
    assert ("may not run `npm test || true` (job b)", at % 14) in said
    assert ("soft-fail command `npm test || true`", at % 14) in said
    assert ("runs `echo last` (job b)", at % 13) in said


@pytest.mark.parametrize("text, told", [
    (on("${{ matrix.os }}"), [7, 8]), (on("windows-latest"), [7, 8]),
    (on("self-hosted", job="pwsh"), [10, 11]), (on("ubuntu-latest"), []),
    (on("self-hosted", shell="bash"), []),
    (on("self-hosted").replace("- run:", "- if: inputs.a\n        run:"), []),
])
def test_the_audit_names_the_fix_for_a_shell_that_is_not_known(tmp_path, text, told):
    said = [claim for claim, _ in audited(tmp_path, text) if "`shell: bash`" in claim]
    assert said == (["the shell is not known to be bash or sh at lines %s, so these may not run: a "
                     "bash script on such a runner needs `shell: bash`" % ", ".join(
                         map(str, told))] if told else [])


@pytest.mark.parametrize("text, reads", [
    (STEPS + "      - run: python scripts/pr_body_lint.py -\n", True),
    (STEPS + "      # - run: python scripts/pr_body_lint.py -\n      - run: true\n", False),
    (with_if(job="false").replace(GATE, "python scripts/pr_body_lint.py -"), False),
    (STEPS + "      - uses: x/y@v1\n        with:\n          body: |\n"
             "            ## Proof\n", True),
], ids=["runs", "comment", "disabled", "heading-in-a-text"])
def test_a_pr_body_lint_that_never_runs_is_not_listed(tmp_path, text, reads):
    ctx = {"repo": tmp_path, "files": [], "links": [],
           "workflows": {"w.yml": collect.parse_workflow(text)}}
    (tmp_path / "w.yml").write_bytes(text.encode("utf-8"))
    assert collect.proof_rules(ctx)["data"]["pr_body_lint"] == (["w.yml"] if reads else [])


# ----- the rule, held against bash and a YAML parser ------------------------------------------

# Lines of made-up scripts. Each @ becomes a command that makes a file of its own when it runs.
PIECES = """@
@
  @
# @
true # @
@ # a
true;# @
echo a#b '# c' "d # e" ${x#y}; @
@; @
@ | cat
X=1 @
true && @
false && @
true || @
set -u
if [ a = b ]; then @; fi; @
if [ a = b ]; then set -- a; @; fi
if [ a = a ]; then @; exit 0; fi
if [ a = a ]; then if [ b = b ]; then @; fi
[ a = a ]; @
: @
: "$(@)"
: '
'; @
echo "
"
'
echo it\\'s # @
echo $'a\\'b' # @
echo $'a\\'' # '; @
echo "${{ x }}"; @
# ${{ x }} @
echo a # ${{ x }} @
echo '${{ x }}'
echo "$(echo "a # @")"
echo "$(date) # b"; @
echo ${x:-
echo ${x% # }; @
}
$(@)
`@`
echo a \\
\\
echo \\ # @
echo a\u00a0# b; @
echo a \u2003#b; @
\u00a0# a; @
true # \u00a0@
\u2003@
cat <<EOF
cat <<'EOF'
cat <<-EOF
cat <<EOF.x
cat <<'E F' > notes
cat <<'EOF' |
cat > x.sh <<EOF
bash <<EOF
EOF
  EOF
EOF.x
E F
# $(@)
bash
bash x.sh
<# a
#>
echo $((1<<2)); @
if false; then
if true; then
else
fi
f() {
( @ )
{ @
}
f
while false; do
done
case a in b)
;;
esac
exit 0
e"x"it 0
command exit 0
Y=exit
$Y 0
set -n
[[ a == @(a|b # @
echo a |
exec true
return 0""".split("\n")
CONDS = ["", "", "", "true", "false", "${{ false }}", "|\n          ${{ false }}", "always()",
         "false\n          || true", "'!(true && false && true)'"]
FALSE = (False, "${{ false }}")  # of those, as a YAML parser reads them
OPEN = ["name: %sx\n%sif: false\n%sy%s", "name: %sx\n%ssteps: # a\n%s- run: b%s",
        "name: [%sx ]%s\n%s  , y]%s"]
CAT = "{shell: 'cat {0}'}"
DEFAULTS = [""] * 30 + ["defaults: {run: %s}\n" % CAT, "defaults:\n@  run: %s\n" % CAT,
            "defaults:\n@  run:\n@    shell: cat {0}\n", "defaults:\n@  run:\n@    shell: bash\n",
            "defaults: {run:\n@  %s}\n" % CAT]


RUNNERS = ["ubuntu-latest"] * 8 + ["macos-14", "windows-latest", "${{ matrix.os }}", "self-hosted"]
SHELLS = [""] * 16 + ["bash", "bash", "sh", "pwsh", "cat {0}"]
FILLED = ["a", "a' ", "\ntrue ", "\nexit 0\n", '"; exit 0; "']  # what an expression may become


def made_up(rng):
    """A workflow of a few jobs and steps. Each command that makes a file is `echo >m<number>`."""
    marks = itertools.count()

    def script():
        plain = rng.choices(PIECES[:15], k=rng.randint(0, 3))
        lines = []
        for piece in plain + rng.choices(PIECES, k=rng.randint(1, 6)):
            while "@" in piece.replace("@(a", ""):
                at = piece.rindex("@")
                piece = piece[:at] + "echo >m%d" % next(marks) + piece[at + 1:]
            lines.append(piece)
        return lines

    def quoted(column):
        quote = rng.choice(["'", '"'])
        form = rng.choice(OPEN)
        return form % ((quote, quote, column, "") if form == OPEN[2] else
                       (quote, column, column, quote))

    def flow_step():
        cond = rng.choice(["", ", if: false", ", if: true"])
        return "{%srun: %s%s}" % (rng.choice(["", "name: a,\n         "]),
                                 json.dumps("\n".join(script())), cond)

    def step():
        if rng.random() < 0.1:
            return "      - %s\n" % flow_step()
        lines, cond = script(), rng.choice(CONDS)
        style = rng.choice(["|", "|", "|", ">", "|-", "json", "single", "plain"])
        if style == "json":
            run = json.dumps("\n".join(lines))
        elif style == "single" or style == "plain" and not lines[0][:1].isalpha():
            run = "'%s'" % lines[0].replace("'", "''")
        elif style == "plain":
            run = "\n            ".join(lines)
        else:
            run = style + "\n" + "\n".join("          " + line for line in ["true"] + lines)
        keys = ["run: " + run] + (["if: " + cond] if cond else [])
        shell = rng.choice(SHELLS)
        keys += ["shell: " + shell] if shell else []
        if rng.random() < 0.1:
            keys.append(quoted(" " * 8))
        rng.shuffle(keys)
        dash = rng.choice(["      - ", "      - ", "      -\n        "])
        return dash + "\n        ".join(keys) + "\n"

    text = "on: push\n" + rng.choice(DEFAULTS).replace("@", "") + "jobs:\n"
    for name in "abc"[:rng.randint(1, 3)]:
        if rng.random() < 0.1:
            text += "  %s: {runs-on: ubuntu-latest, steps: [%s]}\n" % (name, flow_step())
            continue
        keys = [rng.choice(DEFAULTS).replace("@", " " * 4),
                "runs-on: %s\n" % rng.choice(RUNNERS)]
        keys += [quoted(" " * 4) + "\n"] if rng.random() < 0.1 else []
        keys += ["if: %s\n" % rng.choice(["true", "false", "${{ false }}"])] * (rng.random() < 0.2)
        steps = "steps:\n" + "".join(step() for _ in range(rng.randint(1, 3)))
        keys += ["steps: [%s]\n" % flow_step() if rng.random() < 0.1 else steps]
        rng.shuffle(keys)
        text += "  %s:\n" % name + "".join("    " + key for key in keys if key)
    return text


def bash():
    """bash, on Windows the one that comes with git: another on PATH may start a Linux."""
    if os.name != "nt":
        return "bash"
    folder = Path(shutil.which("git")).resolve()
    return str(next(p / "bin" / "bash.exe" for p in folder.parents
                    if (p / "bin" / "bash.exe").is_file()))


def check_rule(seed, folder):
    """Nothing that bash runs is left out, and nothing that it does not run counts as running.
    Without `-e`, with which GitHub starts bash: a command that fails there makes the job red."""
    text = made_up(random.Random(seed))
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return 0  # no such workflow

    def default(level):
        return ((level.get("defaults") or {}).get("run") or {}).get("shell")
    ran, whole, never = set(), set(), set()
    for name, job in data["jobs"].items():
        for i, step in enumerate(job["steps"]):
            if job.get("if") in FALSE or step.get("if") in FALSE:
                continue
            script = str(step.get("run", ""))
            shell = step.get("shell") or default(job) or default(data) or (
                "bash" if re.match("ubuntu|macos", str(job.get("runs-on"))) else "unknown")
            if shell not in ("bash", "sh"):
                whole.update(int(m) for m in re.findall(r">m(\d+)", script))
                continue
            for k, filled in enumerate(FILLED if "${{" in script else [""]):
                where = folder / ("%d-%s-%d-%d" % (seed, name, i, k))
                where.mkdir()
                (where / "script").write_bytes(re.sub(
                    r"\$\{\{.*?\}\}", lambda _: filled, script).encode("utf-8"))
                program = str(Path(bash()).with_name(Path(bash()).name.replace("bash", shell)))
                subprocess.run([program, "script"], cwd=str(where),
                               env=dict(os.environ, x="1"), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                made = {int(p.name[1:]) for p in where.glob("m*")}
                ran |= made
                # What does not run with every text does not surely run.
                never |= {int(m) for m in re.findall(r">m(\d+)", script)} - made
    facts = collect.parse_workflow(text)
    found = {int(m): n in facts["unclear"] for n, _, cmd in facts["runs"]
             for m in re.findall(r">m(\d+)", cmd)}
    for n in facts["unclear"]:  # a listed command is cut to a length
        found.update((int(m), True) for m in re.findall(r">m(\d+)", text.split("\n")[n - 1]))
    assert not ran - set(found), "left out though it ran (seed %d):\n%s" % (seed, text)
    surely = {m for m, unclear in found.items() if not unclear}
    assert not surely & never and not surely - ran, \
        "counted though it did not run (seed %d):\n%s" % (seed, text)
    assert whole <= set(found) - surely, "left out or counted (seed %d):\n%s" % (seed, text)
    return len(surely)


def test_the_three_states_agree_with_bash(tmp_path):
    assert sum(check_rule(seed, tmp_path) for seed in range(250)) > 50
