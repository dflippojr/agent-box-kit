"""How the stand-in agent (fake_agent.py) changes a resource limit of the harness that started it.

Where resource.prlimit exists (Linux), the agent does it itself. No other platform has a call for
that, so there, and wherever a test asks for it, the harness under test does it when the agent
asks: answer(folder) starts a thread in the harness that takes requests from one named pipe and
replies through another, and FAKE_ASK names their folder. Both pipes are open before the first
request, so the thread needs no file handle later, also not after it lowered RLIMIT_NOFILE to 0.
The agent waits for each reply, so the limit has changed before the session ends, as with
prlimit. A refusal is raised in the agent, with the harness's own error."""
import fcntl
import json
import os
import resource
import threading


def prlimit(pid, which, limits=None):
    """resource.prlimit(pid, which[, limits]), or the same asked of the harness."""
    folder = os.environ.get("FAKE_ASK")
    if not folder:
        return resource.prlimit(pid, which, *([] if limits is None else [limits]))
    lock = os.open(folder, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX)  # one request at a time, so each reply is the asker's
    ask = os.open(os.path.join(folder, "ask"), os.O_WRONLY)
    reply = os.open(os.path.join(folder, "reply"), os.O_RDONLY)
    try:
        os.write(ask, json.dumps([which, limits]).encode("ascii") + b"\n")
        said = b""
        while not said.endswith(b"\n"):
            said += os.read(reply, 512)
    finally:
        for fd in (ask, reply, lock):
            os.close(fd)
    said = json.loads(said.decode("ascii"))
    if "error" in said:
        raise OSError("the harness could not set limit %d to %s: %s" % (which, limits,
                                                                        said["error"]))
    return tuple(said["limits"])


def answer(folder):
    """Called in the harness: do what each request in `folder` asks, from now on."""
    fds = []
    for name in ("ask", "reply"):
        path = os.path.join(folder, name)
        os.mkfifo(path)
        fds.append(os.open(path, os.O_RDWR))  # both ends, so no open waits and no read ends
    ask, reply = fds

    def work():
        held = b""
        while True:
            held += os.read(ask, 512)
            while b"\n" in held:
                line, held = held.split(b"\n", 1)
                which, limits = json.loads(line.decode("ascii"))
                try:
                    said = {"limits": resource.getrlimit(which)}
                    if limits is not None:
                        resource.setrlimit(which, tuple(limits))
                except (OSError, ValueError) as e:
                    said = {"error": "%s: %s" % (type(e).__name__, e)}
                os.write(reply, json.dumps(said).encode("ascii") + b"\n")

    threading.Thread(target=work, daemon=True).start()
