"""A fake `podman` for the Docker node's tests: python -I fake_podman.py STATE_DIR <podman args...>.

Every call appends its args as a JSON line to STATE_DIR/argv.log. `run -d` starts a stand-in container: a
process on the published host port that, like a rootless forwarder with nothing listening behind it,
accepts and closes at once (or, with STATE_DIR/listen, holds connections open like a real server).
Files in STATE_DIR steer it: image (the image is present), slow-run (run -d takes 1.5 s), fail-run
(run -d fails), <name>.exit (the container exits with that code), <name>.removed (rm -f happened),
events (logs -f prints its lines once it appears), logs-end (logs -f ends while the container runs).
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time

state, args = sys.argv[1], sys.argv[2:]


def path(name):
    return os.path.join(state, name)


def log(entry):
    with open(path("argv.log"), "a") as f:
        f.write(json.dumps(entry) + "\n")


def gone(name):
    return os.path.exists(path(name + ".removed")) or os.path.exists(path(name + ".exit"))


def container(port: int, hold: bool) -> None:
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)
    kept = []
    while True:
        conn, _ = srv.accept()
        if hold:
            kept.append(conn)
        else:
            conn.close()


log(args)
if args[:1] == ["--container"]:
    container(int(args[1]), args[2] == "hold")
elif args[:2] == ["image", "exists"]:
    sys.exit(0 if os.path.exists(path("image")) else 1)
elif args[:1] == ["pull"]:
    open(path("image"), "w").close()
elif args[:2] == ["run", "-d"]:
    if os.path.exists(path("slow-run")):
        time.sleep(1.5)
    if os.path.exists(path("fail-run")):
        sys.stderr.write("Error: the image has no such entrypoint\n")
        sys.exit(126)
    name = args[args.index("--name") + 1]
    if os.path.exists(path(name + ".removed")):  # a name rm -f freed is a new container
        os.remove(path(name + ".removed"))
    hold = "hold" if os.path.exists(path("listen")) else "close"
    pids = []
    for i, a in enumerate(args):
        if a == "-p":
            host = int(args[i + 1].split(":")[1])
            proc = subprocess.Popen([sys.executable, "-I", __file__, state, "--container", str(host), hold],
                                    start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pids.append(proc.pid)
    with open(path(name + ".pid"), "w") as f:
        f.write(" ".join(map(str, pids)))
    log(["run-done", name])
    print("f" * 64)
elif args[:1] == ["wait"]:
    name = args[1]
    while not gone(name):
        time.sleep(0.05)
    try:
        print(open(path(name + ".exit")).read().strip())
    except FileNotFoundError:
        print(137)
elif args[:2] == ["logs", "-f"]:
    name = args[2]
    print("starting the server", flush=True)
    sys.stderr.write("a warning on stderr\n")
    sys.stderr.flush()
    printed = False
    while not gone(name) and not os.path.exists(path("logs-end")):
        if not printed and os.path.exists(path("events")):
            print(open(path("events")).read(), end="", flush=True)
            printed = True
        time.sleep(0.05)
elif args[:2] == ["rm", "-f"]:
    name = args[2]
    try:
        for pid in open(path(name + ".pid")).read().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
    except FileNotFoundError:
        pass
    open(path(name + ".removed"), "w").close()
else:
    sys.stderr.write(f"fake podman: unknown command {args}\n")
    sys.exit(125)
