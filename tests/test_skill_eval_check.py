"""`skill_eval.py check` names every problem before a session is paid for (issue #116), and the
JSON readers of skill-eval report input nested too deeply like any other unreadable input (#119)."""
import json

import pytest

from test_skill_eval import (SKILL, env, fake_profile, needs_handles, run_eval,  # noqa: F401
                             runner, skill_eval, task_set)
from test_skill_eval_surrogates import LONE, spots

DEEP = ["[" * 200000, "[" * 200000 + "]" * 200000, '{"a":' * 200000]


def check(tmp_path, capsys, data=None, profile=None):
    tasks = tmp_path / "tasks.json"
    text = data if isinstance(data, str) else json.dumps(data or task_set())
    tasks.write_text(text, encoding="utf-8")
    code = skill_eval.main(["check", str(tasks), "--profile",
                            str(profile or fake_profile(tmp_path))])
    return code, capsys.readouterr().err


# --- patterns -------------------------------------------------------------------------------

BAD_PATTERNS = ["a{99999999999}", "a{1,99999999999}", "(", "(" * 5000 + ")" * 5000, 5, None, ["a"],
                {"a": 1}]


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=lambda p: repr(p)[:20])
def test_a_pattern_that_does_not_compile_is_a_problem_of_its_check(tmp_path, capsys, pattern):
    data = task_set()
    data["tasks"][1]["checks"][1]["pattern"] = pattern
    data["tasks"][4]["rubric"] = ""  # a later problem is still named
    code, err = check(tmp_path, capsys, data)
    assert code == 2 and "task widget-2: check file_contains: bad pattern: " in err
    assert "task widget-5: `rubric` must be non-empty text" in err


@pytest.mark.parametrize("error", [MemoryError("m"), RecursionError("r"), RuntimeError("x")])
def test_any_error_of_the_compiler_is_a_bad_pattern(monkeypatch, error):
    def compile_(pattern):
        raise error

    monkeypatch.setattr(skill_eval.re, "compile", compile_)
    assert skill_eval.check_problems({"type": "output_contains", "pattern": "a"}, None) == [
        "check output_contains: bad pattern: %s" % error]


def test_a_denied_pattern_that_does_not_compile_is_a_problem(tmp_path):
    results = {"match": {}, "id": "tool_id", "denied": "a{99999999999}"}
    _, problems = runner.load_profile(fake_profile(tmp_path, command_results=results))
    assert len(problems) == 1 and "`command_results.denied` is not a regex" in problems[0]


# --- a check's timeout ------------------------------------------------------------------------

@pytest.mark.parametrize("seconds,accepted", [(3600, True), (3601, False), (10 ** 30, False)])
def test_a_timeout_over_the_limit_is_a_problem(tmp_path, capsys, seconds, accepted):
    data = task_set()
    data["tasks"][0]["checks"][4]["timeout"] = seconds
    code, err = check(tmp_path, capsys, data)
    assert code == (0 if accepted else 2)
    assert ("task widget-1: check exit_zero: `timeout` must be at most 3600 seconds" in err) == (
        not accepted)


def test_the_timeout_limit_is_documented():
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    assert "whole seconds from 1 to %d" % runner.CHECK_TIMEOUT_MAX in text


# --- a lone surrogate in a profile --------------------------------------------------------------

def test_a_lone_surrogate_anywhere_in_a_profile_names_its_key(tmp_path, capsys):
    """Every string and every key of a whole profile, one at a time."""
    base = json.loads(fake_profile(tmp_path, about="a", allow_join=",", default_allow=["shell"])
                      .read_text(encoding="utf-8"))
    path, wrong, seen = tmp_path / "p.json", [], 0
    for where, is_key in list(spots(base)):
        profile = json.loads(json.dumps(base))
        at = profile
        for step in where[:-1]:
            at = at[step]
        if is_key:
            at[where[-1] + LONE] = at[where[-1]]
        else:
            at[where[-1]] += LONE
        path.write_text(json.dumps(profile), encoding="utf-8")
        name = where[0] + ("\\ud83d" if is_key and len(where) == 1 else "")
        code, err = check(tmp_path, capsys, profile=path)
        seen += 1
        if code != 2 or "skill-eval: profile `%s` holds a lone surrogate\n" % name not in err:
            wrong.append((where, err))
    assert seen > 40 and wrong == []


def test_a_surrogate_pair_in_a_profile_is_accepted(tmp_path, capsys):
    assert check(tmp_path, capsys, profile=fake_profile(tmp_path, about="\U0001f600")) == (0, "")


@pytest.mark.parametrize("key", ["command", "judge_args"])
def test_run_refuses_a_profile_with_a_lone_surrogate_before_any_session(env, capsys,  # noqa: F811
                                                                        key):
    profile = json.loads(env["profile"].read_text(encoding="utf-8"))
    profile[key].append(LONE)
    env["profile"].write_text(json.dumps(profile), encoding="utf-8")
    code, out = run_eval(env, env["a"])
    assert code == 2 and not out.exists()
    assert "profile `%s` holds a lone surrogate" % key in capsys.readouterr().err


def test_the_task_set_and_profile_of_the_repository_pass(capsys):
    for tasks in sorted((SKILL / "tasksets").glob("*.json")):
        for profile in sorted((SKILL / "profiles").glob("*.json")):
            assert skill_eval.main(["check", str(tasks), "--profile", str(profile)]) == 0
    assert capsys.readouterr().out.count("ok: ") >= 1


# --- JSON nested too deeply (issue #119) --------------------------------------------------------

@pytest.mark.parametrize("text", DEEP, ids=["open", "closed", "objects"])
def test_a_task_set_nested_too_deeply_is_a_problem(tmp_path, capsys, text):
    code, err = check(tmp_path, capsys, text)
    assert code == 2 and err.startswith("skill-eval: %s: " % (tmp_path / "tasks.json"))
    assert err.count("\n") == 1


@pytest.mark.parametrize("where", ["tasks", "profile"])
def test_json_nested_almost_too_deeply_ends_in_no_traceback(tmp_path, capsys, where):
    """Old Pythons read about 1000 levels. A little below that json.loads returns, and what looks
    at the value next meets the limit."""
    path = tmp_path / "p.json"
    for depth in range(850, 1010, 3):
        deep = json.loads(fake_profile(tmp_path).read_text(encoding="utf-8"))
        data = task_set()
        (data if where == "tasks" else deep)["about"] = "HERE"
        nested = "[" * depth + "]" * depth
        path.write_text(json.dumps(deep).replace('"HERE"', nested), encoding="utf-8")
        code, err = check(tmp_path, capsys, json.dumps(data).replace('"HERE"', nested), path)
        assert (code, bool(err)) in ((0, False), (2, True)), depth


@pytest.mark.parametrize("text", DEEP, ids=["open", "closed", "objects"])
def test_a_record_nested_too_deeply_is_named_and_not_read(text):
    notes = []
    data = ('{"a": 1}\n%s\n{"b": 2}\n' % text).encode("utf-8")
    assert skill_eval.parse_rows(data, "runs.jsonl", notes) == [{"a": 1}, {"b": 2}]
    assert notes == ["runs.jsonl line 2 is not a record, not read"]


@pytest.mark.parametrize("text", DEEP, ids=["open", "closed", "objects"])
def test_report_refuses_a_meta_json_nested_too_deeply(tmp_path, capsys, text):
    (tmp_path / "meta.json").write_text(text, encoding="utf-8")
    assert skill_eval.main(["report", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "does not hold a skill-eval run (RecursionError: " in err and err.count("\n") == 1


@pytest.mark.parametrize("text", DEEP, ids=["open", "closed", "objects"])
def test_events_skips_a_line_nested_too_deeply(text):
    assert runner.events(text) == []
    assert runner.events('{"type": "a"}\n%s\n{"type": "b"}\n' % text) == [{"type": "a"},
                                                                         {"type": "b"}]


@pytest.mark.parametrize("depth", [101, 400, 900, 960, 980, 20000])
@pytest.mark.parametrize("field", ["content", "tool_use_id"])
def test_an_event_that_parses_but_is_nested_too_deeply_is_skipped(depth, field):
    """Old Pythons read about 1000 levels; what looks at the event next gives up far earlier."""
    profile, problems = runner.load_profile(SKILL / "profiles" / "claude-code.json")
    assert problems == []
    event = {"type": "tool_result", "tool_use_id": "1", "content": "out"}
    event[field] = "HERE"
    lines = ['{"type": "tool_use", "name": "Bash", "id": "1", "input": {"command": "ls"}}',
             json.dumps(event).replace('"HERE"', "[" * depth + "]" * depth),
             '{"type": "result", "result": "done", "total_cost_usd": 0.1}']
    result, cost, commands, _ = runner.read_session("\n".join(lines), profile, "s")
    assert (result, cost) == ("done", 0.1)
    assert commands == [{"command": "ls", "status": "no result", "output": ""}]


# --- a judge's reply nested too deeply (issue #121) ---------------------------------------------

@pytest.mark.parametrize("reply", ['{"a":' * 1500, '{"a":' * 1500 + "1" + "}" * 1500,
                                   '{"winner": "X", "reason": %s}' % ("[" * 5000)],
                         ids=["open", "closed", "in a verdict"])
def test_a_judge_reply_nested_too_deeply_is_unreadable(reply):
    assert skill_eval.blind.parse(reply, ["execution"]) is None


def test_a_verdict_beside_json_nested_too_deeply_is_read():
    verdict, deep = '{"winner": "Y", "reason": "r"}', '{"a":' * 1500
    for reply in (deep + "\n" + verdict, verdict + "\n" + deep):
        assert skill_eval.blind.parse(reply, ["execution"])["winner"] == "Y"


@pytest.mark.parametrize("key", ["winner", "reason"])
def test_a_verdict_that_parses_but_is_nested_almost_too_deeply_raises_nothing(key):
    for depth in range(400, 1010, 3):
        verdict = json.dumps(dict({"winner": "X", "reason": "r"}, **{key: "HERE"}))
        skill_eval.blind.parse(verdict.replace('"HERE"', "[" * depth + "]" * depth), ["execution"])


@needs_handles
def test_a_run_whose_judge_replies_are_nested_too_deeply_writes_its_report(  # noqa: F811
        env, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_JUDGE_DEEP", "1")
    code, out = run_eval(env, env["a"], "--repeats", "1", "--no-trigger", "--keep-env",
                         "FAKE_JUDGE_DEEP")
    assert code == 1 and "Traceback" not in capsys.readouterr().err
    rows = [json.loads(r) for r in (out / "judgments.jsonl").read_text("utf-8").splitlines()]
    assert [(r["verdict"], r["error"]) for r in rows] == [
        (None, "judge exit 0; reply not readable")] * 5
    got = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert got["unread_judgments"] == 5 and got["verdict"] == "inconclusive"
    assert "**Verdict: inconclusive.**" in (out / "report.md").read_text(encoding="utf-8")
