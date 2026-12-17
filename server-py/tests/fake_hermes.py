"""Stands in for `hermes chat`. Writes stream-json like the Hermes CLI reference
describes. Words in the prompt pick the behaviour:

    FAIL      result with an error, exit 1
    SLEEP     waits; SIGINT gives a result with exit_code 130
    HANG      ignores SIGINT, so it has to be terminated
    CHILD     starts a child process and waits (to test the process group)
    NORESULT  dies partway, with no result event
    BIG       a 60,000 character answer
    BADJSON   a junk line among the events
    SECRET    a tool call whose input names the working folder
    DETACH    like SLEEP, but SIGINT detaches the way the Hermes gateway client does

Set FAKE_HERMES_OLD=1 to act like a version without --format stream-json.
"""

import json
import os
import signal
import subprocess
import sys
import time

SESSION = "sess-1234"


def emit(kind, **fields):
    print(json.dumps({"type": kind, "timestamp": int(time.time() * 1000), **fields}), flush=True)


def option(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


def main(argv):
    old = os.environ.get("FAKE_HERMES_OLD") == "1"
    if "--help" in argv:
        print("usage: hermes chat [--query-file PATH]" + ("" if old else " [--format stream-json]"))
        return 0
    print("argv=" + json.dumps(argv), file=sys.stderr, flush=True)
    with open(option(argv, "--query-file"), encoding="utf-8") as f:
        prompt = f.read()
    here = os.getcwd()

    def result(code, text, **extra):
        emit("result", session_id=SESSION, exit_code=code, text=text, duration_ms=42,
             tokens={"input": 10, "output": 5, "total": 15}, **extra)
        return code

    if option(argv, "--format") != "stream-json":
        print("plain answer in " + here)
        print("session_id: " + SESSION, file=sys.stderr)
        return 1 if "FAIL" in prompt else 0

    def interrupted(*_):
        if "DETACH" in prompt:
            print("Detached; accepted work continues at the gateway.", file=sys.stderr, flush=True)
            result(130, "", interrupted=True)
        else:
            result(130, "stopped early")
        sys.exit(130)

    signal.signal(signal.SIGINT, signal.SIG_IGN if "HANG" in prompt else interrupted)
    emit("system", subtype="init", model="fake-model", session_id=SESSION)
    emit("text", text="Looking in " + here + "\n")
    command = here + "/secret.sh" if "SECRET" in prompt else "ls"
    emit("tool_use", name="terminal", input={"command": command})
    emit("tool_result", name="terminal", output="ok", duration_ms=1200, is_error=False)
    if "BADJSON" in prompt:
        print("this is not json", flush=True)
    if "CHILD" in prompt:
        child = subprocess.Popen([sys.executable, "-c",
                                  "import signal,time;signal.signal(signal.SIGINT,signal.SIG_IGN);"
                                  "time.sleep(60)"])
        print(f"child_pid={child.pid}", file=sys.stderr, flush=True)
    if any(word in prompt for word in ("SLEEP", "HANG", "CHILD", "DETACH")):
        time.sleep(60)
    if "NORESULT" in prompt:
        print("boom: something broke in " + here, file=sys.stderr)
        return 1
    if "FAIL" in prompt:
        return result(1, "", error="tests failed in " + here)
    if "BIG" in prompt:
        return result(0, "START" + "x" * 60_000 + "END")
    return result(0, "Done. Changed " + here + "/README.md")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
