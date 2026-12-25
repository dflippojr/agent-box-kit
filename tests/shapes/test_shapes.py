"""box-bootstrap and box-audit on many kinds of repository (issue #108). shapes.py makes them in
a temp folder, with HOME and the git config there too. test_a_shape puts each one through the
whole trip: audit, bootstrap, bootstrap again, audit again, undo. The tests after it pin what one
shape showed to be wrong. box-audit's judge is not run.

Not covered here: Windows leaves out the shapes marked `posix`, and no shape can show a file
system that ignores case (macOS, Windows) or a checkout owned by another user."""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

KIT = Path(__file__).resolve().parents[2]
BOOTSTRAP = KIT / "box" / "skills" / "box-bootstrap" / "scripts" / "bootstrap.py"
AUDIT = KIT / "box" / "skills" / "box-audit" / "scripts" / "audit.py"
sys.path[:0] = [str(AUDIT.parent), str(BOOTSTRAP.parent)]

import audit as audit_script  # noqa: E402
import bootstrap as bootstrap_script  # noqa: E402
import collect  # noqa: E402
import shapes  # noqa: E402

DOCS = {"docs/%s.md" % n for n in ("README", "architecture", "data-model", "runtime", "testing")}
BRANCH = "refs/heads/box-bootstrap"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    env = shapes.make_home(tmp_path / "home")
    for name in [n for n in os.environ if n not in env]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setenv("USERPROFILE", env["USERPROFILE"])


def make(name, tmp_path):
    folder = tmp_path / "shape"
    folder.mkdir()
    return shapes.SHAPES[name].build(folder)


def script(path, *args, **env):
    p = subprocess.run([sys.executable, "-B", str(path)] + [str(a) for a in args],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                       errors="replace", env=dict(os.environ, **env))
    assert "Traceback" not in p.stderr, p.stderr
    return p


def bootstrap(repo, *args, **env):
    return script(BOOTSTRAP, repo, "--profile", "home", *args, **env)


def audit(repo):
    """What the collectors say: (collector name -> data, all claims as one text)."""
    found = json.loads(json.dumps(collect.collect(repo, no_remote=True), default=list))
    text = "\n".join(i["claim"] for c in found["collectors"] for i in c["items"])
    return dict({c["name"]: c["data"] for c in found["collectors"]}, **{
        "default": found["default_branch"]}), text


def git(repo, *args):
    return shapes.git(repo, *args).decode("utf-8", "surrogateescape")


def missing_paths(repo, found):
    """What the collectors name as a gate, a page or a template though no such file is there."""
    ci, proof = found["ci_config"], found["proof_rules"]
    paths = [src for src, _ in ci["local_gate"]] + list(ci["workflows"]) + ci["other_ci"]
    paths += found["protection"]["ready_scripts"] + list(proof["pr_templates"])
    for key in ("instruction_files", "verify", "instance_contract", "docs"):
        paths += proof[key]
    return [p for p in paths if not (repo / p).is_file()]


def refs(repo):
    return dict(reversed(line.split(" ", 1)) for line in
                git(repo, "for-each-ref", "--format=%(objectname) %(refname)").splitlines())


def files(repo):
    """Every file under repo but git's own, with its bytes' hash and whether it can run."""
    out = {}
    for folder, dirs, names in os.walk(str(repo)):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
            path = os.path.join(folder, name)
            rel = Path(path).relative_to(repo).as_posix()
            if os.path.islink(path):
                out[rel] = os.readlink(path)
            elif name != ".git":
                with open(path, "rb") as f:
                    out[rel] = (hashlib.sha256(f.read()).hexdigest(), os.access(path, os.X_OK))
    return out


def state(repo):
    """Files on disk, what git tracks and calls changed, the refs, and where HEAD is."""
    with open(git(repo, "rev-parse", "--absolute-git-dir").rstrip("\n") + "/HEAD") as f:
        head = f.read()
    return {"files": files(repo), "index": git(repo, "ls-files", "-s", "-t"), "refs": refs(repo),
            "status": git(repo, "status", "--porcelain", "--ignored"), "head": head}


def named(out):
    """The files bootstrap says it wrote."""
    return {name for line in re.findall(r"^Round \d+: .*?; wrote (.+); committed ", out, re.M)
            for name in line.split(", ")}


def undo(repo, out):
    """Run the commands bootstrap printed for undoing its work."""
    line = re.search(r"^To undo: (.+)$", out, re.M)
    for command in re.findall(r"`git ([^`]+)`", line.group(1)) if line else []:
        git(repo, *shlex.split(command))


@pytest.mark.parametrize("name", [s.name for s in shapes.available()])
def test_a_shape(name, tmp_path, capsys):
    def call(main, *args):  # in this process: a new one per call would double the time
        code = main([str(repo)] + [str(a) for a in args])
        return subprocess.CompletedProcess(args, code, *capsys.readouterr())

    def run():
        return call(bootstrap_script.main, "--profile", "home", *shape.args)

    shape, repo = shapes.SHAPES[name], make(name, tmp_path)
    start = state(repo)
    tip = git(repo, "rev-parse", "HEAD").strip() if start["refs"] else None

    assert missing_paths(repo, audit(repo)[0]) == []
    bundle = call(audit_script.main, "--no-remote", "--bundle-only", tmp_path / "bundle")
    assert bundle.returncode == 0, bundle.stderr
    assert state(repo) == start, "the audit changed the repository"

    first = run()
    assert first.returncode == shape.code, first.stdout + first.stderr
    assert shape.says in first.stdout + first.stderr, first.stdout + first.stderr
    after = state(repo)
    changed = {f for f in set(start["files"]) | set(after["files"])
               if start["files"].get(f) != after["files"].get(f)}
    if BRANCH in after["refs"]:
        base = re.search(r"^Branch: created box-bootstrap from ([^\s;]+)", first.stdout, re.M)
        base = git(repo, "rev-parse", "refs/heads/" + base.group(1)).strip()
        # Moving to the default branch may change files too; the output names both ends.
        changed -= set(git(repo, "diff", "--name-only", "-z", tip, base).split("\0"))
        assert {r: c for r, c in after["refs"].items() if r != BRANCH} == start["refs"]
    else:
        assert after == start, "it refused, but not before changing something"
    assert changed <= named(first.stdout), "changed without saying so"
    assert after["status"] == start["status"], "it left changes that are not committed"

    again = run()
    assert again.returncode == shape.code, again.stdout + again.stderr
    assert state(repo) == after, "the second run changed something"

    found, _ = audit(repo)
    assert missing_paths(repo, found) == []
    if shape.code == 0:  # what box-bootstrap's SKILL.md promises for the next audit
        runs = [cmd for wf in found["ci_config"]["workflows"].values() for _, _, cmd in wf["runs"]]
        for gate in ("scripts/check.py", "scripts/tamper_guard.py", "scripts/pr_body_lint.py"):
            assert any(gate in cmd for cmd in runs), gate
        assert ["scripts/check.py"] * 2 in found["ci_config"]["local_gate"]
        assert "python scripts/check.py" in found["proof_rules"]["proof_excerpt"]
        assert DOCS <= set(found["proof_rules"]["docs"])
        assert found["proof_rules"]["verify"] and found["proof_rules"]["instance_contract"]
    assert state(repo) == after, "the audit changed the repository"

    undo(repo, first.stdout)
    assert state(repo) == start, "undoing what it listed does not give the start back"


# ----- what the audit must not claim ---------------------------------------------------------

def test_npm_inits_placeholder_test_is_no_local_gate(tmp_path):
    repo = make("node", tmp_path)
    assert audit(repo)[0]["ci_config"]["local_gate"] == []
    shapes.put(repo, {"package.json": '{"scripts": {"test": "node --test"}}\n'})
    assert audit(repo)[0]["ci_config"]["local_gate"] == [["package.json", "npm run test"]]


def test_a_page_named_like_a_gate_is_no_gate(tmp_path):
    found, text = audit(make("docs-only", tmp_path))
    assert found["ci_config"]["local_gate"] == [] and found["protection"]["ready_scripts"] == []
    assert "no one-command local gate found" in text


def test_a_submodule_named_like_a_gate_is_no_gate(tmp_path):
    found, text = audit(make("submodule", tmp_path))
    assert found["ci_config"]["local_gate"] == []
    assert "1 submodules, not read: ci" in text


def test_tests_and_instructions_of_a_vendored_package_are_not_the_repos(tmp_path):
    repo = make("go", tmp_path)
    found, text = audit(repo)
    assert found["tests"]["files"] == 0 and found["proof_rules"]["instruction_files"] == []
    assert "1 test files of other projects" in text
    # The repo's own tests of its vendors stay its own.
    shapes.put(repo, {"main_test.go": "package main\n", "tests/vendor/bill_test.go": "package x\n"})
    shapes.commit(repo)
    assert audit(repo)[0]["tests"]["files"] == 2


def test_a_shell_comment_in_a_code_block_is_no_proof_section(tmp_path):
    found, text = audit(make("own-setup", tmp_path))
    assert found["proof_rules"]["agents_headings"] == ["# AGENTS.md", "## Layout"]
    assert not found["proof_rules"]["proof_excerpt"]
    assert "AGENTS.md has no section on proof" in text


def test_a_file_that_is_not_on_disk_is_not_counted(tmp_path):
    repo = make("sparse", tmp_path)
    found, text = audit(repo)
    assert found["proof_rules"]["docs"] == []
    assert "1 tracked files are not on disk" in text and "docs/architecture.md" in text


def test_a_repo_without_commits_is_called_one(tmp_path):
    found, text = audit(make("empty", tmp_path))
    assert "no commits yet, on main" in text and "HEAD is  on" not in text
    assert found["default"] == "main"


def test_a_detached_head_is_no_branch(tmp_path):
    found, text = audit(make("detached", tmp_path))
    assert "on a detached HEAD" in text and found["default"] == "main"


def test_a_shallow_clone_is_called_one(tmp_path):
    assert "shallow clone" in audit(make("shallow", tmp_path))[1]


def test_a_byte_order_mark_and_crlf_hide_nothing(tmp_path):
    found, text = audit(make("windows-text", tmp_path))
    assert found["ci_config"]["local_gate"] == [["tools/package.json", "npm run lint"]]
    assert found["proof_rules"]["agents_headings"] == ["# Testing the demo"]
    assert "\r" not in text


def test_an_agents_md_that_cannot_be_read_as_text_is_unknown(tmp_path):
    text = audit(make("utf16", tmp_path))[1]
    assert "AGENTS.md is not text this can read" in text
    assert "has no section on proof" not in text


def test_a_long_agents_md_is_read_to_its_end(tmp_path):
    repo = make("large", tmp_path)
    with open(str(repo / "AGENTS.md"), "ab") as f:
        f.write(b"\n## Proving a change\n\nRun it.\n")
    assert audit(repo)[0]["proof_rules"]["proof_excerpt"] == "## Proving a change\n\nRun it."


def test_a_folder_name_that_ends_in_a_space_is_read(tmp_path):
    if os.name == "nt":  # Windows cannot hold the name, so there is no such checkout to read
        return
    assert audit(make("name-ends-in-space", tmp_path))[0]["tests"]["files"] == 1


# ----- what bootstrap must not do ------------------------------------------------------------

def test_the_gate_workflow_names_the_default_branch_as_text(tmp_path):
    for name, branch in (("numbered-branch", "1.10"), ("develop", "develop")):
        folder = tmp_path / name
        folder.mkdir()
        repo = make(name, folder)
        assert bootstrap(repo).returncode == 0
        data = yaml.safe_load((repo / ".github/workflows/gate.yml").read_text(encoding="utf-8"))
        assert data[True]["push"]["branches"] == [branch]  # YAML 1.1 reads `on` as true


def test_the_verify_skill_keeps_a_project_name_yaml_would_cut(tmp_path):
    repo = make("name-with-hash", tmp_path)
    assert bootstrap(repo).returncode == 0
    text = (repo / ".agents/skills/verify/SKILL.md").read_text(encoding="utf-8")
    assert "App #2 works" in yaml.safe_load(text.split("---\n")[1])["description"]


def test_a_name_the_terminal_cannot_show_is_no_verdict(tmp_path):
    first = bootstrap(make("names", tmp_path), PYTHONIOENCODING="ascii", PYTHONUTF8="0")
    assert first.returncode == 0, first.stderr


def test_a_nested_repository_is_never_written_to(tmp_path):
    repo = make("nested-repo", tmp_path)
    before = files(repo / "docs"), (repo / "docs").stat().st_mtime_ns
    bootstrap(repo)
    assert (files(repo / "docs"), (repo / "docs").stat().st_mtime_ns) == before


def test_a_submodule_that_is_not_checked_out_is_never_written_to(tmp_path):
    repo = make("submodule-docs", tmp_path)
    shapes.git(repo, "submodule", "deinit", "-q", "-f", "docs")
    result = bootstrap(repo)
    assert result.returncode == 3 and "docs is another repository" in result.stderr


def test_a_hard_linked_agents_md_leaves_its_other_name_alone(tmp_path):
    repo = make("hard-link", tmp_path)
    bootstrap(repo)
    assert (repo / "CLAUDE.md").read_bytes() == b"# Notes\n"
    assert (repo / "scripts" / "check.py").is_file()  # the other items were built


def test_an_agents_md_in_small_letters_is_named_as_it_is(tmp_path):
    """On a disk that ignores case, a look at AGENTS.md finds this file too."""
    repo = make("python", tmp_path)
    shapes.put(repo, {"agents.md": "# Notes\n"})
    shapes.commit(repo)
    result = bootstrap(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "agents.md exists, and AGENTS.md would be a second one" in result.stdout
    assert (repo / "agents.md").read_bytes() == b"# Notes\n"


def test_undo_gives_an_existing_branch_its_commit_back(tmp_path):
    for start in ("box-bootstrap", "main"):
        folder = tmp_path / start
        folder.mkdir()
        repo = make("python", folder)
        shapes.git(repo, "branch", "box-bootstrap")
        shapes.git(repo, "switch", "-q", start)
        before = state(repo)
        first = bootstrap(repo)
        assert first.returncode == 0 and state(repo) != before
        undo(repo, first.stdout)
        assert state(repo) == before


def test_a_base_that_is_no_local_branch_is_refused(tmp_path):
    repo = make("clone-dev", tmp_path)
    before = state(repo)
    for base in ("origin/main", "HEAD", git(repo, "rev-parse", "HEAD").strip()):
        result = bootstrap(repo, "--base", base)
        assert result.returncode == 2 and "is not a local branch" in result.stderr, result.stderr
    assert state(repo) == before


def test_only_a_repo_with_python_in_it_is_told_about_the_stack_option(tmp_path):
    assert "--stack python" not in bootstrap(make("go", tmp_path)).stderr


def test_a_script_of_the_same_name_is_pointed_out(tmp_path):
    repo = make("own-gate-names", tmp_path)
    out = bootstrap(repo).stdout
    assert re.search(r"^Kept, not bootstrap's: scripts/check\.py \(", out, re.M), out
    assert (repo / "scripts/check.py").read_bytes() == b"print('spelling is fine')\n"


def test_an_ignored_box_profile_does_not_stop_the_round(tmp_path):
    repo = make("dotfiles-ignored", tmp_path)
    result = bootstrap(repo)
    assert "scripts/check.py" in named(result.stdout), result.stderr
    assert ".box-profile is ignored by git" in result.stdout


def test_the_neutral_variant_on_the_shapes_it_differs_on(tmp_path):
    """`corporate` writes scripts/ready.py, whose default base is the branch's name."""
    repo = make("numbered-branch", tmp_path)
    before = state(repo)
    first = script(BOOTSTRAP, repo, "--profile", "corporate")
    assert first.returncode == 0, first.stdout + first.stderr
    assert 'default="1.10"' in (repo / "scripts/ready.py").read_text(encoding="utf-8")
    assert audit(repo)[0]["protection"]["ready_scripts"] == ["scripts/ready.py"]
    undo(repo, first.stdout)
    assert state(repo) == before


@pytest.mark.parametrize("edit", [
    lambda t: t.replace("run: python scripts/check.py", "run: true # python scripts/check.py"),
    lambda t: t.replace("    runs-on:", "    if: false\n    runs-on:"),
], ids=["comment", "disabled"])
def test_a_gate_workflow_that_never_runs_the_gate_is_missing(tmp_path, edit):
    repo = make("python", tmp_path)
    assert bootstrap(repo).returncode == 0
    gate = repo / ".github/workflows/gate.yml"
    text = gate.read_text(encoding="utf-8")
    shapes.put(repo, {".github/workflows/gate.yml": edit(text)})
    assert gate.read_text(encoding="utf-8") != text
    shapes.commit(repo, "Edit the gate")
    result = bootstrap(repo)
    assert result.returncode == 1 and "BOOTSTRAP_INCOMPLETE: gate\n" in result.stdout
    assert "may not run" not in result.stdout


@pytest.mark.parametrize("edit", [
    lambda t: t.replace("run: python scripts/check.py", "run: false && python scripts/check.py"),
    lambda t: t.replace("    runs-on:", "    if: github.actor == 'x'\n    runs-on:"),
    lambda t: t.replace("run: python scripts/check.py", "run: |\n          cat <<'EOF' > notes\n"
                        "            EOF\n          python scripts/check.py\n          EOF"),
], ids=["and", "condition", "text"])
def test_a_gate_that_may_not_run_is_no_proof_and_bootstrap_says_where_it_is(tmp_path, edit):
    repo = make("python", tmp_path)
    assert bootstrap(repo).returncode == 0
    text = edit((repo / ".github/workflows/gate.yml").read_text(encoding="utf-8"))
    shapes.put(repo, {".github/workflows/gate.yml": text})
    shapes.commit(repo, "Edit the gate")
    result = bootstrap(repo)
    assert result.returncode == 1 and "BOOTSTRAP_INCOMPLETE: gate\n" in result.stdout
    line = [n for n, held in enumerate(text.splitlines(), 1) if "scripts/check.py" in held and
            not held.lstrip().startswith("#")][-1]
    assert "found, but it may not run: .github/workflows/gate.yml:%d" % line in result.stdout


@pytest.mark.parametrize("runner", ["windows-latest", "self-hosted", "${{ matrix.os }}"])
def test_bootstrap_names_the_fix_for_a_gate_whose_shell_is_not_known(tmp_path, runner):
    repo = make("python", tmp_path)
    assert bootstrap(repo).returncode == 0
    path = ".github/workflows/gate.yml"
    text = (repo / path).read_text(encoding="utf-8").replace("ubuntu-latest", runner)
    shapes.put(repo, {path: text})
    shapes.commit(repo, "Another runner")
    result = bootstrap(repo)
    assert result.returncode == 1 and "BOOTSTRAP_INCOMPLETE: gate\n" in result.stdout
    assert "(shell not known to be bash or sh; a bash script needs `shell: bash`)" in result.stdout
    gate = "run: python scripts/check.py"
    shapes.put(repo, {path: text.replace(gate, gate + "\n        shell: bash")})
    shapes.commit(repo, "Name the shell")
    fixed = bootstrap(repo)
    assert fixed.returncode == 0, fixed.stdout


@pytest.mark.parametrize("text", [
    "# python scripts/check.py\nprint('ready')\n",
    "print('ready')  # python scripts/check.py\n",
    "print('# a')  # python scripts/check.py\n",
    "\"Runs scripts/check.py.\"\n",
], ids=["line", "trailing", "after-a-string", "docstring"])
def test_a_ready_script_that_only_mentions_the_gate_in_a_comment_does_not_run_it(tmp_path, text):
    repo = make("python", tmp_path)
    shapes.put(repo, {"scripts/ready.py": text})
    shapes.commit(repo, "Own ready script")
    result = script(BOOTSTRAP, repo, "--profile", "corporate")
    assert result.returncode == 1 and "no ready script runs scripts/check.py" in result.stdout


@pytest.mark.parametrize("name, text, holds", [
    ("ready.py", "run('# a', 'scripts/check.py')  # b\n", False),
    ("ready.py", "run(HERE / 'check.py')\n", False),
    ("ready.py", "run(HERE / 'precheck.py')\n", False),
    ("ready", "#!/usr/bin/env python3\nrun('# a', 'scripts/check.py')\n", None),
    ("ready.py", "run('scripts/check.py'\n", False),
    ("ready.py", "def f():\n    'scripts/check.py'\n", False),
    ("ready.sh", "set -e\npython scripts/check.py # b\n", True),
    ("ready.sh", "set -e\necho a#b; python scripts/check.py # b\n", False),
    ("ready", "#!/bin/sh\nset -e\npython scripts/check.py\n", True),
    ("ready", "#!/bin/sh\npython scripts/check.py\n", False),
    ("ready.sh", "# python scripts/check.py\necho ready\n", False),
    ("ready.sh", "echo ready # python scripts/check.py\n", False),
    ("ready.sh", "echo ready;# python scripts/check.py\n", False),
    ("ready", "python scripts/check.py\n", None),
    ("ready", "#!/usr/bin/env node\nrun('scripts/check.py')\n", None),
    ("ready.mjs", "// run scripts/check.py\n", None),
    ("ready.cmd", "REM scripts/check.py\n", None),
    ("ready.ps1", "<#\nscripts/check.py\n#>\n", None),
])
def test_which_ready_script_is_proof_that_the_gate_runs(name, text, holds):
    """None: a file of another type, which is not read."""
    found = bootstrap_script.ready_doubts("scripts/" + name, text, "scripts/check.py", "main")
    assert found is None if holds is None else any(not why for _, why in found) == holds


def test_bootstrap_says_why_a_workflow_that_is_there_was_no_proof(tmp_path):
    repo = make("python", tmp_path)
    shapes.put(repo, {".github/workflows/ci.yml": "on: [push, pull_request]\njobs:\n  a:\n"
                      "    runs-on: ubuntu-latest\n    steps:\n"
                      "      - run: chmod +x scripts/check.py\n"})
    shapes.commit(repo, "Own workflow")
    result = bootstrap(repo)
    assert result.returncode == 0 and ".github/workflows/gate.yml" in named(result.stdout)
    said = result.stdout.split("Round 1: ")[1].split("Round 2: ")[0]
    assert "  gate: no workflow runs scripts/check.py" in said
    assert "not proven: .github/workflows/ci.yml:6 (named, but not run)" in said


def test_an_audit_that_does_not_end_is_no_evidence(tmp_path, monkeypatch, capsys):
    repo = make("python", tmp_path)
    before = state(repo)
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(600)\n", encoding="utf-8")
    monkeypatch.setattr(bootstrap_script, "COLLECT", slow)
    monkeypatch.setattr(bootstrap_script, "COLLECT_SECONDS", 1)
    assert bootstrap_script.main([str(repo), "--profile", "home"]) == 3
    said = capsys.readouterr()
    assert "did not end within 1 seconds" in said.err and "count as not read" in said.err
    assert "[x]" not in said.out and state(repo) == before


def test_a_ready_script_of_another_type_is_no_proof_and_bootstrap_says_so(tmp_path):
    repo = make("python", tmp_path)
    shapes.put(repo, {"scripts/ready.py": "print('ready')\n",
                      "scripts/ready.mjs": "// run scripts/check.py\n"})
    shapes.commit(repo, "Own ready scripts")
    result = script(BOOTSTRAP, repo, "--profile", "corporate")
    assert result.returncode == 1
    assert "no ready script runs scripts/check.py; not read: scripts/ready.mjs" in result.stdout


ODD = "dev$(id);`id`'x"


def printed(text):
    """The git commands in backticks, as a shell would split them. The odd name holds backticks
    itself, so a command ends at a backtick before a comma, a full stop, a line's end or `;`."""
    return [shlex.split(c) for c in re.findall(r"`(git .+?)`(?=, then|$|;? )", text, re.M)]


def test_printed_commands_quote_the_names_in_them(tmp_path):
    origin = shapes.init(tmp_path / "origin", shapes.PY, ODD)
    shapes.git(tmp_path, "clone", "-q", str(origin), "copy")
    repo = tmp_path / "copy"
    shapes.git(repo, "switch", "-q", "-c", "side")
    shapes.git(repo, "branch", "-q", "-D", ODD)
    refused = bootstrap(repo)
    assert refused.returncode == 2, refused.stdout
    assert printed(refused.stderr) == [["git", "branch", ODD, "origin/" + ODD]]
    shapes.git(repo, *printed(refused.stderr)[0][1:])

    shapes.git(repo, "switch", "-q", ODD)
    before = state(repo)
    first = bootstrap(repo)
    assert first.returncode == 0, first.stdout + first.stderr
    commands = printed(first.stdout)
    assert commands == [["git", "switch", ODD], ["git", "branch", "-D", "box-bootstrap"]]
    for command in commands:
        shapes.git(repo, *command[1:])
    assert state(repo) == before


def test_branch_names_to_choose_from_are_quoted(tmp_path):
    repo = shapes.init(tmp_path / "r", shapes.PY, ODD)
    shapes.git(repo, "branch", "next")
    for args in ((), ("--base", "nope")):
        result = bootstrap(repo, *args)
        assert result.returncode == 2 and "--base" in result.stderr
        assert shlex.quote(ODD) in result.stderr, result.stderr


def test_gits_own_reason_is_shown_when_it_refuses_the_folder(tmp_path, monkeypatch, capsys):
    """git refuses a checkout another user owns; its own test switch stands in for that user."""
    repo = make("python", tmp_path)
    with open(str(tmp_path / "home" / ".gitconfig"), "a") as f:
        f.write("[safe]\n\tdirectory =\n")  # empty: forget what the host's own config allows
    for module in (bootstrap_script, collect):
        def owned_by_another(*args, real=module.git_env, **kw):
            return dict(real(*args, **kw), GIT_TEST_ASSUME_DIFFERENT_OWNER="1")
        monkeypatch.setattr(module, "git_env", owned_by_another)
    for main, args in ((bootstrap_script.main, ["--profile", "home"]),
                       (collect.main, ["--no-remote"]),
                       (audit_script.main, ["--no-remote", "--bundle-only", str(tmp_path / "b")])):
        assert main([str(repo)] + args) == 2
        assert "dubious ownership" in capsys.readouterr().err


def test_a_folder_below_the_top_is_told_where_the_top_is(tmp_path):
    repo = make("python", tmp_path)
    result = bootstrap(repo / "tests")
    assert result.returncode == 2
    assert "not the top of a git checkout; the top is %s" % repo.resolve() in result.stderr


def test_there_are_twenty_shapes_and_the_script_makes_them(tmp_path):
    assert len(shapes.SHAPES) >= 20
    p = script(Path(shapes.__file__), tmp_path / "all")
    assert p.returncode == 0, p.stderr
    made = dict(line.split("\t") for line in p.stdout.splitlines())
    assert set(made) == {s.name for s in shapes.available()}
    assert all(os.path.isdir(path) for path in made.values())
    assert script(Path(shapes.__file__), tmp_path / "all").returncode == 2  # not empty any more
