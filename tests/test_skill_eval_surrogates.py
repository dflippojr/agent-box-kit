"""Lone UTF-16 surrogates (issue #69). json.loads accepts the escape \\ud83d on its own, and UTF-8
cannot encode it. In text from a session or a judge it must not stop a run whose sessions were
paid for: it is written escaped. In a task set it is refused before any session starts."""
import ast
import json

import pytest

from test_skill_eval import (GOOD_SKILL, SCRIPTS, env, needs_handles, run_eval,  # noqa: F401
                             skill_eval, task_set, variant)

LONE = "\ud83d"
FILES = ("report.md", "results.json", "meta.json")


def judged(out):
    return [json.loads(line) for line in (out / "judgments.jsonl").read_text().splitlines()]


def assert_whole_run(out, code, capsys):
    """The run ended as one with no surrogate does: files written, every pair judged, and the
    report command rebuilds the same files."""
    assert code == 0
    before = {name: (out / name).read_bytes() for name in FILES}
    assert all(before.values()), before
    rows = judged(out)
    assert len(rows) == 5 and all(r["verdict"] for r in rows)
    assert len(list((out / "judge").glob("*/prompt.md"))) == 5
    for name in FILES[:2]:
        (out / name).unlink()
    assert skill_eval.main(["report", str(out)]) == 0
    assert {name: (out / name).read_bytes() for name in FILES} == before
    assert "Traceback" not in capsys.readouterr().err


@needs_handles
@pytest.mark.parametrize("where", ["reply", "command", "output", "file"])
def test_a_session_that_emits_a_lone_surrogate_still_ends_with_a_report(env, capsys, where):
    b = variant(env, "b", GOOD_SKILL + "\nSURROGATE %s\n" % where)
    code, out = run_eval(env, b, "--repeats", "1", "--no-trigger")
    assert_whole_run(out, code, capsys)
    if where != "file":  # bytes that are not UTF-8: the snapshot shows no text of that file
        for prompt in (out / "judge").glob("*/prompt.md"):
            assert "\\ud83d" in prompt.read_text(encoding="utf-8")


@needs_handles
@pytest.mark.parametrize("how", ["escaped", "raw"])
def test_a_judge_reason_with_a_lone_surrogate_still_ends_with_a_report(env, capsys, monkeypatch,
                                                                       how):
    monkeypatch.setenv("FAKE_JUDGE_SURROGATE", how)
    code, out = run_eval(env, env["a"], "--repeats", "1", "--no-trigger", "--keep-env",
                         "FAKE_JUDGE_SURROGATE")
    assert_whole_run(out, code, capsys)
    assert all(r["verdict"]["reason"].endswith(LONE) for r in judged(out))


@pytest.mark.parametrize("handles", [True, False])
def test_every_run_file_is_written_with_a_lone_surrogate_escaped(tmp_path, monkeypatch, handles):
    """put() and keep_bundle(), with the --out folder handle and by path (no folder handles)."""
    if handles and not skill_eval.paths.AT_FDS:
        pytest.skip("no folder handles here")
    fd = skill_eval.os.open(str(tmp_path), skill_eval.os.O_RDONLY) if handles else None
    try:
        assert skill_eval.put(tmp_path, fd, "report.md", "a " + LONE)
        skill_eval.keep_bundle(tmp_path, fd, "t-1", "p " + LONE, "r " + LONE)
    finally:
        if fd is not None:
            skill_eval.os.close(fd)
    assert (tmp_path / "report.md").read_bytes() == b"a \\ud83d"
    assert (tmp_path / "judge" / "t-1" / "prompt.md").read_bytes() == b"p \\ud83d"
    assert (tmp_path / "judge" / "t-1" / "reply.txt").read_bytes() == b"r \\ud83d"


def test_skill_eval_encodes_text_in_one_place():
    """The class of bug: a strict UTF-8 write of text the harness did not make. Every write in
    skill_eval.py goes through utf8(), so no other call there may encode text itself."""
    tree = ast.parse((SCRIPTS / "skill_eval.py").read_text(encoding="utf-8"))
    choke = next((n for n in tree.body if getattr(n, "name", None) == "utf8"), None)
    inside = set(ast.walk(choke)) if choke else set()
    strict = [(name, n.lineno) for n in ast.walk(tree) if isinstance(n, ast.Call)
              and n not in inside
              for name in [getattr(n.func, "attr", getattr(n.func, "id", None))]
              if name in ("write_text", "encode", "fdopen")
              or (name == "open" and isinstance(n.func, ast.Name))]
    assert strict == []


# --- check refuses a task set with one ------------------------------------------------------

def check(tmp_path, data, capsys):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    code = skill_eval.main(["check", str(path)])
    return code, capsys.readouterr().err


@pytest.mark.parametrize("field", ["prompt", "rubric"])
def test_check_names_the_task_and_field(tmp_path, capsys, field):
    data = task_set()
    data["tasks"][2][field] += LONE
    code, err = check(tmp_path, data, capsys)
    assert code == 2 and "task widget-3: `%s` holds a lone surrogate" % field in err


@pytest.mark.parametrize("name,text", [("notes.txt", "x" + LONE), ("n" + LONE, "x")])
def test_check_names_the_files_entry(tmp_path, capsys, name, text):
    data = task_set()
    data["tasks"][1]["files"][name] = text
    code, err = check(tmp_path, data, capsys)
    shown = name.replace(LONE, "\\ud83d")
    assert code == 2 and "task widget-2: `files` entry %s holds a lone surrogate" % shown in err


@pytest.mark.parametrize("field,value", [
    ("near_miss", ["one", "two", "three " + LONE]), ("dimensions", {"execution": "d " + LONE}),
    ("dimensions", {"d" + LONE: "text"})])
def test_check_names_the_top_level_field(tmp_path, capsys, field, value):
    code, err = check(tmp_path, dict(task_set(), **{field: value}), capsys)
    assert code == 2 and "`%s` holds a lone surrogate" % field in err


def spots(value, path=()):
    """The path of every string value and every key in a JSON document."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield path + (k,), True
            yield from spots(v, path + (k,))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from spots(v, path + (i,))
    elif isinstance(value, str):
        yield path, False


def test_a_lone_surrogate_anywhere_in_a_task_set_is_refused(tmp_path, capsys):
    """The class of input: every string and every key of a whole task set, one at a time."""
    base = dict(task_set(), dimensions={"execution": "done"})
    base["tasks"][0]["allow"] = ["shell"]
    assert check(tmp_path, base, capsys)[0] == 0
    accepted, seen = [], 0
    for path, key in list(spots(base)):
        data = json.loads(json.dumps(base))
        at = data
        for step in path[:-1]:
            at = at[step]
        if key:
            at[path[-1] + LONE] = at[path[-1]]
        else:
            at[path[-1]] += LONE
        code, err = check(tmp_path, data, capsys)
        seen += 1
        if code != 2 or "holds a lone surrogate" not in err:
            accepted.append(path)
    assert seen > 100 and accepted == []


def test_a_surrogate_pair_is_a_character_and_is_accepted(tmp_path, capsys):
    data = task_set()
    data["tasks"][0]["prompt"] += " \U0001f600"  # json.dumps writes the pair of escapes
    assert check(tmp_path, data, capsys)[0] == 0


def test_run_refuses_the_task_set_before_any_session(env, capsys):
    data = task_set()
    data["tasks"][0]["rubric"] += LONE
    env["tasks"].write_text(json.dumps(data), encoding="utf-8")
    code, out = run_eval(env, env["a"])
    assert code == 2 and not out.exists()
    assert "task widget-1: `rubric` holds a lone surrogate" in capsys.readouterr().err
