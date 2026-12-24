"""Sessions that never start (issue #74). A missing agent command is a usage error, found before
any record is made. A session the harness could not start spent nothing: it costs 0, is left out,
and does not use up the cost cap. A session that did start keeps the old rule: a spend that
cannot be read counts at the session's cap."""
import errno
import json
import os

import pytest

from test_skill_eval import (SKILL, env, fake_profile, needs_handles, report,  # noqa: F401
                             run_eval, runner, skill_eval)

MISSING = "skill-eval-no-such-agent"


@pytest.mark.parametrize("shipped", [False, True])
def test_a_missing_agent_command_is_refused_before_any_record(env, capsys, shipped):
    if shipped:  # the issue's reproduction: the shipped profile with another command name
        profile = json.loads((SKILL / "profiles" / "claude-code.json").read_text(encoding="utf-8"))
        profile["command"][0] = MISSING
        env["profile"].write_text(json.dumps(profile), encoding="utf-8")
    else:
        fake_profile(env["tmp"], command=[MISSING, "x"])
    code, out = run_eval(env, env["a"], "--repeats", "1", "--no-trigger", "--no-judge",
                         "--max-cost-usd", "2")
    assert code == 2 and not out.exists()
    err = capsys.readouterr().err
    assert "agent command not found: %s" % MISSING in err and "the run stops" not in err
    assert list(env["root"].iterdir()) == []


def test_run_and_session_look_the_command_up_on_the_same_path(tmp_path, monkeypatch):
    """The isolated environment keeps the harness's PATH, so both lookups agree."""
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    isolated = runner.iso.isolated_env(tmp_path / "home", ())
    assert isolated["PATH"] == os.environ["PATH"]


def fail_mkdtemp(monkeypatch):
    def mkdtemp(*args, **kwargs):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    monkeypatch.setattr(runner.tempfile, "mkdtemp", mkdtemp)


def fail_setup(monkeypatch):
    def isolated_env(*args, **kwargs):
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))
    monkeypatch.setattr(runner.iso, "isolated_env", isolated_env)


def fail_lookup(monkeypatch):
    """The command is there when the run starts, and gone when the sessions do."""
    real, calls = runner.shutil.which, []

    def which(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs) if len(calls) == 1 else None
    monkeypatch.setattr(runner.shutil, "which", which)


def fail_handles(monkeypatch):
    monkeypatch.setattr(runner, "handles_ok", lambda: False)


def fail_inode(monkeypatch):
    monkeypatch.setattr(runner, "no_inode", lambda *args: "workspace not checked: stand-in")


def fail_popen(monkeypatch, error=None):
    def popen(*args, **kwargs):
        raise error or OSError(errno.EACCES, os.strerror(errno.EACCES))
    monkeypatch.setattr(runner.subprocess, "Popen", popen)


def fail_popen_value(monkeypatch):
    fail_popen(monkeypatch, ValueError("embedded null byte"))


STAGES = {"run folder": fail_mkdtemp, "setup": fail_setup, "lookup": fail_lookup,
          "no handles": fail_handles, "no inode": fail_inode, "start": fail_popen,
          "start, bad argument": fail_popen_value}


@pytest.mark.parametrize("stage", sorted(STAGES))
def test_a_run_in_which_no_session_can_start_costs_nothing(env, monkeypatch, capsys, stage):
    """The class of bug: a session that never started is charged. Every way for the harness to
    fail before the agent starts, with a cap that four charged sessions would use up."""
    STAGES[stage](monkeypatch)
    code, out = run_eval(env, env["a"], "--repeats", "1", "--max-cost-usd", "2")
    monkeypatch.undo()
    err = capsys.readouterr().err
    assert code == 1, err
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    assert len(rows) == 16  # 5 tasks and 3 near-miss prompts, A and B: none held back by the cap
    assert {r["cost_usd"] for r in rows} == {0} and all(r["infra"] for r in rows)
    results = json.loads((out / "results.json").read_text())
    assert results["failed"] == 0 and results["left_out"] == 16
    assert all(p["usd"] == 0 and p["unknown_cost"] == 0 for p in results["spend"].values())
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "**0.00** of 2.00 cap" in text
    assert "Partial run" not in text and "reported no cost" not in text


@needs_handles
@pytest.mark.parametrize("prompt", ["CRASH", "SLEEP"])
def test_a_session_that_started_and_showed_no_cost_is_charged_its_cap(env, prompt):
    profile, _ = runner.load_profile(env["profile"])
    record = runner.session(profile, prompt, env["root"], budget=0.10, timeout=1)
    assert record["error"] and record["infra"] is False
    assert record["cost_usd"] is None  # what the budget and the report read as "its cap"


@needs_handles
def test_a_session_whose_output_was_lost_is_charged_its_cap(env, monkeypatch):
    """It is the harness's error, but the agent ran and may have spent."""
    def communicate(self, *args, **kwargs):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
    monkeypatch.setattr(runner.subprocess.Popen, "communicate", communicate)
    profile, _ = runner.load_profile(env["profile"])
    record = runner.session(profile, "Make a widget.", env["root"], budget=0.10, timeout=5)
    assert record["cost_usd"] is None
