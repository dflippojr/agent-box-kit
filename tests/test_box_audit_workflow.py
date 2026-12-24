"""box-audit's workflow reader (collect.parse_workflow) against a real YAML parser. The script is
stdlib-only and line-based, so these tests hold it to PyYAML's reading of the triggers and job
names: for this repo's workflows, box-bootstrap's workflow templates and a synthetic corpus
(tests/fixtures/box_audit/workflows), and for each of them re-indented by 2, 4 and 8 spaces."""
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
STEPS = "on: push\njobs:\n  a:\n    steps:\n"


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
    block("|", "echo $'don\\'t # a'; X=1 " + GATE + " 2>&1 | tee log"),
    block("|", "set -euo pipefail", "npm ci || true", 'if [ "$A" = b ]; then set -- c; fi',
          'echo "at $(date)" >> notes', GATE),
    STEPS + "      - run: %s # a note\n" % GATE,
    STEPS + "      - run: \"echo '# a'; %s\"\n" % GATE,
    STEPS + "      - run: %s\n        shell: bash\n" % GATE,
], ids=["literal", "folded", "comments", "hashes", "ansi-quote", "lines-before", "one-line",
        "one-line-quoted", "shell"])
def test_a_plain_command_runs(text):
    assert state(text) == "runs"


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
    STEPS + "      - run: %s\n        <<: *other\n" % GATE,
], ids=["folded-comment", "colon", "colon-substitution", "colon-string", "remark-in-a-string",
        "remark", "text-substitution", "text-piped", "text-to-a-script", "text-indented-end",
        "text-dotted-end", "text-spaced-end", "text-digit-end", "text-comment", "after-exit",
        "after-a-branch-with-exit", "one-line-branch", "branch", "and", "continued",
        "escaped-space", "value-over-lines", "value-below", "yaml-escape", "shell",
        "default-shell", "text-of-an-input", "bare-dash", "bare-dash-if", "merged-keys"])
def test_what_is_not_plain_may_run(text):
    assert state(text) == "unclear"


def with_if(job="", step="", before=False):
    cond = "        if: %s\n" % step if step else ""
    first = "      - if: %s\n        run: %s\n" % (step, GATE) if before else \
        "      - run: %s\n%s" % (GATE, cond)
    return ("on: push\njobs:\n  a:\n%s    steps:\n%s      - run: echo next\n"
            "  b:\n    steps:\n      - run: echo last\n" % (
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
                                  "X=1 ", "a   ", "if a; then ", "${{ a", '"$(a', "a | (", "\\"])
def test_a_long_script_is_read_in_linear_time(line):
    start = time.perf_counter()
    collect.parse_workflow(block(">", *[line] * 40000))
    collect.parse_workflow(block("|", *[line] * 40000))
    collect.parse_workflow(block("|", line * 40000))
    assert time.perf_counter() - start < 10  # about a second; a rescan per line takes minutes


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
            at % 4) in said
    assert ("may not run `npm test || true` (job b)", at % 12) in said
    assert ("soft-fail command `npm test || true`", at % 12) in said
    assert ("runs `echo last` (job b)", at % 11) in said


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
echo "$(echo "a # @")"
echo "$(date) # b"; @
echo ${x:-
echo ${x/ # }; @
}
$(@)
`@`
echo a \\
\\
echo \\ # @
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
TRUTH = [("", True), ("", True), ("", True), ("true", True), ("false", False),
         ("${{ false }}", False), ("|\n          ${{ false }}", True), ("always()", True),
         ("false\n          || true", True), ("'!(true && false && true)'", True)]


def made_up(rng):
    """A workflow of a few steps as [(marks, whether its condition is true)] and its text."""
    text, steps, mark = STEPS, [], 0
    for _ in range(rng.randint(1, 3)):
        lines, marks = [], []
        plain = rng.choices(PIECES[:15], k=rng.randint(0, 3))
        for piece in plain + rng.choices(PIECES, k=rng.randint(1, 6)):
            while "@" in piece.replace("@(a", ""):
                at = piece.rindex("@")
                piece = piece[:at] + "echo >m%d" % mark + piece[at + 1:]
                marks.append(mark)
                mark += 1
            lines.append(piece)
        cond, true = rng.choice(TRUTH)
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
        rng.shuffle(keys)
        dash = rng.choice(["      - ", "      - ", "      -\n        "])
        text += dash + "\n        ".join(keys) + "\n"
        steps.append((marks, true))
    return text, steps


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
    text, steps = made_up(random.Random(seed))
    try:
        parsed = yaml.safe_load(text)["jobs"]["a"]["steps"]
    except yaml.YAMLError:
        return 0  # no such workflow
    ran = set()
    for i, (step, (marks, true)) in enumerate(zip(parsed, steps)):
        where = folder / ("%d-%d" % (seed, i))
        where.mkdir()
        (where / "script").write_bytes(str(step["run"]).encode("utf-8"))
        if true:
            subprocess.run([bash(), "--noprofile", "--norc", "script"], cwd=str(where),
                           env=dict(os.environ, x="1"), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        ran.update(m for m in marks if (where / ("m%d" % m)).exists())
    facts = collect.parse_workflow(text)
    found = {int(m): n in facts["unclear"] for n, _, cmd in facts["runs"]
             for m in re.findall(r">m(\d+)", cmd)}
    assert not ran - set(found), "left out though it ran (seed %d):\n%s" % (seed, text)
    surely = {m for m, unclear in found.items() if not unclear}
    assert not surely - ran, "counted though it did not run (seed %d):\n%s" % (seed, text)
    return len(surely)


def test_the_three_states_agree_with_bash(tmp_path):
    assert sum(check_rule(seed, tmp_path) for seed in range(250)) > 50
