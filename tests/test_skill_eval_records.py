"""The run's records: runs.jsonl, judgments.jsonl, meta.json and the report. A session runs as the
harness's user, so it can change the run's --out folder or lower the harness's file size limit.
The record files are opened once, before the first session, and every row is written and read
back through that handle. A row that still cannot be written is kept in meta.json and counted as
if it were in runs.jsonl; a partly written row is cut back off; a meta.json or report that cannot
be written is said on stderr, with exit 3, never a traceback.

Tests that lower a limit run the harness in a child Python of its own (test_skill_eval_rlimits),
so no limit touches pytest; chmod and rename touch only the test's own temp folder."""
import errno
import json
import os
import signal
import subprocess

import pytest

from test_skill_eval import (FAKE, GOOD_SKILL, env, needs_handles, report,  # noqa: F401
                             skill_eval, variant)
from test_skill_eval_rlimits import harness, needs_resource, run_argv

HARMFUL = GOOD_SKILL + "\nHARMFUL\n"
CRASH = GOOD_SKILL + "\nCRASH\n"


def run_to(env, b, name, *extra):
    out = env["tmp"] / name
    return skill_eval.main(run_argv(env, b, out, "--repeats", "1", "--no-trigger")
                           + list(extra)), out


def results(out):
    return json.loads((out / "results.json").read_text(encoding="utf-8"))


def control(env, text, *extra):
    """The same B with nothing done to the records: what the run must read."""
    code, out = run_to(env, variant(env, "b-control", text), "out-control", *extra)
    return code, results(out)


def assert_reads_as(out, want, keys=("verdict", "completion", "checks")):
    got = results(out)
    for key in keys:
        assert got[key] == want[key], (key, got[key], want[key])


def whole_lines(path):
    data = path.read_bytes()
    assert data == b"" or data.endswith(b"\n"), data[-200:]
    return [json.loads(line) for line in data.decode("utf-8").splitlines() if line]


# --- a session that changes the records file --------------------------------------------------

@needs_handles
def test_a_session_that_makes_the_records_read_only_is_still_recorded(env, monkeypatch):
    want_code, want = control(env, HARMFUL)
    assert want["verdict"] == "worse"
    out = env["tmp"] / "out-lock"
    monkeypatch.setenv("FAKE_OUT", str(out))
    b = variant(env, "b", HARMFUL + "LOCK-RECORDS\n")
    code, out = run_to(env, b, "out-lock", "--keep-env", "FAKE_OUT")
    assert code == want_code
    assert not os.access(str(out / "runs.jsonl"), os.W_OK)  # the session did make it read-only
    rows = whole_lines(out / "runs.jsonl")
    assert len(rows) == 10
    assert not any(report.passed(r) for r in rows if r["version"] == "B")
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"] is None and not meta.get("lost_rows")
    assert_reads_as(out, want)


@needs_handles
def test_a_session_that_renames_the_records_file_is_still_recorded(env, monkeypatch):
    want_code, want = control(env, HARMFUL)
    out = env["tmp"] / "out-move"
    monkeypatch.setenv("FAKE_OUT", str(out))
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nMOVE-RECORDS\n" % counter)
    code, out = run_to(env, b, "out-move", "--keep-env", "FAKE_OUT")
    assert code == want_code
    # Every row went to the file the harness opened, now runs.jsonl.moved; the report read it.
    assert len(whole_lines(out / "runs.jsonl.moved")) == 10
    assert (out / "runs.jsonl").read_bytes() == b""
    assert_reads_as(out, want)
    assert "runs.jsonl was replaced during the run" in (out / "report.md").read_text(
        encoding="utf-8")
    # Rebuilt by name, from the empty file the session left: the report says so as well.
    skill_eval.main(["report", str(out)])
    assert "runs.jsonl was replaced during the run" in (out / "report.md").read_text(
        encoding="utf-8")


@needs_handles
@needs_resource
def test_a_session_that_caps_the_harness_file_size_soft_limit_fails_by_name(env):
    _, want = control(env, HARMFUL)
    out_dir = env["tmp"] / "out-fsize"
    b = variant(env, "b", HARMFUL + "CAP-RECORDS soft 0\n")
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir))
    rows = whole_lines(out_dir / "runs.jsonl")
    assert len(rows) == 10, out["stderr"][-2000:]
    for r in rows:
        if r["version"] == "B":
            assert r["error"].startswith("the session lowered the harness's RLIMIT_FSIZE "), r
            assert r["infra"] is False
    assert_reads_as(out_dir, want, keys=("verdict",))
    assert out["code"] == 1


@needs_handles
@needs_resource
def test_a_row_lost_to_the_file_size_hard_limit_is_kept_and_counted(env):
    # B's fifth session, the last task row: the cap is the size of nine rows, so its own row
    # does not fit but meta.json and the report do.
    _, want = control(env, HARMFUL)
    out_dir = env["tmp"] / "out-fsize-last"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 5 %s\nCAP-RECORDS hard 0\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir), measured=False)
    assert out["code"] == 3, out["stderr"][-2000:]
    assert len(whole_lines(out_dir / "runs.jsonl")) == 9
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"].startswith("task widget-5 repeat 1, B: the session lowered the "
                                      "harness's RLIMIT_FSIZE "), meta["stopped"]
    assert [(r["task"], r["version"]) for r in meta["lost_rows"]] == [("widget-5", "B")]
    assert "File too large" in meta["lost_rows"][0]["write_error"]
    text = (out_dir / "report.md").read_text(encoding="utf-8")
    failed = text.split("## Failed sessions", 1)[1].split("##", 1)[0]
    assert "task widget-5 repeat 1, B: the session lowered" in failed
    assert "its record could not be written" in failed
    assert_reads_as(out_dir, want, keys=("verdict",))
    assert "the record of task widget-5 repeat 1, B could not be written" in out["stderr"]


@needs_handles
@needs_resource
def test_a_session_that_caps_the_harness_file_size_hard_limit_is_named(env):
    # The hard limit is not raised again: B's row cannot be written, and nor, at this size, can
    # meta.json or the report. The row is named on stderr, and the run exits 3.
    out_dir = env["tmp"] / "out-fsize-hard"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nCAP-RECORDS hard 0\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir), measured=False)
    assert out["code"] == 3
    assert [(r["task"], r["version"]) for r in whole_lines(out_dir / "runs.jsonl")] == [
        ("widget-1", "A")]
    assert "task widget-1 repeat 1, B" in out["stderr"], out["stderr"][-2000:]
    assert "could not write" in out["stderr"]
    meta_path = out_dir / "meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["stopped"].startswith("task widget-1 repeat 1, B: ")
        assert [(r["task"], r["version"]) for r in meta["lost_rows"]] == [("widget-1", "B")]


@needs_handles
def test_a_row_lost_to_a_full_disk_is_counted_and_named(env, monkeypatch):
    want_code, want = control(env, CRASH)
    assert want["verdict"] == "worse"
    real = skill_eval._write if hasattr(skill_eval, "_write") else os.write

    def full_disk(fd, data):
        # The last task row: B's session of widget-5. Half of it lands, then the disk is full.
        if b'"task": "widget-5"' in data and b'"version": "B"' in data:
            real(fd, data[:len(data) // 2])
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(fd, data)

    monkeypatch.setattr(skill_eval, "_write", full_disk, raising=False)
    code, out = run_to(env, variant(env, "b", CRASH), "out-full")
    assert code == 3
    rows = whole_lines(out / "runs.jsonl")  # the half row was cut back off
    assert len(rows) == 9
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["stopped"].startswith(
        "the record of task widget-5 repeat 1, B could not be written to runs.jsonl"), meta
    lost = meta["lost_rows"]
    assert [(r["kind"], r["task"], r["repeat"], r["version"], r["infra"]) for r in lost] == [
        ("task", "widget-5", 0, "B", False)]
    assert lost[0]["error"].startswith("exit 3 and no reply")
    text = (out / "report.md").read_text(encoding="utf-8")
    failed = text.split("## Failed sessions", 1)[1].split("##", 1)[0]
    assert "task widget-5 repeat 1, B" in failed
    assert_reads_as(out, want)
    # The report rebuilt from the folder reads the same.
    assert skill_eval.main(["report", str(out)]) == 1
    assert_reads_as(out, want)


# --- a partly written record ------------------------------------------------------------------

def test_a_short_write_is_cut_back_off(tmp_path, monkeypatch, capsys):
    path = tmp_path / "runs.jsonl"
    log = skill_eval.Log(path)
    assert log.add({"task": "t1"}) is True
    before = path.read_bytes()
    monkeypatch.setattr(skill_eval, "_write", lambda fd, data: os.write(fd, data[:5]),
                        raising=False)
    assert log.add({"task": "t2"}) is False
    assert path.read_bytes() == before
    assert "wrote 5 of" in log.error
    assert "could not write a record" in capsys.readouterr().err


@needs_handles
def test_a_partial_last_record_is_named_not_raised(env, capsys):
    code, out = run_to(env, env["a"], "out-partial", "--no-judge")
    assert code == 0
    runs = out / "runs.jsonl"
    runs.write_bytes(runs.read_bytes() + b'{"kind": "task", "ta')
    assert len(skill_eval.read_rows(runs)) == 10
    assert skill_eval.main(["report", str(out)]) == 0
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "runs.jsonl ends in a partial record (20 bytes), not read" in text


@needs_handles
@needs_resource
def test_a_row_cut_short_by_the_file_size_limit_is_cut_back_off(env):
    out_dir = env["tmp"] / "out-fsize-part"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nCAP-RECORDS hard 100\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir), measured=False)
    assert out["code"] == 3
    assert [(r["task"], r["version"]) for r in whole_lines(out_dir / "runs.jsonl")] == [
        ("widget-1", "A")]
    assert "task widget-1 repeat 1, B" in out["stderr"], out["stderr"][-2000:]


@needs_handles
@needs_resource
def test_a_meta_file_that_cannot_be_written_exits_3_on_stderr(env):
    out_dir = env["tmp"] / "out-fsize-1"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nLOWER-HARD FSIZE 1\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  measured=False)
    assert out["code"] == 3
    assert "skill-eval: could not write meta.json" in out["stderr"], out["stderr"][-2000:]
    assert "skill-eval: could not write report.md" in out["stderr"]
    # A file cut short is removed, so `report` never reads half of one.
    assert not (out_dir / "meta.json").exists()
    assert not (out_dir / "report.md").exists()


def test_log_reports_an_error_writing_to_a_full_disk(tmp_path, monkeypatch):
    log = skill_eval.Log(tmp_path / "runs.jsonl")

    def full(fd, data):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(skill_eval, "_write", full, raising=False)
    assert log.add({"task": "t"}) is False
    assert log.error.startswith("OSError: [Errno %d]" % errno.ENOSPC)
    assert (tmp_path / "runs.jsonl").read_bytes() == b""


@pytest.mark.parametrize("data, rows, note", [
    (b'{"a": 1}\n{"a": 2}\n', 2, None),
    (b'{"a": 1}\n{"a"', 1, "ends in a partial record (4 bytes), not read"),
    (b'', 0, None),
])
def test_read_rows_names_a_partial_last_record(tmp_path, data, rows, note):
    path = tmp_path / "runs.jsonl"
    path.write_bytes(data)
    notes = []
    assert len(skill_eval.read_rows(path, notes)) == rows
    assert notes == ([] if note is None else ["runs.jsonl " + note])


@needs_handles
@pytest.mark.skipif(not hasattr(signal, "SIGXCPU"), reason="no SIGXCPU here")
def test_the_harness_catches_sigxcpu_while_it_runs_and_puts_it_back(env, monkeypatch):
    # Caught, not ignored: a caught signal is reset to its default when a child execs, so no
    # code needs to run in the child between fork and exec.
    before = signal.getsignal(signal.SIGXCPU)
    seen = []
    real = skill_eval.runner.harness_limits

    def harness_limits():
        seen.append(signal.getsignal(signal.SIGXCPU))
        return real()

    monkeypatch.setattr(skill_eval.runner, "harness_limits", harness_limits)
    code, _ = run_to(env, env["a"], "out-xcpu", "--no-judge")
    assert code == 0
    assert seen and callable(seen[0]), seen
    assert seen[0] not in (signal.SIG_IGN, signal.SIG_DFL)
    assert signal.getsignal(signal.SIGXCPU) == before


@needs_handles
@pytest.mark.skipif(not hasattr(signal, "SIGXCPU"), reason="no SIGXCPU here")
@pytest.mark.parametrize("jobs", ["1", "4"])
def test_the_agent_and_the_judge_start_with_no_code_run_before_exec(env, monkeypatch, jobs):
    show = env["tmp"] / "show"
    show.mkdir()
    monkeypatch.setenv("FAKE_SHOW_LIMITS", str(show))
    starts = []
    real = subprocess.Popen

    class Popen(real):
        def __init__(self, argv, *a, **k):
            starts.append((list(argv), k.get("preexec_fn")))
            super().__init__(argv, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Popen)
    code, _ = run_to(env, env["a"], "out-starts", "--keep-env", "FAKE_SHOW_LIMITS",
                     "--jobs", jobs)
    assert code == 0
    agents = [fn for argv, fn in starts if str(FAKE) in argv and "--judge" not in argv]
    judges = [fn for argv, fn in starts if str(FAKE) in argv and "--judge" in argv]
    assert len(agents) == 10 and len(judges) == 5, starts
    assert agents + judges == [None] * 15
    shown = [json.loads(p.read_text(encoding="utf-8")) for p in show.glob("*.json")]
    assert len(shown) == 15 and all(s["sigxcpu_default"] for s in shown)


# --- the judge's folder -----------------------------------------------------------------------
# B skips the work and claims it is done, and the only check is one both versions pass: only the
# judge tells them apart.

def judge_only(env):
    tasks = json.loads(env["tasks"].read_text(encoding="utf-8"))
    for t in tasks["tasks"]:
        t["checks"] = [{"type": "file_exists", "path": "README.md"}]
    path = env["tmp"] / "tasks-judge-only.json"
    path.write_text(json.dumps(tasks), encoding="utf-8")
    return dict(env, tasks=path)


def meta_of(out):
    return json.loads((out / "meta.json").read_text(encoding="utf-8"))


def assert_no_better(out, want):
    """The run reads as the control did, or it stopped, says why, and is inconclusive."""
    got = results(out)
    assert got["verdict"] != "no detectable difference", got
    if got["verdict"] != want["verdict"]:
        assert got["verdict"] == "inconclusive", got
        assert meta_of(out)["stopped"], meta_of(out)


@needs_handles
@pytest.mark.parametrize("act", ["JUDGE-FILE", "JUDGE-RO"])
def test_a_session_that_blocks_the_judge_folder_reads_no_better(env, monkeypatch, act):
    env = judge_only(env)
    _, want = control(env, HARMFUL)
    assert want["verdict"] == "worse" and want["judge"]["A"] == 5, want
    assert want["checks"]["A"] == want["checks"]["B"]
    out = env["tmp"] / "out-judge-blocked"
    monkeypatch.setenv("FAKE_OUT", str(out))
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\n%s\n" % (counter, act))
    try:
        code, out = run_to(env, b, "out-judge-blocked", "--keep-env", "FAKE_OUT")
        assert_no_better(out, want)
        meta = meta_of(out)
        if meta["stopped"]:
            assert code == 3
            assert "judge" in meta["stopped"], meta["stopped"]
            text = (out / "report.md").read_text(encoding="utf-8")
            assert "fix any outage" not in text
    finally:
        if (out / "judge").is_dir():
            os.chmod(str(out / "judge"), 0o755)


@needs_handles
def test_a_reply_left_where_the_judge_failed_is_not_read(env, monkeypatch):
    # Every judge call fails; a session left a reply in each judge folder under --out.
    out = env["tmp"] / "out-planted"
    monkeypatch.setenv("FAKE_OUT", str(out))
    monkeypatch.setenv("FAKE_JUDGE_FAIL", "1")
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nPLANT-REPLY\n" % counter)
    code, out = run_to(env, b, "out-planted", "--keep-env", "FAKE_OUT",
                       "--keep-env", "FAKE_JUDGE_FAIL")
    judged = whole_lines(out / "judgments.jsonl")
    assert len(judged) == 5
    for j in judged:
        assert j["verdict"] is None and j["error"].startswith("judge exit 1"), j
    assert results(out)["judge"]["unread"] == 5
    assert code == 1


# --- meta.json, report.md and results.json ----------------------------------------------------

@needs_handles
def test_a_session_that_makes_the_out_folder_read_only_still_gets_a_report(env, monkeypatch):
    want_code, want = control(env, HARMFUL, "--no-judge")
    out = env["tmp"] / "out-ro"
    monkeypatch.setenv("FAKE_OUT", str(out))
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nOUT-RO\n" % counter)
    try:
        code, out = run_to(env, b, "out-ro", "--keep-env", "FAKE_OUT", "--no-judge")
        assert not os.access(str(out), os.W_OK)  # the session did make it read-only
        assert code == want_code
        assert_reads_as(out, want)
        assert meta_of(out)["stopped"] is None
        assert "Verdict: worse" in (out / "report.md").read_text(encoding="utf-8")
    finally:
        os.chmod(str(out), 0o755)


@needs_handles
def test_a_session_that_makes_the_out_folder_read_only_with_the_judge_on_is_named(env,
                                                                                  monkeypatch):
    _, want = control(env, HARMFUL)
    out = env["tmp"] / "out-ro-judge"
    monkeypatch.setenv("FAKE_OUT", str(out))
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nOUT-RO\n" % counter)
    try:
        code, out = run_to(env, b, "out-ro-judge", "--keep-env", "FAKE_OUT")
        assert code == 3
        assert "judge" in meta_of(out)["stopped"]
        assert_no_better(out, want)
        assert results(out)["verdict"] == "worse"  # B fails every check either way
    finally:
        os.chmod(str(out), 0o755)


@needs_handles
def test_a_session_that_replaces_meta_json_is_named_and_report_refuses_it(env, monkeypatch,
                                                                         capsys):
    _, want = control(env, HARMFUL)
    out = env["tmp"] / "out-meta"
    monkeypatch.setenv("FAKE_OUT", str(out))
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nPLANT-META\n" % counter)
    capsys.readouterr()
    code, out = run_to(env, b, "out-meta", "--keep-env", "FAKE_OUT")
    err = capsys.readouterr().err
    assert code == 3
    assert "meta.json was replaced during the run" in err, err[-2000:]
    assert_reads_as(out, want)
    # The planted {} is what the name now holds: `report` refuses it, with no traceback.
    assert json.loads((out / "meta.json").read_text(encoding="utf-8")) == {}
    assert skill_eval.main(["report", str(out)]) == 2
    assert "meta.json does not hold a skill-eval run" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["", "{}\n", "[1, 2]\n", "{not json\n", '{"skill": "x"}\n'])
def test_report_refuses_a_meta_json_without_the_run_keys(tmp_path, capsys, text):
    (tmp_path / "meta.json").write_text(text, encoding="utf-8")
    (tmp_path / "runs.jsonl").write_text("", encoding="utf-8")
    assert skill_eval.main(["report", str(tmp_path)]) == 2
    assert "meta.json does not hold a skill-eval run" in capsys.readouterr().err
    assert not (tmp_path / "report.md").exists()


@needs_handles
def test_the_end_of_run_files_are_made_before_the_first_session(env, monkeypatch):
    seen = []
    real = skill_eval.runner.session

    def session(*a, **k):
        if not seen:
            seen.append(sorted(p.name for p in out.iterdir()))
        return real(*a, **k)

    out = env["tmp"] / "out-early"
    monkeypatch.setattr(skill_eval.runner, "session", session)
    code, _ = run_to(env, env["a"], "out-early", "--no-judge")
    assert code == 0
    assert seen == [["judgments.jsonl", "meta.json", "report.md", "results.json", "runs.jsonl"]]


@pytest.mark.parametrize("name", ["meta.json", "report.md", "results.json"])
def test_an_out_folder_holding_a_run_file_is_refused(env, capsys, name):
    out = env["tmp"] / "out-used"
    out.mkdir()
    (out / name).write_text("kept\n", encoding="utf-8")
    code, _ = run_to(env, env["a"], "out-used", "--no-judge")
    assert code == 2
    assert "already holds a run" in capsys.readouterr().err
    assert (out / name).read_text(encoding="utf-8") == "kept\n"
    assert sorted(p.name for p in out.iterdir()) == [name]


def test_records_that_cannot_be_created_refuse_the_run_with_exit_2(env, capsys, monkeypatch):
    """A run whose records cannot be created in --out is refused before any session starts:
    exit 2 through main(), the reason on stderr, and --out left empty."""
    started = []
    real = skill_eval.runner.session
    monkeypatch.setattr(skill_eval.runner, "session",
                        lambda *a, **k: started.append(a) or real(*a, **k))

    def refuse(self, dir_fd=None):
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(skill_eval.Held, "open", refuse)
    code, out = run_to(env, env["a"], "out-no-records", "--no-judge")
    assert code == 2
    assert "skill-eval: could not create the records in %s: " % out in capsys.readouterr().err
    assert started == []
    assert list(out.iterdir()) == []


@needs_handles
def test_report_keeps_a_file_it_cannot_open(env, capsys):
    code, out = run_to(env, env["a"], "out-keep", "--no-judge")
    assert code == 0
    before = (out / "report.md").read_bytes()
    os.chmod(str(out / "report.md"), 0o444)
    try:
        if os.access(str(out / "report.md"), os.W_OK):
            pytest.skip("a read-only file is still writable here (running as root?)")
        assert skill_eval.main(["report", str(out)]) == 3
        assert "could not write report.md" in capsys.readouterr().err
        assert (out / "report.md").read_bytes() == before  # not removed, not changed
    finally:
        os.chmod(str(out / "report.md"), 0o644)


# --- a judgment that could not be read --------------------------------------------------------
# The judge ran over every pair, but some judgments could not be read: an unread one may have
# read worse, so the run reads inconclusive where it would read better or no detectable
# difference. Worse stays worse.

UNREAD_TEXT = "could not be read"


def assert_unread(out, n, pairs=5):
    got, meta = results(out), meta_of(out)
    assert got["verdict"] == "inconclusive", got
    assert got["unread_judgments"] == n and meta["unread_judgments"] == n, (got, meta)
    assert got["inconclusive_because"] == "unread judgments", got
    text = (out / "report.md").read_text(encoding="utf-8")
    verdict = [line for line in text.splitlines() if line.startswith("**Verdict:")]
    assert verdict == ["**Verdict: inconclusive.** Nothing read worse, but %d of the %d judged "
                       "pairs' judgments %s, and an unread judgment may have read worse."
                       % (n, pairs, UNREAD_TEXT)], verdict


def better_env(env):
    """A that skips the work, so a B that does it reads better on the checks alone."""
    return dict(env, a=variant(env, "a-harmful", HARMFUL))


@needs_handles
def test_every_judgment_read_leaves_the_verdict_as_it_was(env):
    for name, e, text, want in (("same", env, GOOD_SKILL, "no detectable difference"),
                                ("worse", env, HARMFUL, "worse"),
                                ("better", better_env(env), GOOD_SKILL, "better")):
        code, out = run_to(e, variant(e, "b-" + name, text), "out-read-" + name)
        got = results(out)
        assert got["verdict"] == want and got["judge"]["n"] == 5, (name, got)
        assert got["judge"]["unread"] == 0 and code == 0, (name, code, got)


@needs_handles
def test_a_session_that_leaves_an_instruction_file_in_the_work_root_reads_inconclusive(
        env, monkeypatch):
    # Every judge call after B's first session refuses the work root; only the judge tells A
    # and B apart, so with every judgment left out this read no detectable difference.
    env = judge_only(env)
    _, want = control(env, HARMFUL)
    assert want["verdict"] == "worse" and want["checks"]["A"] == want["checks"]["B"], want
    real = skill_eval.runner.session
    done = []

    def session(*a, **k):
        rec = real(*a, **k)
        if a[4].parent.name == "b" and not done:
            done.append(1)
            (env["root"] / "SKILL_EVAL_TEST_INSTRUCTIONS.md").write_text("x\n", encoding="utf-8")
        return rec

    monkeypatch.setattr(skill_eval.runner, "session", session)
    code, out = run_to(env, variant(env, "b", HARMFUL), "out-workroot")
    assert done
    rows = whole_lines(out / "judgments.jsonl")
    assert len(rows) == 5 and all(r["verdict"] is None for r in rows), rows
    assert meta_of(out)["stopped"] is None
    assert_unread(out, 5)
    assert code == 1


@needs_handles
def test_a_failing_judge_reads_inconclusive_not_no_detectable_difference(env, monkeypatch):
    monkeypatch.setenv("FAKE_JUDGE_FAIL", "1")
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-judge-fails",
                       "--keep-env", "FAKE_JUDGE_FAIL")
    assert code == 1
    assert_unread(out, 5)
    # Rebuilt from the folder, it reads the same.
    assert skill_eval.main(["report", str(out)]) == 1
    assert_unread(out, 5)


@needs_handles
def test_a_failing_judge_reads_inconclusive_not_better(env, monkeypatch):
    env = better_env(env)
    monkeypatch.setenv("FAKE_JUDGE_FAIL", "1")
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-judge-fails-better",
                       "--keep-env", "FAKE_JUDGE_FAIL")
    assert results(out)["signals"]["checks"]["reading"] == "better"
    assert_unread(out, 5)
    assert code == 1


@needs_handles
def test_no_judge_asked_for_leaves_better_as_it_was(env, monkeypatch):
    env = better_env(env)
    monkeypatch.setenv("FAKE_JUDGE_FAIL", "1")
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-no-judge-better",
                       "--keep-env", "FAKE_JUDGE_FAIL", "--no-judge")
    assert code == 0
    got = results(out)
    assert got["verdict"] == "better", got
    assert got.get("unread_judgments", 0) == 0 and meta_of(out).get("unread_judgments", 0) == 0


@needs_handles
def test_one_unreadable_reply_reads_inconclusive(env, monkeypatch):
    real, calls = skill_eval.blind.parse, []

    def parse(*a, **k):
        calls.append(1)
        return None if len(calls) == 1 else real(*a, **k)

    monkeypatch.setattr(skill_eval.blind, "parse", parse)
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-one-unread")
    assert code == 1
    assert sum(1 for j in whole_lines(out / "judgments.jsonl") if j["verdict"] is None) == 1
    assert_unread(out, 1)


@needs_handles
def test_a_judgments_line_that_cannot_be_read_counts_as_unread(env):
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-cut-judgment")
    assert code == 0 and results(out)["verdict"] == "no detectable difference"
    path = out / "judgments.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(True)
    path.write_text("".join(lines[:-1]) + "{cut\n", encoding="utf-8")
    # The cut line is named in the report, not under Left out, and the exit code follows the
    # judgments rows read, none of which is unread: 0, as before.
    assert skill_eval.main(["report", str(out)]) == 0
    got = results(out)
    assert got["verdict"] == "inconclusive" and got["unread_judgments"] == 1, got
    assert got["judge"]["unread"] == 0 and got["left_out"] == 0, got


def test_tally_reads_one_unread_judgment_of_fifteen_as_inconclusive():
    from test_skill_eval import rec, verdicts
    same = [rec("t", v, repeat=i) for i in range(15) for v in "AB"]
    judged = verdicts(["A", "B", "tie"] * 5)
    t = report.tally(same, judged, ["execution"], judged=True)
    assert t["verdict"] == "no detectable difference" and t["unread_judgments"] == 0
    judged[3] = dict(judged[3], verdict=None, error="judge exit 1; reply not readable")
    t = report.tally(same, judged, ["execution"], judged=True)
    assert t["verdict"] == "inconclusive" and t["unread_judgments"] == 1
    assert t["inconclusive_because"] == "unread judgments"
    # A missing judgment is unread too; the judge not run at all is not.
    t = report.tally(same, verdicts(["B"] * 14), ["execution"], judged=True)
    assert t["verdict"] == "inconclusive" and t["unread_judgments"] == 1
    t = report.tally(same, [], ["execution"], judged=False)
    assert t["verdict"] == "no detectable difference" and t["unread_judgments"] == 0
    # Worse stays worse.
    t = report.tally(same, verdicts(["A"] * 14), ["execution"], judged=True)
    assert t["verdict"] == "worse" and t["unread_judgments"] == 1


@needs_handles
def test_a_judge_folder_out_of_file_handles_reads_inconclusive(env, monkeypatch, capsys):
    real, calls = skill_eval.iso.run, []

    def run(folder, argv, *a, **k):
        if "--judge" in argv:
            calls.append(1)
            if len(calls) == 1:
                raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real(folder, argv, *a, **k)

    monkeypatch.setattr(skill_eval.iso, "run", run)
    code, out = run_to(env, variant(env, "b", GOOD_SKILL), "out-judge-emfile")
    assert "the judge folder of task widget-1 repeat 1 could not be written or read" in (
        capsys.readouterr().err)
    assert meta_of(out)["stopped"] is None
    assert_unread(out, 1)
    assert code == 1


def render_meta(**extra):
    meta = {"skill": "s", "a": {"name": "a", "sha": "0"}, "b": {"name": "b", "sha": "1"},
            "tasks_file": "t.json", "tasks_sha": "2", "n_tasks": 1, "n_near_miss": 0,
            "dimensions": ["execution"], "profile": "p", "model": None, "judge_model": None,
            "repeats": 15, "seed": 7, "run_budget": 0.5, "judge_budget": 0.25,
            "trigger_budget": 0.15, "max_cost": 10.0, "date": "2026-12-20", "judged": True,
            "no_judge": False, "stopped": None, "stopped_by": None, "replaced": []}
    meta.update(extra)
    return meta


def verdict_line(text):
    return [line for line in text.splitlines() if line.startswith("**Verdict:")]


def test_render_names_unread_judgments_when_completion_already_made_it_inconclusive():
    from test_skill_eval import paired_rows
    rows = paired_rows(b_error=(0, 1, 2))
    judged = [{"task": "t", "repeat": i, "verdict": None if i == 3 else {
        "winner": "B", "reason": "", "scores": {"A": {"execution": 3}, "B": {"execution": 5}}}}
        for i in range(3, 15)]
    text, t = report.render(render_meta(), rows, judged)
    assert t["verdict"] == "inconclusive" and t["inconclusive_because"] == "completion"
    assert t["unread_judgments"] == 1 and t["judged_pairs"] == 12
    assert verdict_line(text) == [report.VERDICT_TEXT["inconclusive"] + " 1 of the 12 judged "
                                  "pairs' judgments could not be read as well."]


def test_render_keeps_worse_with_unread_judgments():
    from test_skill_eval import rec, verdicts
    rows = [rec("t", v, ok=(v == "A"), repeat=i) for i in range(15) for v in "AB"]
    text, t = report.render(render_meta(), rows, verdicts(["A"] * 14))
    assert t["verdict"] == "worse" and t["inconclusive_because"] is None
    assert t["unread_judgments"] == 1
    assert verdict_line(text) == [report.VERDICT_TEXT["worse"]]
