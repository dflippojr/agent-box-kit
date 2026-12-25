"""What box-bootstrap takes as proof that a gate or a pull request check runs: `present()` on
workflows and ready scripts, with the facts box-audit's own reader gives for them. The one rule is
the text of `not_proven()` in bootstrap.py; every case here is that rule met, or one part of it
not met and the reason that is given."""
import random
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "box" / "skills"
TEMPLATES = SKILLS / "box-bootstrap" / "templates"
sys.path[:0] = [str(SKILLS / "box-audit" / "scripts"), str(SKILLS / "box-bootstrap" / "scripts")]

import bootstrap  # noqa: E402
import collect  # noqa: E402

GATE = "python scripts/check.py"
CHECKS = ("tamper_guard", "pr_body_lint")


def template(name, base="main"):
    return bootstrap.render(name, {"DEFAULT_BRANCH": base})


def judged(folder, workflow=None, ready=None, base="main"):
    """{item: (proven?, reason)} for a repo with one workflow, or with ready scripts by name."""
    ready = ready or {}
    files = {"scripts/" + name: text for name, text in ready.items()}
    if workflow is not None:
        files[".github/workflows/ci.yml"] = workflow
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(text.encode("utf-8"))
    data = {"ci_config": {"workflows": {rel: collect.parse_workflow(collect.read(folder, rel))
                                        for rel in files if rel.endswith(".yml")},
                          "local_gate": []},
            "proof_rules": {}, "protection": {"ready_scripts": sorted(files) if ready else []}}
    kind = "elsewhere" if ready else "github"
    return bootstrap.present(
        folder, {"mechanisms": {"required_checks": kind, "tamper_guard_lint": kind}},
        {"collectors": [{"name": name, "data": held} for name, held in data.items()]}, base)


def changed(name, *edits):
    text = template(name)
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    return text


# ----- what is proof ------------------------------------------------------------------------

@pytest.mark.parametrize("base", ["main", "release/2.x", "1.10", "on", "a,b", "#1", 'a"b', "it's"])
def test_the_kits_own_templates_prove_their_gates(tmp_path, base):
    assert judged(tmp_path / "a", template("github/gate.yml", base), base=base)["gate"][0]
    checks = judged(tmp_path / "b", template("github/pr-checks.yml", base), base=base)
    ready = judged(tmp_path / "c", ready={"ready.py": template("neutral/ready.py", base)},
                   base=base)
    assert all(checks[key][0] for key in CHECKS)
    assert all(ready[key][0] for key in ("gate",) + CHECKS)


@pytest.mark.parametrize("edits", [
    [(GATE, "python3 scripts/check.py")], [(GATE, "python3.12 -B scripts/check.py  # the gate")],
    [(GATE, "./scripts/check.py")], [(GATE, "'%s'" % GATE)],
    [("run: " + GATE, "run: |\n          # the gate\n          set -euo pipefail\n\n          "
      + GATE + "\n          echo done")],
    [("run: " + GATE, "continue-on-error: false\n        run: " + GATE)],
    [("run: " + GATE, "shell: bash\n        env:\n          FORCE_COLOR: 1\n        run: " + GATE),
     ("ubuntu-latest", "${{ matrix.os }}\n    strategy:\n      fail-fast: false\n      matrix:\n"
      "        os: [ubuntu-latest, windows-latest]")],
    [("jobs:", "defaults:\n  run:\n    shell: bash\n\njobs:")],
    [("jobs:", "env:\n  PYTHONUNBUFFERED: '1'\n  GH_TOKEN: ${{ github.token }}\n\njobs:")],
    [("jobs:", "env:\n  CI: 1\n  PYTHON_VERSION: '3.12'\n  PIP_CACHE_DIR: a\n  UV_CACHE_DIR: b\n"
      "  DATABASE_URL: sqlite://\n\njobs:")],
    [("on:\n", "'on':\n")], [("# The merge gate", "\ufeff# The merge gate")],
    [("branches: [main]", "branches:\n      - main")], [("branches: [main]", "")],
    [("cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
      "cancel-in-progress: false  # never")],
    [("cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
      "cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}")],
    [("  pull_request:\n", "  pull_request:\n  workflow_dispatch:\n")],
    [("jobs:", "jobs:\n  other:\n    needs: gate\n    continue-on-error: true\n"
      "    runs-on: [self-hosted, big]\n    steps:\n      - run: echo other\n"
      "        with: {a: 1}")],
])
def test_a_gate_that_meets_every_part_is_proven(tmp_path, edits):
    ok, why = judged(tmp_path, changed("github/gate.yml", *edits))["gate"]
    assert ok, why


@pytest.mark.parametrize("events", ["[push, pull_request]", "[ push , pull_request, ]"])
def test_a_list_of_events_is_read(tmp_path, events):
    text = "on: " + events + "\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n" \
           "      - uses: actions/checkout@v4\n      - run: %s\n" % GATE
    assert judged(tmp_path, text)["gate"][0]


def test_the_pull_request_checks_may_run_from_the_base_branch(tmp_path):
    out = judged(tmp_path, changed("github/pr-checks.yml",
                                   ("  pull_request:\n", "  pull_request_target:\n")))
    assert all(out[key][0] for key in CHECKS)


# ----- what is not, and why -----------------------------------------------------------------

NAMED = "named, but not run"
STEP = [
    ("chmod +x scripts/check.py", NAMED), ("'echo \"next: %s\"'" % GATE, NAMED),
    ("cat scripts/check.py", NAMED), ("python -m py_compile scripts/check.py", NAMED),
    ("python -c scripts/check.py", NAMED), ("python -V scripts/check.py", NAMED),
    ("python other/scripts/check.py", NAMED), ("python scripts/check.pyc", NAMED),
    (GATE + " --help", "`--help` behind it"), (GATE + " | tee log", "`| tee log` behind it"),
    (GATE + "; true", "`; true` behind it"),
    ("true; " + GATE, "`true;` before it"),
    ("|\n          set +e\n          " + GATE, "`set +e` before it"),
    ("|\n          cd docs\n          " + GATE, "`cd docs` before it"),
    ("|\n          PATH=here\n          " + GATE, "`PATH=here` before it"),
]


@pytest.mark.parametrize("run, why", STEP, ids=[run for run, _ in STEP])
def test_a_command_that_is_not_the_gate_alone_is_no_proof(tmp_path, run, why):
    ok, said = judged(tmp_path, changed("github/gate.yml", (GATE, run)))["gate"]
    line = template("github/gate.yml").split("\n").index("        run: " + GATE) + 1
    assert not ok and "not proven: .github/workflows/ci.yml:%d (" % (
        line + run.count("\n")) in said
    assert why in said


STEP_KEY, JOB_KEY = "      - name: Gate\n", "    runs-on: ubuntu-latest\n"
CANCEL = "cancel-in-progress: ${{ github.event_name == 'pull_request' }}"
NOT_MAIN = "cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}"
GROUP = template("github/gate.yml").split("concurrency:\n")[1].split("\n")[0]
OWN = "%s\n  %s" % (GROUP, CANCEL)


OWN_GROUPS = [
    "ci-${{ github.sha }}", "${{github.run_id}}",
    "ci-${{ github.event.pull_request.number || github.sha }}",
    "ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}"]


@pytest.mark.parametrize("group", OWN_GROUPS)
@pytest.mark.parametrize("cancel", ["", "\n  cancel-in-progress: false", "\n  " + CANCEL,
                                    "\n  " + NOT_MAIN.replace("{{ ", "{{").replace(" }}", "}}")])
def test_every_run_on_the_default_branch_has_a_group_of_its_own(tmp_path, group, cancel):
    ok, why = judged(tmp_path / "a", changed("github/gate.yml", (
        OWN, "  group: %s%s" % (group, cancel))))["gate"]
    assert ok, why
    ok, why = judged(tmp_path / "b", changed("github/gate.yml", (
        "concurrency:\n" + OWN, "concurrency: " + group)))["gate"]
    assert ok, why


@pytest.mark.parametrize("group", [
    "ci", "${{ github.workflow }}", "ci-${{ github.ref_type }}", "github.sha", "",
    "${{ github.workflow || github.sha }}", "${{ github.sha == 'x' }}", "ci-${{ github.ref }}",
    "${{ github.ref_name }}", "${{ github.event.pull_request.number || github.ref }}",
    "${{ github.head_ref || github.run_id }}", "\"${{ 'a${{ github.sha }}' }}\"",
    "\"${{ 'a' }} }} ${{ github.sha }}\"", "\"${{ x ${{ github.sha }}\""])
@pytest.mark.parametrize("cancel", ["", "\n  cancel-in-progress: false", "\n  " + CANCEL,
                                    "\n  " + NOT_MAIN])
def test_a_group_that_runs_on_the_default_branch_may_share_is_no_proof(tmp_path, group, cancel):
    """A run that waits in a group is replaced by the next one, whatever cancel-in-progress says."""
    texts = [changed("github/gate.yml", (OWN, "  group: %s%s" % (group, cancel)))]
    texts += [changed("github/gate.yml", ("concurrency:\n" + OWN, "concurrency: " + group))]
    for n, text in enumerate(texts):
        ok, why = judged(tmp_path / str(n), text)["gate"]
        assert not ok and "on the workflow" in why and "`${{ github.sha }}`" in why


OTHER = "\n  other:\n    runs-on: ubuntu-latest\n    concurrency:%s\n    steps:\n" \
        "      - run: echo x"


@pytest.mark.parametrize("held, proven", [
    (" ci", True), ("\n      group: ci\n      cancel-in-progress: true", True),
    (" gate-${{ github.sha }}", False), (" {group: ci}", False),
    ("\n      group: ${{ github.workflow }}\n      cancel-in-progress: true", False)])
def test_the_groups_of_other_jobs_are_judged_too(tmp_path, held, proven):
    """A group with a fixed name is not the gate's, whose name holds the commit."""
    text = changed("github/gate.yml", ("jobs:", "jobs:" + OTHER % held))
    ok, why = judged(tmp_path, text)["gate"]
    assert ok == proven and (ok or "`concurrency` of another job" in why), why


def test_a_gate_in_no_group_is_not_cancelled_by_another_job(tmp_path):
    ok, why = judged(tmp_path, changed("github/gate.yml", ("concurrency:\n" + OWN, ""), (
        "jobs:", "jobs:" + OTHER % " x-${{ github.ref }}")))["gate"]
    assert ok, why


@pytest.mark.parametrize("edits, why", [
    ([(JOB_KEY, "    if: github.event_name == 'push'\n" + JOB_KEY)],
     "`if: github.event_name == 'push'` on its job"),
    ([(STEP_KEY, STEP_KEY + "        if: inputs.x\n")], "`if: inputs.x` on its step"),
    ([(GATE, "cd . && " + GATE)], "`cd . &&` before it"),
    ([(GATE, GATE + " || true")], "`|| true` behind it"),
    ([("run: " + GATE, "run: |\n          exit 0\n          " + GATE)], "`exit 0` before it"),
    ([("run: " + GATE, "run: |\n          # ${{ github.actor }}\n          " + GATE)],
     "a line before it or a setting around it is not certain"),
    ([("name: gate", "name: gate\nname: gate")], "line 5 is in a form that is not read"),
])
def test_a_command_that_may_not_run_is_given_with_its_cause(tmp_path, edits, why):
    text = changed("github/gate.yml", *edits)
    line = [n for n, held in enumerate(text.split("\n"), 1) if GATE in held and "#" not in held][0]
    ok, said = judged(tmp_path, text)["gate"]
    assert not ok and "found, but it may not run: .github/workflows/ci.yml:%d (" % line in said
    assert why in said


@pytest.mark.parametrize("name", [
    "PYTEST_ADDOPTS", "PYTHONPATH", "PYTHONOPTIMIZE", "LD_PRELOAD", "PATH", "Path", "BASH_ENV",
    "path", "LEVEL"])
@pytest.mark.parametrize("where, old, new", [
    ("its step", STEP_KEY, STEP_KEY + "        env:\n          CI: x\n"),
    ("its job", JOB_KEY, JOB_KEY + "    env:\n      CI: x\n"),
    ("the workflow", "jobs:", "env:\n  CI: x\n\njobs:")])
def test_a_variable_that_is_not_on_the_list_is_no_proof_and_is_named(tmp_path, name, where, old,
                                                                     new):
    ok, why = judged(tmp_path, changed("github/gate.yml", (old, new.replace("CI:", name + ":"))))[
        "gate"]
    assert not ok and "`%s` in `env` on %s" % (name, where) in why


def test_a_long_line_is_judged_whole_or_not_at_all(tmp_path):
    for pad in range(190, 212):
        flags = " -B" * ((pad - 29) // 3)
        run = "python" + flags + " " * (pad - 22 - len(flags)) + "scripts/check.py"
        for behind in (" | tee log", "; true", " --help"):
            assert not judged(tmp_path, changed("github/gate.yml", (GATE, run + behind)))["gate"][0]
        assert pad < 200 or "ci.yml:36 (its line is longer than the audit reads)" in judged(
            tmp_path, changed("github/gate.yml", (GATE, run + " | tee log")))["gate"][1]


@pytest.mark.parametrize("late", ["    if: false\n", "    shell: pwsh\n"])
def test_a_workflow_that_the_audit_reads_in_part_is_no_proof(tmp_path, late):
    text = template("github/gate.yml") + "    # more\n" * (collect.MAX_READ // 11) + late
    ok, why = judged(tmp_path, text)["gate"]
    assert not ok and "longer than %d bytes" % collect.MAX_READ in why


@pytest.mark.parametrize("edits, why", [
    ([(JOB_KEY, "    defaults:\n      run:\n        shell: bash\n")], "a job without `runs-on`"),
    ([("jobs:", "jobs:\n  other:\n    steps:\n      - run: echo x")], "a job without `runs-on`"),
    ([(JOB_KEY, JOB_KEY + "    strategy:\n      matrix:\n        os: []\n")],
     "`strategy` on its job"),
])
def test_a_workflow_that_cannot_start_is_no_proof(tmp_path, edits, why):
    ok, said = judged(tmp_path, changed("github/gate.yml", *edits))["gate"]
    assert not ok and why in said


@pytest.mark.parametrize("old, new", [(JOB_KEY, "    if: false\n" + JOB_KEY),
                                      (STEP_KEY, STEP_KEY + "        if: ${{ false }}\n")])
def test_a_gate_that_is_switched_off_is_named(tmp_path, old, new):
    text = changed("github/gate.yml", (old, new))
    line = text.split("\n").index("        run: " + GATE) + 1
    ok, why = judged(tmp_path, text)["gate"]
    assert not ok and "ci.yml:%d (its `if: false` never lets it run)" % line in why


SETTINGS = [
    (STEP_KEY, STEP_KEY + "        continue-on-error: true\n",
     "`continue-on-error: true` on its step"),
    (STEP_KEY, STEP_KEY + "        continue-on-error: ${{ matrix.soft }}\n",
     "`continue-on-error: ${{ matrix.soft }}` on its step"),
    (STEP_KEY, STEP_KEY + "        working-directory: docs\n",
     "`working-directory: docs` on its step"),
    (STEP_KEY, STEP_KEY + "        env:\n          BASH_ENV: x.sh\n", "`env` on its step"),
    (STEP_KEY, STEP_KEY + "        env: x\n", "`env: x` on its step"),
    (JOB_KEY, JOB_KEY + "    continue-on-error: true # for now\n",
     "`continue-on-error: true` on its job"),
    (JOB_KEY, JOB_KEY + "    needs: lint\n", "`needs: lint` on its job"),
    (JOB_KEY, JOB_KEY + "    shell: bash\n", "`shell: bash` on its job"),
    (STEP_KEY, STEP_KEY + "        outputs: x\n", "`outputs: x` on its step"),
    ("jobs:", "timeout-minutes: 5\n\njobs:", "`timeout-minutes: 5` on the workflow"),
    (JOB_KEY, JOB_KEY + "    container: python\n", "`container: python` on its job"),
    (JOB_KEY, JOB_KEY + "    defaults:\n      run:\n        working-directory: docs\n",
     "`defaults` on its job"),
    (JOB_KEY, JOB_KEY + "    strategy:\n      matrix: ${{ fromJSON(vars.M) }}\n",
     "`strategy` on its job"),
    (JOB_KEY, JOB_KEY + "    strategy:\n      matrix:\n        a: [b]\n        exclude:\n"
     "          - a: b\n", "`strategy` on its job"),
    (JOB_KEY, JOB_KEY + "    concurrency:\n      group: x\n      cancel-in-progress: true\n",
     "`concurrency` on its job"),
    (CANCEL, "cancel-in-progress: true # save time", "`concurrency` on the workflow"),
    (CANCEL, "cancel-in-progress: ${{ true }}", "`concurrency` on the workflow"),
    (CANCEL, "cancel-in-progress: ${{ github.ref != 'refs/heads/dev' }}",
     "`concurrency` on the workflow"),
    ("concurrency:\n" + OWN,
     "concurrency: {group: x, cancel-in-progress: true}",
     "`concurrency: {group: x, cancel-in-progress: true}` on the workflow"),
    ("jobs:", "env:\n  PATH: here\n\njobs:", "`env` on the workflow"),
    ("  push:\n    branches: [main]\n", "", "no `push`"),
    ("  pull_request:\n", "", "no `pull_request`"),
    ("  pull_request:\n", "  pull_request_target:\n", "no `pull_request`"),
    ("  pull_request:\n", "  pull_request:\n    paths: [docs/**]\n",
     "`paths: [docs/**]` on `pull_request`"),
    ("  pull_request:\n", "  pull_request:\n    paths-ignore:\n      - src/**\n",
     "`paths-ignore: [src/**]` on `pull_request`"),
    ("  pull_request:\n", "  pull_request:\n    branches: [main]\n",
     "`branches: [main]` on `pull_request`"),
    ("  pull_request:\n", "  pull_request:\n    types: [closed]\n",
     "`types: [closed]` on `pull_request`"),
    ("branches: [main]", "branches: [dev]", "`branches: [dev]` on `push`"),
    ("branches: [main]", "branches-ignore: [main]", "`branches-ignore: [main]` on `push`"),
    ("branches: [main]", "tags: [main]", "`tags: [main]` on `push`"),
    ("name: gate", "name: 'it''s a gate'", "line 4 is in a form that is not read"),
]


@pytest.mark.parametrize("old, new, why", SETTINGS, ids=[new.strip()[-60:] or why for _, new, why
                                                         in SETTINGS])
def test_a_setting_that_the_rule_does_not_know_is_no_proof(tmp_path, old, new, why):
    ok, said = judged(tmp_path, changed("github/gate.yml", (old, new)))["gate"]
    assert not ok and why in said, said


def test_a_folded_script_is_no_proof(tmp_path):
    ok, said = judged(tmp_path, changed("github/gate.yml", (GATE, ">\n          " + GATE)))["gate"]
    assert not ok and "ci.yml:37 (its step is in a form that is not read)" in said


@pytest.mark.parametrize("old, new", [
    (GATE, GATE + " &"), (GATE, "true && " + GATE), ("name: gate", "name: gate\nname: gate"),
    (GATE, "|\n          set -e +e\n          " + GATE), ("name: gate", "x: &a b")])
def test_a_command_that_the_audit_is_not_sure_of_is_no_proof(tmp_path, old, new):
    ok, said = judged(tmp_path, changed("github/gate.yml", (old, new)))["gate"]
    assert not ok and "found, but it may not run: .github/workflows/ci.yml:" in said


@pytest.mark.parametrize("old, new, why", [
    ("  pull_request:\n", "  workflow_dispatch:\n", "no `pull_request` or `pull_request_target`"),
    ("[opened, edited, synchronize, reopened, labeled, unlabeled]", "[labeled]",
     "`types: [labeled]` on `pull_request`"),
    ("    types:", "    paths: [docs/**]\n    types:", "`paths: [docs/**]` on `pull_request`"),
    ("APPROVED: ${{ contains(github.event.pull_request.labels.*.name, 'gate-change-approved') }}",
     "APPROVED: true", None),
    ("${{ github.event.pull_request.base.sha }}", "HEAD", None),
    ("${{ github.event.pull_request.body }}", "fixed", None),
    ('--base "$BASE_SHA" "$@"', "--help", None),
    ("pr_body_lint.py -", "pr_body_lint.py - || true", None),
])
def test_the_checks_are_proven_only_as_the_kit_runs_them(tmp_path, old, new, why):
    out = judged(tmp_path, changed("github/pr-checks.yml", (old, new)))
    failed = [key for key in CHECKS if not out[key][0]]
    assert failed == (list(CHECKS) if why else [
        "pr_body_lint" if "body" in old else "tamper_guard"])
    for key in failed:
        assert (why or "its `env` and `run` are not those of the kit's pr-checks.yml") in \
            out[key][1] or "may not run" in out[key][1], out[key][1]


def test_scripts_that_are_only_named_prove_nothing(tmp_path):
    text = "on: [push, pull_request]\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n" \
           "      - run: chmod +x scripts/check.py scripts/tamper_guard.py " \
           "scripts/pr_body_lint.py\n"
    out = judged(tmp_path, text)
    for key in ("gate",) + CHECKS:
        assert not out[key][0] and "ci.yml:6 (%s)" % NAMED in out[key][1]


def test_each_mention_is_judged_by_its_own_step(tmp_path):
    """The same command twice in a job: one may not run, the other is allowed to fail."""
    one = STEP_KEY + "        run: " + GATE + "\n"
    text = changed("github/gate.yml", (one, one.replace("        run:", "        if: inputs.x\n"
                                                        "        run:") + one.replace(
        "        run:", "        continue-on-error: true\n        run:")))
    ok, why = judged(tmp_path, text)["gate"]
    assert not ok and "may not run: .github/workflows/ci.yml:" in why
    assert "`continue-on-error: true` on its step" in why


# ----- ready scripts ------------------------------------------------------------------------

@pytest.mark.parametrize("name, text", [
    ("ready.sh", "#!/bin/sh\n# the gate\nset -eu\n\n%s # all of it\n" % GATE),
    ("ready", "#!/usr/bin/env bash\nset -euo pipefail\ncd \"$(dirname \"$0\")/..\"\n%s\n" % GATE),
])
def test_a_shell_script_that_runs_the_gate_is_proof(tmp_path, name, text):
    out = judged(tmp_path, ready={name: text})
    assert out["gate"][0], out["gate"][1]
    assert not out["tamper_guard"][0] and not out["pr_body_lint"][0]


def test_a_shell_script_may_run_all_three(tmp_path):
    text = "set -e\n%s\npython scripts/tamper_guard.py --base main\n" \
           "python scripts/pr_body_lint.py \"$1\"\n" % GATE
    out = judged(tmp_path, ready={"ready.sh": text})
    assert all(out[key][0] for key in ("gate",) + CHECKS), out


@pytest.mark.parametrize("name, text, why", [
    ("ready.sh", GATE + "\n", "ready.sh:1 (no `set -e` before it)"),
    ("ready.sh", "#!/bin/sh -e\n%s\n" % GATE, "ready.sh:2 (no `set -e` before it)"),
    ("ready.sh", "set -e\r\n%s\r\n" % GATE, "ready.sh:2 (the file has carriage returns"),
    ("ready.sh", "# x\rset -e\n%s\n" % GATE, "ready.sh:2 (the file has carriage returns"),
    ("ready.sh", "set -e\nexit 0\n%s\n" % GATE, "ready.sh:3 (`exit 0` before it"),
    ("ready.sh", "set -e\nset +e\n%s\n" % GATE, "ready.sh:3 (`set +e` before it"),
    ("ready.sh", "set -e\necho '%s'\n" % GATE, "ready.sh:2 (%s)" % NAMED),
    ("ready.sh", "set -e\n%s || true\n" % GATE, "ready.sh:2 (`|| true` behind it"),
    ("ready.sh", "set -e\ncat <<X\n%s\nX\n" % GATE, "ready.sh:3 (`cat <<X` before it"),
    ("ready.py", "print('%s')\n" % GATE, "ready.py:1 (not the kit's own scripts/ready.py"),
    ("ready.py", "X = 'scripts/check.py'\n", "ready.py:1 (not the kit's own scripts/ready.py"),
    ("ready.py", "run('scripts/check.py'\n", "ready.py:1 (not the kit's own scripts/ready.py"),
])
def test_a_ready_script_is_proof_only_in_a_form_that_is_known(tmp_path, name, text, why):
    ok, said = judged(tmp_path, ready={name: text})["gate"]
    assert not ok and "no ready script runs scripts/check.py; not proven: scripts/" + why in said


@pytest.mark.parametrize("name, text", [
    ("ready", GATE + "\n"), ("ready", "#!/usr/bin/env node\nrun('scripts/check.py')\n"),
    ("ready.mjs", "// run scripts/check.py\n"), ("ready.cmd", "REM scripts/check.py\n"),
    ("ready.sh", "#!/usr/bin/env python3\nset -e\n%s\n" % GATE)])
def test_a_ready_script_of_another_type_is_not_read(tmp_path, name, text):
    ok, said = judged(tmp_path, ready={name: text})["gate"]
    assert not ok and "; not read: scripts/" + name in said


def test_a_ready_py_counts_only_beside_the_kits_scripts():
    text = template("neutral/ready.py")
    for rel, proven in (("scripts/ready.py", True), ("tools/ready.py", False), ("ready.py", False)):
        (_, why), = bootstrap.ready_doubts(rel, text, bootstrap.GATE, "main")
        assert (why is None) == proven and (proven or "scripts/ready.py" in why)


def test_a_ready_py_that_was_edited_is_no_proof(tmp_path):
    text = template("neutral/ready.py")
    edited = text.replace('    if not step("gate"', '    if False and not step("gate"')
    assert edited != text
    out = judged(tmp_path, ready={"ready.py": edited})
    assert not any(out[key][0] for key in ("gate",) + CHECKS)


# ----- the reader ---------------------------------------------------------------------------

def same(read, parsed):
    """Whether what was read is what a YAML parser reads; a value that was not read says so."""
    if isinstance(read, bootstrap.NotKnown):
        return True
    if isinstance(read, dict):
        return isinstance(parsed, dict) and list(read) == list(parsed) and all(
            same(read[key], parsed[key]) for key in read)
    if isinstance(read, list):
        return isinstance(parsed, list) and len(read) == len(parsed) and all(
            map(same, read, parsed))
    return read == parsed


@pytest.mark.parametrize("path", sorted((ROOT / ".github/workflows").glob("*.yml")) +
                         sorted((TEMPLATES / "github").glob("*.yml")), ids=lambda p: p.name)
def test_the_kits_workflows_are_read_as_a_yaml_parser_reads_them(path):
    text = path.read_text(encoding="utf-8").replace("@@DEFAULT_BRANCH@@", "main")
    assert same(bootstrap.read_yaml(text), yaml.load(text, Loader=yaml.BaseLoader))


PARTS = ["a:", "b:", "a: x", "b: 'x # y'", 'c: "x"', "c: x # y", "d: [x, y]", "d: {a: b}", "a: |",
         "b: >-", "- x", "- a: x", "- b:", "-", "- - x", "# note", "", "x", "a:x", "a: b: c",
         "'a': x", "a: 'it''s'", 'a: "\\n"', "a: &x y", "a: *x", "a: [x,", "y]", "a: 1.10",
         "- 1.10", "---", "a: -", "a: - x", "a: x y", "b:  x  ", "a: !x y", "? a", ": x", "a: ''",
         "<<: x", "c: #x", "d: [on, 'x']", "a: x#y", '\tb: x', 'a:\tx', 'a: x\t# y', "- # x",
         "...", "a: |2", "%x", "- {a: b}", "- 'x'"]


def test_what_is_read_agrees_with_a_yaml_parser():
    rand, read = random.Random(1), 0
    for _ in range(40000):
        text = "\n".join(" " * rand.choice((0, 0, 2, 2, 4, 3)) + rand.choice(PARTS)
                         for _ in range(rand.randint(1, 6))) + "\n"
        try:
            tree = bootstrap.read_yaml(text)
        except bootstrap.NotRead:
            continue
        read += 1
        assert same(tree, yaml.load(text, Loader=yaml.BaseLoader)), text
    assert read > 1000


def test_no_line_takes_long():
    """Each of these has a run that a pattern could try at every place in it."""
    n = 100000
    start = time.time()
    for held in ("x" + " " * n + "x", "[" + " " * n + "x", "['a'" + " " * n + "x]", "|" + " " * n +
                 "x", "'a'" + " " * n + "x", "{'a'" + " " * n + "#", "x" + " #" * n, "[" + " ," * n,
                 "[" + "'a' " * n, '"' + '\\"' * n, "{" + "''" * n, "x:" * n):
        for text in ("a: %s\n" % held, "a:\n  - %s\n" % held):
            try:
                bootstrap.read_yaml(text)
            except bootstrap.NotRead:
                pass
    for held in (GATE + " " * n + "x", GATE + " \t" * n + "x", "; " * n + GATE,
                 "python" + " -B" * n, ";" + " " * n + "x " + GATE,
                 "set -" + "eux" * n + "!\n" + GATE):
        bootstrap.ready_doubts("scripts/ready.sh", "set -e\n%s\n" % held, bootstrap.GATE, "main")
    assert time.time() - start < 5


def test_a_script_named_on_very_many_lines_is_judged_soon(tmp_path):
    start = time.time()
    many = "needs: x\n        run: |" + ("\n          " + GATE) * 5000
    ok, why = judged(tmp_path, changed("github/gate.yml", ("run: " + GATE, many)))["gate"]
    assert not ok and "only the first 20 mentions are judged" in why and time.time() - start < 5


@pytest.mark.parametrize("held", ["[,x]", "[x,,y]", "[x, ,y]", "[ , x]", "[,]", "[x,,]",
                                  "{>x}", "{a: *b}"])
def test_what_yaml_does_not_allow_on_a_line_is_not_read(held):
    with pytest.raises(bootstrap.NotRead):
        bootstrap.read_yaml("a: %s\n" % held)


def test_the_limits_are_the_audits_own():
    long = "x" * (bootstrap.AUDIT_COMMAND + 1)
    facts = collect.parse_workflow("jobs:\n  a:\n    steps:\n      - run: %s\n" % long)
    assert [len(cmd) for _, _, cmd in facts["runs"]] == [bootstrap.AUDIT_COMMAND]
    assert bootstrap.AUDIT_FILE == collect.MAX_READ


@pytest.mark.parametrize("line,key,value", [
    ("a:", "a", None), ("a: ", "a", ""), ("a:   ", "a", ""), ("a:  x ", "a", "x "),
    ("'on': [push]", "'on'", "[push]"), ("a-b.c: # x", "a-b.c", "# x")])
def test_a_line_with_a_key_is_split_into_key_and_value(line, key, value):
    assert bootstrap.ENTRY.match(line).groups() == (key, value)


def test_a_line_break_behind_many_spaces_takes_no_long_time():
    start = time.time()
    assert not bootstrap.ENTRY.match("a:" + " " * 30000 + "\nx")
    assert time.time() - start < 1


@pytest.mark.parametrize("held,value", [
    ("x # y", "x"), ("x   # y # z", "x"), ("x#y", "x#y"), ("x#y #z", "x#y"), ("x", "x")])
def test_a_comment_begins_at_a_space_and_a_number_sign(held, value):
    assert bootstrap.read_yaml("a: %s\n" % held) == {"a": value}


@pytest.mark.parametrize("behind,proof", [
    (" # x", True), ("\t# x", True), (" \t # x # y", True), (" #x", True), ("#x", False)])
def test_a_comment_behind_a_command_of_a_ready_script(tmp_path, behind, proof):
    text = "set -e\npython scripts/check.py%s\n" % behind
    assert judged(tmp_path, ready={"ready.sh": text})["gate"][0] is proof


def test_a_file_that_nests_too_deeply_is_not_read():
    text = "".join(" " * n + "a:\n" for n in range(3000))
    with pytest.raises(bootstrap.NotRead):
        bootstrap.read_yaml(text)
