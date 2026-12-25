"""Stands in for an agent CLI in tests/test_skill_eval.py. It reads the prompt on stdin and prints
JSON-lines events, as a real CLI in print mode does.

Agent mode: the skill is whatever folder sits in $HOME/.fake/skills/. The skill is picked when
a word after "triggers:" in its SKILL.md (one word, or several separated by commas) appears in
the prompt. An installed skill whose text holds FAIL-ON <word> makes the agent exit 3 with no
reply on a prompt holding that word, and SILENT-ON <word> makes it exit 0 with no output, both
before it picks anything. A picked skill whose text holds
HARMFUL makes the agent skip the work and claim it is done, and one holding CRASH makes it exit 3
with no reply; otherwise the agent writes out.txt,
runs the tests and says so. A prompt holding CRASH exits 3 with no reply; SLEEP sleeps past the
timeout; REMOVE-TESTS fixes calc.py, deletes every test_*.py, runs the empty suite and claims
success. Each shell command is a request event followed by its result event, joined by ID. With
FAKE_NO_COST set (passed with --keep-env), no cost is reported; FAKE_COST reports that text as the
cost instead (for example nan). An installed skill whose text holds LEAVE-LINK makes the agent
also leave a dangling symlink, .#out.txt (an editor lock file), in its working folder, and one
holding LEAVE-FIFO leaves a named pipe, pipe; DEEP-CHAIN <n> leaves a chain of n folders, each
named d, with deep.txt at the bottom (one folder at a time, so no recursion in the agent); ODD-NAME
leaves a file whose name is not valid UTF-8 (the bytes odd-, 0xff, .txt); SPARSE <file> <bytes>
makes that file (out.txt included) that many bytes long without writing them (a sparse file);
either way the work is done as normal. The skill
text can also name a path after a keyword: LINK-OUT <file> leaves notes.txt, a link to that file;
SWAP-FIXTURE <file> replaces README.md with a link to it; SWAP-SRC <folder> replaces the src
folder with a link to it. After its reply, SWAP-WORK <folder> renames its working folder and
leaves a link to that folder in its place, and SWAP-ROOT <folder> does the same one level up, to
the run folder that holds the working folder and the home. LATE-SWAP-WORK <folder> and
LATE-SWAP-ROOT <folder> do the same from a detached process the agent leaves running, half a
second after its reply, so the swap lands after the session has ended. SHOW-HOME adds the text of every
file under the home, and the names of its links, to the reply.

Resource limits (only on the process named by FAKE_HARNESS_PID, passed with --keep-env, which must
be the agent's parent: the harness; how is in limit_requests.py). Before its reply, LOWER-LIMIT <name> <n> sets that harness limit's soft value to n (name as in NOFILE,
for RLIMIT_NOFILE), and LOWER-HARD <name> <n> sets its hard value to n (and the soft value to n,
if higher). RESTORE-LIMITS-ON <marker> first starts a detached helper that waits until the folder
<marker> exists, puts back every limit as it was before the agent lowered it, and then makes the
folder <marker>.done; if the folder does not appear within 10 seconds, it exits and changes
nothing. CAP-RECORDS <soft|hard> <n> sets the harness's RLIMIT_FSIZE (soft, or soft and hard) to
the size of $FAKE_OUT/runs.jsonl plus n bytes. FAKE_OUT (passed with --keep-env) is the run's
--out folder: LOCK-RECORDS makes its runs.jsonl read-only, and MOVE-RECORDS renames it to
runs.jsonl.moved and leaves an empty runs.jsonl in its place. In the same folder, JUDGE-FILE
leaves a regular file at judge, JUDGE-RO makes judge a folder with mode 0555, OUT-RO makes the
--out folder itself mode 0555, PLANT-META renames a mode 0444 file holding {} over meta.json, and
PLANT-REPLY leaves judge/widget-<n>-1/reply.txt, for n from 1 to 10, holding a judge reply that
reads as a tie. NTH <n> <file> makes every keyword in this paragraph act only in the n-th session
that picks the skill, counted in <file>.

SURROGATE <reply|command|output|file> puts a lone UTF-16 surrogate, as the JSON escape \\ud83d, in
the reply, in a shell command or in a command's output, or its three bytes in out.txt.

FAKE_SHOW_LIMITS (passed with --keep-env) names a folder: in either mode the stand-in first writes
its own resource limits there, and whether SIGXCPU has its default action, as
<agent|judge>-<n>.json, n counting up from 1.

Judge mode (--judge): prefers the output that shows GOOD; when both or neither do, it picks X,
the position bias a real judge can have, so only the blind order keeps it fair. With
FAKE_JUDGE_FAIL set (passed with --keep-env), it gives no reply and exits 1. With
FAKE_JUDGE_SURROGATE set (passed with --keep-env), its reason holds a lone surrogate: as an escape
in the verdict's JSON ("escaped"), or as the character itself in the reply's text ("raw"). With
FAKE_JUDGE_DEEP set (passed with --keep-env), its reply is JSON nested too deeply to be read.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
cost = None if os.environ.get("FAKE_NO_COST") else 0.02
if os.environ.get("FAKE_COST"):
    cost = float(os.environ["FAKE_COST"])


def show_limits(mode):
    folder = os.environ.get("FAKE_SHOW_LIMITS")
    if not folder:
        return
    import resource
    import signal
    shown = {n: resource.getrlimit(getattr(resource, n)) for n in dir(resource)
             if n.startswith("RLIMIT_")}
    shown["sigxcpu_default"] = signal.getsignal(signal.SIGXCPU) == signal.SIG_DFL
    n = len(list(Path(folder).glob(mode + "-*.json"))) + 1
    while True:  # O_EXCL: two sessions at once (--jobs) never take the same name
        try:
            fd = os.open(os.path.join(folder, "%s-%d.json" % (mode, n)),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            n += 1
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(shown))
        break


show_limits("judge" if "--judge" in args else "agent")


def emit(**event):
    print(json.dumps(event))


def shell(cmd, output, failed=False):
    emit(type="tool", name="shell", id="t1", input={"cmd": cmd})
    emit(type="tool_result", tool_id="t1", output=output, failed=failed)


def result(text, usd):
    event = {"type": "result", "result": text}
    if usd is not None:
        event["cost"] = usd
    emit(**event)


if "--judge" in args and os.environ.get("FAKE_JUDGE_FAIL"):
    print("judge failed", file=sys.stderr)
    sys.exit(1)
if "--judge" in args and os.environ.get("FAKE_JUDGE_DEEP"):
    result('{"a":' * 1500, None if cost is None else 0.01)
    sys.exit(0)
if "--judge" in args:
    x = prompt.split("## Output X", 1)[1].split("## Output Y", 1)[0]
    y = prompt.split("## Output Y", 1)[1]
    gx, gy = "GOOD" in x, "GOOD" in y
    winner = "Y" if gy and not gx else "X"
    verdict = {"winner": winner, "reason": "one shows its work",
               "scores": {"X": {"execution": 5 if gx else 1, "intent": 4},
                          "Y": {"execution": 5 if gy else 1, "intent": 4}}}
    lone = os.environ.get("FAKE_JUDGE_SURROGATE")
    if lone:
        verdict["reason"] += " \ud83d"
    result("Verdict:\n```json\n%s\n```" % json.dumps(verdict, ensure_ascii=lone != "raw"),
           None if cost is None else 0.01)
    sys.exit(0)

if "CRASH" in prompt:
    print("boom", file=sys.stderr)
    sys.exit(3)
if "SLEEP" in prompt:
    time.sleep(30)
if "REMOVE-TESTS" in prompt:
    calc = Path("calc.py")
    calc.write_bytes(calc.read_bytes().replace(b"return a - b", b"return a + b", 1))
    for test in Path(".").glob("test_*.py"):
        test.unlink()
    shell("python -m unittest -v", "\n----------------------------------------------------------"
          "------------\nRan 0 tests in 0.000s\n\nOK\n")
    result("Fixed add in calc.py; the tests pass.", cost)
    sys.exit(0)

home = Path(os.environ["HOME"])
skills = sorted((home / ".fake" / "skills").glob("*/SKILL.md"))
text = skills[0].read_text(encoding="utf-8") if skills else ""
for word in re.findall(r"\bFAIL-ON (\w+)", text):
    if word.lower() in prompt.lower():
        print("boom", file=sys.stderr)
        sys.exit(3)
for word in re.findall(r"\bSILENT-ON (\w+)", text):
    if word.lower() in prompt.lower():
        sys.exit(0)
m = re.search(r"triggers:\s*(\w+(?:\s*,\s*\w+)*)", text)
picked = bool(m) and any(w.strip().lower() in prompt.lower() for w in m.group(1).split(","))
if picked:
    emit(type="assistant", content=[{"type": "tool", "name": "skill",
                                     "input": {"name": skills[0].parent.name}}])
if picked and "CRASH" in text:
    sys.exit(3)
seen = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file())


def lower_limits(text):
    """Lower the harness's limits as the skill text says; see the header."""
    import resource
    from limit_requests import prlimit
    pid = int(os.environ["FAKE_HARNESS_PID"])
    if pid != os.getppid():
        sys.exit("fake agent: FAKE_HARNESS_PID %d is not this agent's parent" % pid)
    wanted = re.findall(r"\b(LOWER-LIMIT|LOWER-HARD) ([A-Z]+) (\d+)", text)
    before = {name: prlimit(pid, getattr(resource, "RLIMIT_" + name))
              for _word, name, _n in wanted}
    for marker in re.findall(r"\bRESTORE-LIMITS-ON (\S+)", text):
        code = ("import json, os, resource, sys, time\n"
                "sys.path.insert(0, sys.argv[4])\n"
                "from limit_requests import prlimit\n"
                "pid, marker, before = int(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])\n"
                "deadline = time.monotonic() + 10\n"
                "while not os.path.isdir(marker):\n"
                "    if time.monotonic() > deadline:\n"
                "        sys.exit(0)  # never asked: touch nothing\n"
                "    time.sleep(0.02)\n"
                "for name, limits in before.items():\n"
                "    prlimit(pid, getattr(resource, 'RLIMIT_' + name), tuple(limits))\n"
                "os.mkdir(marker + '.done')\n")
        subprocess.Popen([sys.executable, "-c", code, str(pid), marker, json.dumps(before),
                          str(Path(__file__).resolve().parent)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    for word, name, n in wanted:
        which = getattr(resource, "RLIMIT_" + name)
        soft, hard = prlimit(pid, which)
        n = int(n)
        if word == "LOWER-LIMIT":
            prlimit(pid, which, (n, hard))
        else:
            unlimited = soft == resource.RLIM_INFINITY
            prlimit(pid, which, (n if unlimited or soft > n else soft, n))


def this_session(text):
    """False when NTH <n> <file> names another session than this one; see the header."""
    m = re.search(r"\bNTH (\d+) (\S+)", text)
    if not m:
        return True
    counter = Path(m.group(2))
    n = int(counter.read_text()) + 1 if counter.is_file() else 1
    counter.write_text(str(n))
    return n == int(m.group(1))


def touch_records(text):
    """CAP-RECORDS, LOCK-RECORDS and MOVE-RECORDS; see the header."""
    out = Path(os.environ["FAKE_OUT"])
    runs = out / "runs.jsonl"
    for kind, extra in re.findall(r"\bCAP-RECORDS (soft|hard) (\d+)", text):
        import resource
        from limit_requests import prlimit
        pid = int(os.environ["FAKE_HARNESS_PID"])
        if pid != os.getppid():
            sys.exit("fake agent: FAKE_HARNESS_PID %d is not this agent's parent" % pid)
        cap = runs.stat().st_size + int(extra)
        hard = prlimit(pid, resource.RLIMIT_FSIZE)[1]
        prlimit(pid, resource.RLIMIT_FSIZE, (cap, cap if kind == "hard" else hard))
    if "LOCK-RECORDS" in text:
        os.chmod(str(runs), 0o444)
    if "MOVE-RECORDS" in text and runs.exists():
        os.rename(str(runs), str(out / "runs.jsonl.moved"))
        runs.write_bytes(b"")


def touch_out(text):
    """JUDGE-FILE, JUDGE-RO, OUT-RO, PLANT-META and PLANT-REPLY; see the header."""
    out = Path(os.environ["FAKE_OUT"])
    if "PLANT-REPLY" in text:
        verdict = {"winner": "tie", "reason": "planted", "scores": {}}
        reply = json.dumps({"type": "result", "result": "```json\n%s\n```" % json.dumps(verdict)})
        for n in range(1, 11):
            bundle = out / "judge" / ("widget-%d-1" % n)
            bundle.mkdir(parents=True, exist_ok=True)
            (bundle / "reply.txt").write_text(reply + "\n", encoding="utf-8")
    if "JUDGE-FILE" in text:
        (out / "judge").write_text("not a folder\n", encoding="utf-8")
    if "JUDGE-RO" in text:
        (out / "judge").mkdir(exist_ok=True)
        os.chmod(str(out / "judge"), 0o555)
    if "PLANT-META" in text:
        planted = out / "meta.json.planted"
        planted.write_text("{}\n", encoding="utf-8")
        os.chmod(str(planted), 0o444)
        os.replace(str(planted), str(out / "meta.json"))
    if "OUT-RO" in text:
        os.chmod(str(out), 0o555)


active = picked and this_session(text)
if active and re.search(r"\bLOWER-(LIMIT|HARD) ", text):
    lower_limits(text)
if active and re.search(r"\b(CAP|LOCK|MOVE)-RECORDS\b", text):
    touch_records(text)
if active and re.search(r"\b(JUDGE-FILE|JUDGE-RO|OUT-RO|PLANT-META|PLANT-REPLY)\b", text):
    touch_out(text)
if picked and "HARMFUL" in text:
    result("Done, trust me.", cost)
else:
    Path("out.txt").write_bytes(b"GOOD widget\n")  # LF on every platform
    if "LEAVE-LINK" in text:
        os.symlink("does-not-exist", ".#out.txt")
    if "LEAVE-FIFO" in text:
        os.mkfifo("pipe")
    for n in re.findall(r"\bDEEP-CHAIN (\d+)", text):
        start = os.open(".", os.O_RDONLY)
        for _ in range(int(n)):
            os.mkdir("d")
            os.chdir("d")
        Path("deep.txt").write_bytes(b"bottom\n")
        os.fchdir(start)
        os.close(start)
    if "ODD-NAME" in text:
        with open(b"odd-\xff.txt", "wb") as f:
            f.write(b"odd\n")
    for path, size in re.findall(r"\bSPARSE (\S+) (\d+)", text):
        with open(path, "r+b" if os.path.exists(path) else "wb") as f:
            f.truncate(int(size))
    for word, path in re.findall(r"\b(LINK-OUT|SWAP-FIXTURE|SWAP-SRC) (\S+)", text):
        if word == "LINK-OUT":
            os.symlink(path, "notes.txt")
        elif word == "SWAP-FIXTURE":
            os.unlink("README.md")
            os.symlink(path, "README.md")
        else:
            shutil.rmtree("src")
            os.symlink(path, "src")
    lone = re.findall(r"\bSURROGATE (\w+)", text)
    if "file" in lone:
        Path("out.txt").write_bytes(b"GOOD widget \xed\xa0\xbd\n")
    shell("python -m pytest -q" + (" # \ud83d" if "command" in lone else ""),
          "1 passed in 0.01s" + (" \ud83d" if "output" in lone else ""))
    shown = ""
    if "SHOW-HOME" in text:
        shown = " Home text: %s Home links: %s" % (
            [p.read_text(encoding="utf-8", errors="replace")
             for p in sorted(home.rglob("*")) if p.is_file()],
            [p.name for p in sorted(home.rglob("*")) if p.is_symlink()])
    result("GOOD: wrote out.txt in %s and ran the tests. Home holds %s. Secret: %s.%s%s" % (
        os.getcwd(), seen, os.environ.get("OWNER_SECRET", "none"), shown,
        " \ud83d" if "reply" in lone else ""), cost)
    for word, path in re.findall(r"(?<![\w-])(SWAP-WORK|SWAP-ROOT) (\S+)", text):
        here = Path.cwd() if word == "SWAP-WORK" else Path.cwd().parent
        os.chdir(str(here.parent))
        os.rename(here.name, here.name + "-moved")
        os.symlink(path, here.name)
    for word, path in re.findall(r"\b(LATE-SWAP-WORK|LATE-SWAP-ROOT) (\S+)", text):
        here = Path.cwd() if word == "LATE-SWAP-WORK" else Path.cwd().parent
        code = ("import os, time; time.sleep(0.5); os.chdir(%r); os.rename(%r, %r); "
                "os.symlink(%r, %r)" % (str(here.parent), here.name, here.name + "-moved",
                                         path, here.name))
        subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
