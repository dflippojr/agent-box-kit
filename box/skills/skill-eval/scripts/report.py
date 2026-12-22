"""Report maths and the report for skill-eval. Stdlib only. Imported by skill_eval.py; it has no
command line of its own.

Task sessions are compared in pairs: the A and B sessions of one task and repeat. Failures:
  - A session that failed after the agent started (timed out, crashed, no reply) is the
    version's outcome: it counts as not completed and as failing every check, and its pair's
    judge outcome is decided by rule: the completed side wins, two failures tie. The harness
    cannot tell a skill that makes the agent hang from an outage, so it counts both; rerun after
    an outage.
  - A session the harness could not start (infra: command not found, workspace error), or whose
    workspace the harness ran out of file handles or memory (EMFILE, ENFILE, ENOMEM) grading or
    taking the snapshot of after a session that otherwise finished, says nothing about the
    skill. It and its partner are left out and listed. A session that lowered the harness's
    resource limits failed instead (runner.py). Any other error grading or taking the snapshot
    is a failed check: it counts against the version.
  - A judge reply that could not be read is left out and listed. When the judge ran over every
    pair (`judged`), each judged pair (both sessions completed) with no judgment read, from a
    row with no verdict or with no row read at all, is one of tally()'s unread_judgments.
  - A failed session the run stopped at counts against its version even when its partner never
    ran: it lowered a hard limit of the harness's (the record's "stop"), or its record could
    not be written (meta.json's lost_rows, which with_lost() adds as if they were in runs.jsonl).
    It is added to its version's completion and checks counts, with no judged pair.

Four signals compare version B (the change) with version A (the current skill):
  completion  share of task sessions that completed, B minus A, with a Newcombe hybrid score
              interval (difference of two proportions)
  checks      share of task sessions passing every deterministic check, B minus A, Newcombe
  judge       B's share of pairwise outcomes, a tie counting half, with a Wilson score interval
  trigger     share of trigger observations that were right (picked on a task prompt, not
              picked on a near-miss prompt), B minus A, Newcombe. Observations are paired too
              (one prompt, one repeat, A and B) and a pair counts only when both sessions
              completed: a failed session picked nothing and declined nothing, and counted as
              "not picked" it read right on a near-miss prompt (#68). tally()'s near_miss says
              how many near-miss sessions completed per version and how many were left out.
A signal is worse or better only when its whole 95% interval is on one side (of 0, or of a half
for the judge). The verdict is worse if any signal is worse. Otherwise it is inconclusive when
completion is insufficient (fewer than MIN_COMPLETE of the planned pairs had both sessions
complete) or asymmetric (A and B completed different numbers of sessions), and then when
near-miss sessions are insufficient (fewer than MIN_COMPLETE of the near-miss pairs seen had
both sessions complete) or asymmetric (A and B failed different numbers of near-miss sessions,
a failure whose partner never ran included), where the profile can see which skill was picked,
and then when unread_judgments is at least one. Otherwise it is better if any signal is
better, and no detectable difference if none is. render() reads a run that stopped before the
judge saw every pair (meta.json's stopped, judged false, no_judge false) as inconclusive
instead of better or no detectable difference. tally()'s inconclusive_because says which rule made it inconclusive:
"completion", "near-miss sessions", "unread judgments" or (set by render()) "stopped"; None
otherwise.
"""
import math

Z = 1.959963984540054  # two-sided 95%
MIN_COMPLETE = 0.8  # share of planned pairs that must complete on both sides for a verdict


def wilson(k, n, z=Z):
    """Wilson score interval for k successes in n (k may be fractional)."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def newcombe(k1, n1, k2, n2, z=Z):
    """p2 - p1 with Newcombe's hybrid score interval (his method 10)."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = wilson(k1, n1, z)
    l2, u2 = wilson(k2, n2, z)
    d = p2 - p1
    return d, d - math.sqrt((p2 - l2) ** 2 + (u1 - p1) ** 2), d + math.sqrt(
        (u2 - p2) ** 2 + (p1 - l1) ** 2)


def direction(lo, hi, null=0.0):
    return "worse" if hi < null else "better" if lo > null else "same"


def failed(record):
    return bool(record.get("error"))


def infra(record):
    """A failure of the harness, not the version's: before the agent started, or no file handle
    or memory left grading or taking the snapshot after it finished, with the harness's limits
    as they were before it (runner.py)."""
    return failed(record) and bool(record.get("infra"))


def ended_run(record):
    """True for a failed session the run stopped at: one that lowered a hard limit of the
    harness's ("stop"), or whose record could not be written ("lost", from meta.json). It counts
    against its version even when its partner never ran."""
    return failed(record) and not infra(record) and bool(record.get("stop") or record.get("lost"))


def with_lost(meta, records):
    """`records` and the rows meta.json keeps as lost_rows (their record could not be written to
    runs.jsonl), each counted as if it were there."""
    return list(records) + [dict(r, lost=True) for r in meta.get("lost_rows") or []]


def passed(record):
    """True when the session completed and every check passed; False otherwise."""
    return not failed(record) and all(c["pass"] is True for c in record.get("checks", []))


def tally(records, judgments, dimensions, planned=None, judged=None):
    """Every number the report shows, as a dict. `planned` is the number of task pairs the run
    meant to make (default: the pairs seen); `judged` whether the judge ran (default: whether any
    judgment exists)."""
    task = {}
    for r in records:
        if r["kind"] == "task":
            task[(r["task"], r["repeat"], r["version"])] = r
    keys = sorted({(t, i) for t, i, _ in task})
    pairs = [(t, i) for t, i in keys if all((t, i, v) in task and not infra(task[(t, i, v)])
                                            for v in "AB")]
    paired = {(t, i, v): task[(t, i, v)] for t, i in pairs for v in "AB"}
    unpaired = [r for k, r in sorted(task.items()) if k not in paired and not infra(r)]
    # A failed session the run stopped at counts against its version with no partner.
    alone = [r for r in unpaired if ended_run(r)]
    unpaired = [r for r in unpaired if not ended_run(r)]
    out = {"tasks": {}, "signals": {}, "unpaired": unpaired, "alone": alone,
           "infra": [r for r in records if infra(r)],
           "failed": [r for r in records if failed(r) and not infra(r)]}
    judged = bool(judgments) if judged is None else judged
    by_pair = {(j["task"], j["repeat"]): j for j in judgments}

    def outcome(t, i):
        """B, tie or A for one pair; None when not judged or the reply was unreadable."""
        fa, fb = failed(paired[(t, i, "A")]), failed(paired[(t, i, "B")])
        if fa or fb:
            return ("tie" if fa and fb else "A" if fb else "B") if judged else None
        j = by_pair.get((t, i))
        return j["verdict"]["winner"] if j and j.get("verdict") else None

    def count(rows, test):
        return sum(1 for r in rows if test(r)), len(rows)

    outcomes = {p: outcome(*p) for p in pairs}
    verdicts = [j for j in judgments if j.get("verdict") and (j["task"], j["repeat"]) in outcomes]
    for t in sorted({t for t, _ in keys}):
        row = {}
        for v in ("A", "B"):
            row[v] = count([paired[(t, i, v)] for tt, i in pairs if tt == t]
                           + [r for r in alone if r["task"] == t and r["version"] == v], passed)
        mine = [w for (tt, _), w in outcomes.items() if tt == t and w]
        row["judge"] = [mine.count(w) for w in ("B", "tie", "A")]
        js = [j for j in verdicts if j["task"] == t]
        row["dims"] = {d: {v: mean([j["verdict"]["scores"][v][d] for j in js]) for v in ("A", "B")}
                       for d in dimensions}
        out["tasks"][t] = row

    for name, test in (("completion", lambda r: not failed(r)), ("checks", passed)):
        (k_a, n_a), (k_b, n_b) = (count([paired[(t, i, v)] for t, i in pairs]
                                        + [r for r in alone if r["version"] == v], test)
                                  for v in "AB")
        out[name] = {"A": (k_a, n_a), "B": (k_b, n_b)}
        if n_a and n_b:
            d, lo, hi = newcombe(k_a, n_a, k_b, n_b)
            out["signals"][name] = {"value": d, "lo": lo, "hi": hi, "reading": direction(lo, hi)}

    won = [w for w in outcomes.values() if w]
    wins, ties = won.count("B"), won.count("tie")
    out["judge"] = {"B": wins, "tie": ties, "A": won.count("A"), "n": len(won),
                    "by_rule": sum(1 for (t, i), w in outcomes.items() if w and (
                        failed(paired[(t, i, "A")]) or failed(paired[(t, i, "B")]))),
                    "unread": sum(1 for j in judgments if not j.get("verdict"))}
    if won:
        share = (wins + 0.5 * ties) / len(won)
        lo, hi = wilson(wins + 0.5 * ties, len(won))
        out["signals"]["judge"] = {"value": share, "lo": lo, "hi": hi,
                                   "reading": direction(lo, hi, 0.5)}
    out["dims"] = {d: {v: mean([j["verdict"]["scores"][v][d] for j in verdicts])
                       for v in ("A", "B")} for d in dimensions}

    # Trigger observations come in pairs too: one prompt (a task or a near-miss prompt), one
    # repeat, A and B. A pair counts only when both sessions completed and both say whether the
    # skill was picked. A failed session read no prompt to the end, so it is no pick and no
    # "not picked": counted, a failed near-miss session would read right (#68). It counts against
    # its version through completion (task sessions) or the near-miss rule below.
    obs = {}
    for r in records:
        obs.setdefault((r["kind"], r["task"], r["repeat"]), {})[r["version"]] = r
    usable = [p for p in obs.values() if all(v in p and not failed(p[v])
                                             and p[v].get("skill_used") is not None
                                             for v in "AB")]
    trig = {}
    for v in ("A", "B"):
        pos = [p[v]["skill_used"] for p in usable if p[v]["kind"] == "task"]
        neg = [p[v]["skill_used"] for p in usable if p[v]["kind"] == "near_miss"]
        trig[v] = {"picked": (sum(pos), len(pos)), "near_miss_picked": (sum(neg), len(neg)),
                   "right": (sum(pos) + len(neg) - sum(neg), len(pos) + len(neg))}
    out["trigger"] = trig
    (ka, na), (kb, nb) = trig["A"]["right"], trig["B"]["right"]
    if na and nb:
        d, lo, hi = newcombe(ka, na, kb, nb)
        out["signals"]["trigger"] = {"value": d, "lo": lo, "hi": hi, "reading": direction(lo, hi)}

    # Near-miss sessions, like task sessions, must complete on both sides for a verdict other
    # than worse: a version that fails on near-miss prompts gives the trigger signal fewer
    # chances to see it pick the skill where it should not.
    near = [p for (kind, _, _), p in obs.items() if kind == "near_miss"]
    near_complete = [p for p in near if all(v in p and not failed(p[v]) for v in "AB")]
    # Per version over every near-miss session that started, a failure whose partner never ran
    # included. Only where the profile can see which skill was picked: otherwise the near-miss
    # sessions feed no signal.
    seen = any(r.get("skill_used") is not None for r in records)
    nm = {v: (sum(1 for p in near if v in p and not failed(p[v])),
              sum(1 for p in near if v in p and not infra(p[v]))) for v in "AB"}
    out["near_miss"] = {
        "A": nm["A"], "B": nm["B"], "pairs": len(near), "complete_pairs": len(near_complete),
        # Near-miss sessions not in the trigger counts because a session of their pair failed,
        # did not run or was not started (infra sessions are listed under Left out as well).
        "left_out": sum(len(p) for p in near) - 2 * len(near_complete),
        "insufficient": seen and len(near_complete) < MIN_COMPLETE * len(near),
        "asymmetric": seen and nm["A"][1] - nm["A"][0] != nm["B"][1] - nm["B"][0]}

    planned = len(keys) if planned is None else planned
    complete = sum(1 for t, i in pairs if not failed(paired[(t, i, "A")])
                   and not failed(paired[(t, i, "B")]))
    out["completion"].update(planned=planned, complete_pairs=complete,
                             insufficient=complete < MIN_COMPLETE * planned or not planned,
                             asymmetric=out["completion"]["A"][0] != out["completion"]["B"][0])
    # Judged pairs (both sessions completed) whose judgment could not be read: a judge that
    # failed, a reply that could not be parsed, or no judgments row read for the pair. Counted
    # only when the judge ran over every pair.
    out["judged_pairs"] = sum(1 for t, i in pairs if not failed(paired[(t, i, "A")])
                              and not failed(paired[(t, i, "B")])) if judged else 0
    out["unread_judgments"] = sum(1 for (t, i), w in outcomes.items() if w is None
                                  and not failed(paired[(t, i, "A")])
                                  and not failed(paired[(t, i, "B")])) if judged else 0
    readings = [s["reading"] for s in out["signals"].values()]
    c = out["completion"]
    out["inconclusive_because"] = (None if "worse" in readings
                                   else "completion" if c["insufficient"] or c["asymmetric"]
                                   else "near-miss sessions" if out["near_miss"]["insufficient"]
                                   or out["near_miss"]["asymmetric"]
                                   else "unread judgments" if out["unread_judgments"] else None)
    out["verdict"] = ("worse" if "worse" in readings
                      else "inconclusive" if out["inconclusive_because"]
                      else "better" if "better" in readings else "no detectable difference")
    return out


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def spend(records, judgments):
    """{part: (sessions, usd, seconds, unknown-cost sessions)}. A session whose cost could not be
    read counts at its cap, so the total never understates the spend."""
    parts = {}
    for name, rows in (("A sessions", [r for r in records if r["kind"] == "task"
                                       and r["version"] == "A"]),
                       ("B sessions", [r for r in records if r["kind"] == "task"
                                       and r["version"] == "B"]),
                       ("Near-miss sessions", [r for r in records if r["kind"] == "near_miss"]),
                       ("Judge sessions", judgments)):
        usd = sum(r["cost_usd"] if r.get("cost_usd") is not None else r.get("budget", 0)
                  for r in rows)
        parts[name] = (len(rows), usd, sum(r.get("seconds", 0) for r in rows),
                       sum(1 for r in rows if r.get("cost_usd") is None))
    return parts


def pct(x):
    return "%d%%" % round(100 * x)


def frac(kn):
    k, n = kn
    return "%s/%d (%s)" % (fmt_num(k), n, pct(k / n)) if n else "n/a"


def fmt_num(x):
    return ("%d" % x) if float(x).is_integer() else ("%.1f" % x)


def clock(seconds):
    m, s = divmod(int(round(seconds)), 60)
    return "%dm %02ds" % (m, s) if m else "%ds" % s


def score(x):
    return "-" if x is None else "%.1f" % x


VERDICT_TEXT = {
    "worse": "**Verdict: worse.** B (the change) did measurably worse than A on at least one signal.",
    "better": "**Verdict: better.** B (the change) did measurably better than A, and worse on none.",
    "no detectable difference": "**Verdict: no detectable difference** between A and B at N=%d "
                                "repeats per version. That is not proof they are equal.",
    "inconclusive": "**Verdict: inconclusive.** Nothing read worse, but too few task pairs "
                    "completed on both sides, or A and B completed different numbers of "
                    "sessions, to call it better or no different. See Completion; fix any "
                    "outage and run again.",
    "stopped by a session": "**Verdict: inconclusive.** Nothing read worse, but %s stopped the "
                            "run (see above), so too few task pairs completed on both sides, or "
                            "A and B completed different numbers of sessions, to call it better "
                            "or no different. That session counts against its version.",
    "stopped": "**Verdict: inconclusive.** Nothing read worse, but the run stopped before it "
               "finished (see above), so what ran is too little to call it better or no "
               "different.",
    "near-miss sessions": "**Verdict: inconclusive.** Nothing read worse, but too few near-miss "
                          "prompts completed on both sides, or A and B failed different "
                          "numbers of near-miss sessions, to call it better or no different: a "
                          "failed near-miss session is no pick either way. See Trigger.",
    "unread judgments": "**Verdict: inconclusive.** Nothing read worse, but %d of the %d judged "
                        "pairs' judgments could not be read, and an unread judgment may have "
                        "read worse.",
}


def render(meta, records, judgments, notes=()):
    """(report text, tally). `records` already hold the lost rows (with_lost); `notes` name what
    in the record files could not be read."""
    dims = list(meta["dimensions"])
    t = tally(records, judgments, dims, planned=meta["n_tasks"] * meta["repeats"],
              judged=meta.get("judged"))
    if (meta.get("stopped") and not meta.get("judged") and not meta.get("no_judge")
            and t["verdict"] in ("better", "no detectable difference")):
        t["verdict"] = "inconclusive"  # the judge did not see every pair: it may read worse
        t["inconclusive_because"] = "stopped"
    verdict = VERDICT_TEXT[t["verdict"]]
    by = meta.get("stopped_by")
    if t["verdict"] == "no detectable difference":
        verdict %= meta["repeats"]
    elif t["inconclusive_because"] == "unread judgments":
        verdict = VERDICT_TEXT["unread judgments"] % (t["unread_judgments"], t["judged_pairs"])
    elif t["inconclusive_because"] == "near-miss sessions":
        verdict = VERDICT_TEXT["near-miss sessions"]
    elif t["verdict"] == "inconclusive" and by:
        verdict = VERDICT_TEXT["stopped by a session"] % (
            "%s %s repeat %d, %s" % (by["kind"], by["task"], by["repeat"] + 1, by["version"]))
    elif t["verdict"] == "inconclusive" and meta.get("stopped"):
        verdict = VERDICT_TEXT["stopped"]
    if t["verdict"] == "inconclusive" and t["inconclusive_because"] != "unread judgments" and \
            t["unread_judgments"]:
        verdict += " %d of the %d judged pairs' judgments could not be read as well." % (
            t["unread_judgments"], t["judged_pairs"])
    lines = ["# skill-eval: %s, A vs B" % meta["skill"], "",
             "- A (current): `%s`, SKILL.md sha256 %s" % (meta["a"]["name"], meta["a"]["sha"]),
             "- B (change): `%s`, SKILL.md sha256 %s" % (meta["b"]["name"], meta["b"]["sha"]),
             "- Task set: `%s` (sha256 %s), %d tasks, %d near-miss prompts" % (
                 meta["tasks_file"], meta["tasks_sha"], meta["n_tasks"], meta["n_near_miss"]),
             "- Runner: profile `%s`, model %s, judge model %s, %d repeats per version, seed %s" % (
                 meta["profile"], meta.get("model") or "CLI default",
                 meta.get("judge_model") or "CLI default", meta["repeats"], meta["seed"]),
             "- Caps: %.2f USD per session, %.2f per judge call, %.2f per near-miss session, "
             "%.2f in all" % (meta["run_budget"], meta["judge_budget"], meta["trigger_budget"],
                              meta["max_cost"]),
             "- Date: %s" % meta["date"], ""]
    if meta.get("stopped"):
        lines += ["**Partial run: %s.** The numbers below cover only what ran." % meta["stopped"],
                  ""]
        if not meta.get("judged") and not meta.get("no_judge"):
            lines += [("The judge stopped before every pair was judged" if judgments else
                       "The judge did not run: the run stopped first") + ", so pairs with a "
                      "failed session are not scored by rule either.", ""]
    notes = ["%s was replaced during the run: the file under that name is not the one the "
             "harness wrote, which may now be under another name" % name
             for name in meta.get("replaced") or []] + list(notes)
    if notes:
        lines += ["Not read from the record files:", ""] + ["- %s." % n for n in notes] + [""]
    lines += [verdict, ""]
    reasons = ["%s %s" % (name, s["reading"]) for name, s in sorted(t["signals"].items())]
    lines += ["Signals: %s." % (", ".join(reasons) or "none had data"), ""]

    lines += ["## Overall", "", "| Measure | A | B | Effect [95% CI] | Reading |",
              "|---|---|---|---|---|"]
    s = t["signals"]
    if "completion" in s:
        c = s["completion"]
        lines.append("| Task sessions completed | %s | %s | B−A %+d pts [%+d, %+d] | %s |" % (
            frac(t["completion"]["A"]), frac(t["completion"]["B"]), round(100 * c["value"]),
            round(100 * c["lo"]), round(100 * c["hi"]), c["reading"]))
    if "checks" in s:
        c = s["checks"]
        lines.append("| Task runs passing every check | %s | %s | B−A %+d pts [%+d, %+d] | %s |" % (
            frac(t["checks"]["A"]), frac(t["checks"]["B"]), round(100 * c["value"]),
            round(100 * c["lo"]), round(100 * c["hi"]), c["reading"]))
    if "judge" in s:
        j, jt = s["judge"], t["judge"]
        lines.append("| Blind judge: B wins / ties / A wins%s | | %d / %d / %d "
                     "| B share %s [%s, %s] | %s |" % (" (%d decided by a failure)" % jt["by_rule"] if jt["by_rule"]
                                  else "", jt["B"], jt["tie"], jt["A"], pct(j["value"]),
                                  pct(j["lo"]), pct(j["hi"]), j["reading"]))
    if "trigger" in s:
        g = s["trigger"]
        lines.append("| Trigger right (picked on tasks, not on near-misses) | %s | %s | B−A %+d pts"
                     " [%+d, %+d] | %s |" % (
                         frac(t["trigger"]["A"]["right"]), frac(t["trigger"]["B"]["right"]),
                         round(100 * g["value"]), round(100 * g["lo"]), round(100 * g["hi"]),
                         g["reading"]))
    for d in dims:
        lines.append("| Judge score: %s (mean, 1-5) | %s | %s | | |" % (
            d, score(t["dims"][d]["A"]), score(t["dims"][d]["B"])))
    c = t["completion"]
    lines += ["", "Completion: %d of %d planned task pairs completed on both sides (a verdict "
              "other than worse needs %s, and the same number of failed sessions for A and B)."
              "%s%s" % (c["complete_pairs"], c["planned"], pct(MIN_COMPLETE),
                        " **Insufficient.**" if c["insufficient"] else "",
                        " **Asymmetric.**" if c["asymmetric"] else "")]
    lines.append("")

    head = "| Task | A checks | B checks | Judge B/tie/A |" + "".join(
        " %s A/B |" % d for d in dims)
    lines += ["## Per task", "", head, "|---" * (4 + len(dims)) + "|"]
    for task, row in sorted(t["tasks"].items()):
        lines.append("| %s | %s | %s | %d/%d/%d |" % ((task, frac(row["A"]), frac(row["B"]))
                                                      + tuple(row["judge"])) + "".join(
            " %s / %s |" % (score(row["dims"][d]["A"]), score(row["dims"][d]["B"]))
            for d in dims))
    lines.append("")

    lines += ["## Trigger", "", "| | A | B |", "|---|---|---|"]
    nm = t["near_miss"]
    if not any(r.get("skill_used") is not None for r in records):
        lines += ["| (not measured: the profile cannot see which skill was picked) | | |"]
    else:
        lines += ["| Picked on task prompts | %s | %s |" % (
            frac(t["trigger"]["A"]["picked"]), frac(t["trigger"]["B"]["picked"])),
                  "| Picked on near-miss prompts | %s | %s |" % (
            frac(t["trigger"]["A"]["near_miss_picked"]),
            frac(t["trigger"]["B"]["near_miss_picked"]))]
    if nm["pairs"]:
        lines.append("| Near-miss sessions failed | %s | %s |" % tuple(
            frac((nm[v][1] - nm[v][0], nm[v][1])) for v in ("A", "B")))
        lines += ["", "Only pairs (one prompt, one repeat, A and B) where both sessions "
                  "completed are counted. Near-miss: %d of %d pairs completed on both sides (a "
                  "verdict other than worse needs %s, and the same number of failed sessions for A and B)."
                  "%s%s%s" % (
                      nm["complete_pairs"], nm["pairs"], pct(MIN_COMPLETE),
                      " %d near-miss sessions (each failed one and its partner) are left out of "
                      "the trigger counts." % nm["left_out"] if nm["left_out"] else "",
                      " **Insufficient.**" if nm["insufficient"] else "",
                      " **Asymmetric.**" if nm["asymmetric"] else "")]
    lines.append("")

    parts = spend(records, judgments)
    total = sum(p[1] for p in parts.values())
    lines += ["## Cost and time", "", "| Part | Sessions | Spend (USD) | Time |", "|---|---|---|---|"]
    for name, (n, usd, secs, _) in parts.items():
        lines.append("| %s | %d | %.2f | %s |" % (name, n, usd, clock(secs)))
    unknown = sum(p[3] for p in parts.values())
    lines += ["| **Total** | %d | **%.2f** of %.2f cap | %s |" % (
        sum(p[0] for p in parts.values()), total, meta["max_cost"],
        clock(sum(p[2] for p in parts.values()))), ""]
    if unknown:
        lines += ["%d sessions reported no cost; each is counted at its cap." % unknown, ""]

    def item(r, why):
        return "- %s %s repeat %d, %s: %s" % (r["kind"], r["task"], r["repeat"] + 1, r["version"],
                                              why)

    if t["failed"]:
        lines += ["## Failed sessions", "", "A failed task session counts above as not "
                  "completed and failing every check, and loses its judged pair. A failed "
                  "session of either kind is left out of the trigger counts with its partner; "
                  "near-miss failures on too many prompts, or in different numbers for A and B, "
                  "make the run inconclusive where it would read better or no detectable "
                  "difference.",
                  ""]
        lines += [item(r, r["error"] + (" (its record could not be written: %s)"
                                        % r.get("write_error") if r.get("lost") else ""))
                  for r in t["failed"]] + [""]
    problems = [item(r, "infrastructure: %s" % r["error"]) for r in t["infra"]]
    problems += [item(r, "its partner did not run or could not start") for r in t["unpaired"]]
    problems += ["- judge %s repeat %d: %s" % (j["task"], j["repeat"] + 1, j.get("error")
                                               or "reply could not be read")
                 for j in judgments if not j.get("verdict")]
    if problems:
        lines += ["## Left out", "", "These are not in the numbers above.", ""]
        lines += problems + [""]

    lines += ["## Reading this", "",
              "A session that failed after the agent started counts against its version; one the "
              "harness could not start is left out with its partner. A judgment that could not "
              "be read is left out, and a run with one cannot read better or no detectable "
              "difference. A failed session is no trigger observation: it and its partner are "
              "left out of the trigger counts, and near-miss failures, like task failures, "
              "cannot make a version read better or no different. "
              "Intervals are 95%: Newcombe's hybrid score interval for the differences, Wilson's "
              "for the judge's share. A signal reads worse or better only when its whole interval "
              "is on one side. Runs of the same task are treated as independent, which they are "
              "not quite, so the intervals are a little narrow. No detectable difference means "
              "this N could not see one; more repeats can.", ""]
    return "\n".join(lines), t
