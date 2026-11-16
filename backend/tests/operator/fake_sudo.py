"""Stands in for sudo: requires `-u harness-operator --`, drops it (and -n -H), execs the rest.

With `--preserve-env=A,B`, the environment is reset as real sudo resets it: only those names,
PATH, HOME, TERM and the tests' FAKE_* knobs reach the command. With FAKE_SUDO_FORK=1 the command
runs as a child, the way real sudo runs it: signals are relayed to it and its exit is ours."""

import os
import signal
import sys

args = [a for a in sys.argv[1:] if a not in ("-n", "-H")]
preserve = [a for a in args if a.startswith("--preserve-env=")]
args = [a for a in args if a not in preserve]
if args[:3] != ["-u", "harness-operator", "--"] or len(args) < 4:
    print(f"fake_sudo: bad arguments {sys.argv[1:]}", flush=True)
    sys.exit(2)
env = dict(os.environ)
if preserve:
    keep = {n for p in preserve for n in p.split("=", 1)[1].split(",")} | {"PATH", "HOME", "TERM"}
    env = {k: v for k, v in env.items() if k in keep or k.startswith("FAKE_")}
if os.environ.get("FAKE_SUDO_FORK") != "1":
    os.execve(args[3], args[3:], env)

child = os.fork()
if child == 0:
    os.execve(args[3], args[3:], env)


def relay(sig, _frame):
    try:
        os.kill(child, sig)
    except ProcessLookupError:
        pass


for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(s, relay)
_, status = os.waitpid(child, 0)
code = os.waitstatus_to_exitcode(status)
sys.exit(128 - code if code < 0 else code)
