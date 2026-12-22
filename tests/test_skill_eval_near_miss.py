"""Failed sessions and the trigger signal (issue #68). A near-miss session is right when it did not
pick the skill, so a near-miss session that failed (no reply, crash, timeout) must not count as a
right "not picked": a version must not read better on triggering by failing. The trigger signal
compares only pairs (one prompt, one repeat, A and B) where both sessions completed; the failed
session is listed, and near-miss failures that are insufficient or differ between A and B make
the verdict inconclusive, as task-session failures do."""
import itertools
import json

import pytest

from test_skill_eval import (GOOD_SKILL, env, needs_handles, rec, report,  # noqa: F401
                             run_eval, variant)

# Picked on task prompts ("widget") and on near-miss prompts ("gadgets"): every near-miss
# session that runs is a wrong pick.
EAGER = GOOD_SKILL.replace("triggers: widget", "triggers: widget, gadgets")


def eager_a(env):
    env["a"] = variant(env, "eager-a", EAGER)


@needs_handles
@pytest.mark.parametrize("keyword", ["FAIL-ON", "SILENT-ON"])
def test_b_failing_every_near_miss_session_does_not_read_better(env, keyword):
    """The issue's reproduction: B exits with no reply (exit 3, or exit 0 with no output) on
    every near-miss prompt, A runs and picks the skill on them."""
    eager_a(env)
    b = variant(env, "b", EAGER + "\n%s gadgets\n" % keyword)
    code, out = run_eval(env, b, "--repeats", "3", "--no-judge")
    assert code == 1  # failed sessions still make the run exit 1
    results = json.loads((out / "results.json").read_text())
    assert (results["verdict"], results["signals"]["trigger"]["reading"]) == (
        "inconclusive", "same")
    assert results["trigger"]["A"]["near_miss_picked"] == [0, 0]  # the pairs are left out
    assert results["trigger"]["B"]["near_miss_picked"] == [0, 0]
    assert results["inconclusive_because"] == "near-miss sessions"
    assert results["near_miss"]["A"] == [9, 9] and results["near_miss"]["B"] == [0, 9]
    assert results["near_miss"]["left_out"] == 18 and results["failed"] == 9
    text = (out / "report.md").read_text()
    assert "**Verdict: better.**" not in text
    assert "| Near-miss sessions failed | 0/9 (0%) | 9/9 (100%) |" in text
    assert "18 near-miss sessions (each failed one and its partner) are left out" in text
    assert "near_miss near-miss-1 repeat 1, B: exit %d and no reply" % (
        3 if keyword == "FAIL-ON" else 0) in text


@needs_handles
def test_a_failing_every_near_miss_session_does_not_make_b_read_worse(env):
    env["a"] = variant(env, "crashing-a", EAGER + "\nFAIL-ON gadgets\n")
    b = variant(env, "b", EAGER)
    code, out = run_eval(env, b, "--repeats", "3", "--no-judge")
    assert code == 1
    results = json.loads((out / "results.json").read_text())
    assert results["signals"]["trigger"]["reading"] == "same"
    assert results["verdict"] == "inconclusive"
    assert results["near_miss"]["A"] == [0, 9] and results["near_miss"]["B"] == [9, 9]


@needs_handles
def test_both_failing_every_near_miss_session_is_no_win_for_either(env):
    crashing = EAGER + "\nFAIL-ON gadgets\n"
    env["a"] = variant(env, "crashing-a", crashing)
    b = variant(env, "crashing-b", crashing)
    code, out = run_eval(env, b, "--repeats", "3", "--no-judge")
    assert code == 1
    results = json.loads((out / "results.json").read_text())
    assert results["signals"]["trigger"]["reading"] == "same"
    assert results["near_miss"]["complete_pairs"] == 0 and results["near_miss"]["insufficient"]
    assert results["verdict"] == "inconclusive"
    assert results["inconclusive_because"] == "near-miss sessions"


# --- the class: no failed session, of either kind, moves the trigger signal --------------------

def baseline():
    """15 task pairs that pass and pick the skill, and 3 near-miss prompts x 3 repeats where both
    versions pick it (wrong), so a failure read as "not picked" would read right."""
    rows = [rec("t", v, repeat=i) for i in range(15) for v in "AB"]
    rows += [rec("near-miss-%d" % n, v, kind="near_miss", repeat=i, used=True)
             for n in (1, 2, 3) for i in range(3) for v in "AB"]
    return rows


def fail(rows, version, kind, count, used):
    """Make `count` of `version`'s `kind` sessions fail, recording `used` as skill_used."""
    out, left = [], count
    for r in rows:
        if left and r["version"] == version and r["kind"] == kind:
            r = dict(r, error="exit 3 and no reply: boom", skill_used=used, cost_usd=None,
                     checks=[dict(c, **{"pass": False}) for c in r["checks"]])
            left -= 1
        out.append(r)
    return out


FAVOUR = {"A": "worse", "B": "better"}  # the verdict that would favour the failing version


@pytest.mark.parametrize("version,kind,count,used", [
    (v, k, c, u) for v, k, c, u in itertools.product(
        "AB", ("near_miss", "task"), (1, 4, 9), (False, None, True))])
def test_failed_sessions_never_move_the_trigger_signal_or_favour_their_version(
        version, kind, count, used):
    rows = fail(baseline(), version, kind, count, used)
    t = report.tally(rows, [], ["execution"], planned=15)
    assert t["signals"]["trigger"]["reading"] == "same"
    assert t["trigger"]["A"]["right"] == t["trigger"]["B"]["right"]
    assert t["verdict"] != FAVOUR[version]
    assert len(t["failed"]) == count
    if kind == "near_miss":  # one-sided near-miss failures: never better or no difference
        assert t["verdict"] == "inconclusive"
        assert t["inconclusive_because"] == "near-miss sessions"
        assert t["near_miss"]["left_out"] == 2 * count


def test_near_miss_failures_on_both_sides_below_the_share_make_it_inconclusive():
    rows = baseline()
    rows = fail(fail(rows, "A", "near_miss", 9, None), "B", "near_miss", 9, None)
    t = report.tally(rows, [], ["execution"], planned=15)
    assert t["near_miss"]["complete_pairs"] == 0 and t["near_miss"]["insufficient"]
    assert t["trigger"]["A"]["near_miss_picked"] == (0, 0)
    assert t["verdict"] == "inconclusive" and t["inconclusive_because"] == "near-miss sessions"


def test_one_near_miss_pair_failing_on_both_sides_still_reads():
    rows = baseline()
    rows = fail(fail(rows, "A", "near_miss", 1, False), "B", "near_miss", 1, False)
    t = report.tally(rows, [], ["execution"], planned=15)
    assert t["near_miss"]["complete_pairs"] == 8 and not t["near_miss"]["insufficient"]
    assert not t["near_miss"]["asymmetric"] and t["near_miss"]["left_out"] == 2
    assert t["verdict"] == "no detectable difference"


def test_a_profile_that_cannot_see_the_skill_is_not_inconclusive_for_it():
    rows = [dict(r, skill_used=None) for r in baseline()]
    t = report.tally(rows, [], ["execution"], planned=15)
    assert "trigger" not in t["signals"] and t["near_miss"]["left_out"] == 0
    assert t["verdict"] == "no detectable difference"


def test_a_failed_near_miss_session_whose_partner_never_ran_still_counts():
    # The run stopped (say, at the cost cap) after B's session and before A's partner.
    rows = [r for r in baseline() if not (r["kind"] == "near_miss" and r["version"] == "A"
                                          and r["task"] == "near-miss-3" and r["repeat"] == 2)]
    rows = [dict(r, error="exit 3 and no reply: boom", skill_used=False)
            if r["kind"] == "near_miss" and r["version"] == "B" and r["task"] == "near-miss-3"
            and r["repeat"] == 2 else r for r in rows]
    t = report.tally(rows, [], ["execution"], planned=15)
    assert t["near_miss"]["A"] == (8, 8) and t["near_miss"]["B"] == (8, 9)
    assert t["near_miss"]["asymmetric"] and t["verdict"] == "inconclusive"


def test_near_miss_failures_do_not_matter_where_the_profile_cannot_see_the_skill():
    rows = fail([dict(r, skill_used=None) for r in baseline()], "B", "near_miss", 9, None)
    t = report.tally(rows, [], ["execution"], planned=15)
    assert not t["near_miss"]["asymmetric"] and not t["near_miss"]["insufficient"]
    assert t["verdict"] == "no detectable difference" and len(t["failed"]) == 9


@needs_handles
def test_b_failing_some_near_miss_sessions_does_not_read_better(env, tmp_path):
    tasks = json.loads(env["tasks"].read_text())
    tasks["near_miss"] = ["Tell me about gadgets.", "Compare gadgets and gizmos.",
                          "List some gadgets."]
    path = tmp_path / "some.json"
    path.write_text(json.dumps(tasks), encoding="utf-8")
    eager_a(env)
    b = variant(env, "b", EAGER + "\nFAIL-ON gizmos\n")  # one prompt of three
    code, out = run_eval(env, b, "--repeats", "3", "--no-judge", tasks=path)
    assert code == 1
    results = json.loads((out / "results.json").read_text())
    assert results["near_miss"]["A"] == [9, 9] and results["near_miss"]["B"] == [6, 9]
    assert results["trigger"]["A"]["near_miss_picked"] == [6, 6]
    assert results["trigger"]["B"]["near_miss_picked"] == [6, 6]
    assert results["signals"]["trigger"]["reading"] == "same"
    assert results["verdict"] == "inconclusive" and results["failed"] == 3
    assert results["inconclusive_because"] == "near-miss sessions"
