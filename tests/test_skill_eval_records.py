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

import pytest

from test_skill_eval import (GOOD_SKILL, env, needs_handles, report, skill_eval,  # noqa: F401
                             variant)
from test_skill_eval_rlimits import harness, needs_prlimit, run_argv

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
@needs_prlimit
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
@needs_prlimit
def test_a_row_lost_to_the_file_size_hard_limit_is_kept_and_counted(env):
    # B's fifth session, the last task row: the cap is the size of nine rows, so its own row
    # does not fit but meta.json and the report do.
    _, want = control(env, HARMFUL)
    out_dir = env["tmp"] / "out-fsize-last"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 5 %s\nCAP-RECORDS hard 0\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir))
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
@needs_prlimit
def test_a_session_that_caps_the_harness_file_size_hard_limit_is_named(env):
    # The hard limit is not raised again: B's row cannot be written, and nor, at this size, can
    # meta.json or the report. The row is named on stderr, and the run exits 3.
    out_dir = env["tmp"] / "out-fsize-hard"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", HARMFUL + "NTH 1 %s\nCAP-RECORDS hard 0\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir))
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
@needs_prlimit
def test_a_row_cut_short_by_the_file_size_limit_is_cut_back_off(env):
    out_dir = env["tmp"] / "out-fsize-part"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nCAP-RECORDS hard 100\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"),
                  FAKE_OUT=str(out_dir))
    assert out["code"] == 3
    assert [(r["task"], r["version"]) for r in whole_lines(out_dir / "runs.jsonl")] == [
        ("widget-1", "A")]
    assert "task widget-1 repeat 1, B" in out["stderr"], out["stderr"][-2000:]


@needs_handles
@needs_prlimit
def test_a_meta_file_that_cannot_be_written_exits_3_on_stderr(env):
    out_dir = env["tmp"] / "out-fsize-1"
    counter = env["tmp"] / "b-sessions"
    b = variant(env, "b", GOOD_SKILL + "\nNTH 1 %s\nLOWER-HARD FSIZE 1\n" % counter)
    out = harness(env, argv=run_argv(env, b, out_dir, "--repeats", "1", "--no-trigger"))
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
def test_the_harness_ignores_sigxcpu_while_it_runs_and_puts_it_back(env, monkeypatch):
    before = signal.getsignal(signal.SIGXCPU)
    seen = []
    real = skill_eval.runner.harness_limits

    def harness_limits():
        seen.append(signal.getsignal(signal.SIGXCPU))
        return real()

    monkeypatch.setattr(skill_eval.runner, "harness_limits", harness_limits)
    code, _ = run_to(env, env["a"], "out-xcpu", "--no-judge")
    assert code == 0
    assert seen and seen[0] == signal.SIG_IGN
    assert signal.getsignal(signal.SIGXCPU) == before
