"""A fake `podman` for the Docker node's tests: python -I fake_podman.py STATE_DIR <podman args...>.

Every call appends its args as a JSON line to STATE_DIR/argv.log. `run -d` starts a stand-in container: a
process on the published host port that, like a rootless forwarder with nothing listening behind it,
accepts and closes at once (or, with STATE_DIR/listen, holds connections open like a real server).
Files in STATE_DIR steer it: image (the image is present), slow-run (run -d takes 1.5 s), fail-run
(run -d fails), <name>.exit (the container exits with that code), <name>.removed (rm -f happened),
events (logs -f prints its lines once it appears), logs-end (logs -f ends while the container runs),
fail-rm (rm -f exits 125 and removes nothing). `container exists <name>` is exit 0 while a container `run -d`
made under that name is neither removed nor exited, else 1. `run -d` keeps the volumes of its `-v NAME:...`
in <name>.vols, one per line; `ps -a --filter volume=NAME --format {{.Names}}` prints, one per line, every
container with NAME there that rm -f has not removed (exited ones too, as -a lists them). fail-ps makes ps exit 125.
Volumes: `volume create` makes <name>.volume holding its labels as JSON (fail-create makes create alone exit
125, fail-volume-rm rm alone), `volume ls -q --filter label=K=V ...` prints each volume whose labels hold all of them (a hand-made empty
<name>.volume has none), `volume exists` is exit 0/1 on it, `volume rm` removes it (exit 1,
"no such volume", when absent), `volume inspect --format {{.Mountpoint}} <name>` prints STATE_DIR/<name>.mnt (exit
125, "no such volume", when absent), `unshare du -sb <mountpoint>` prints "<size>\t<mountpoint>", size read from
<name>.size (an int; 0 without it), or du-out's text when that file exists. fail-volume makes every volume call and
unshare exit 125. Secrets: `secret create NAME -` keeps stdin in NAME.secret (fail-secret makes it exit 125), `secret rm
NAME...` removes them (exit 1, "no such secret", when one is absent), `secret ls --format {{.Name}}` prints each. `run -d`
writes its environment to <name>.env as JSON, from -e and --secret, and fails when a secret is absent. Any other command (e.g. `system df`, which Podman 5.7 refuses with -v and --format) exits 125, so a
wrong contract fails the tests.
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
    env = {}
    for i, a in enumerate(args[:args.index("--")]):
        if a == "-e":
            key, value = args[i + 1].split("=", 1)
            env[key] = value
        elif a == "--secret":
            secret, kind, target = args[i + 1].split(",")
            if kind != "type=env" or not os.path.exists(path(secret + ".secret")):
                sys.stderr.write(f"Error: no such secret {secret}\n")
                sys.exit(125)
            env[target.removeprefix("target=")] = open(path(secret + ".secret")).read()
    with open(path(name + ".env"), "w") as f:
        json.dump(env, f)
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
    with open(path(name + ".vols"), "w") as f:
        f.write("".join(args[i + 1].split(":")[0] + "\n" for i, a in enumerate(args) if a == "-v"))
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
elif args[:2] == ["ps", "-a"]:
    if os.path.exists(path("fail-ps")):
        sys.stderr.write("Error: cannot list containers\n")
        sys.exit(125)
    volume = args[args.index("--filter") + 1].removeprefix("volume=")
    for f in sorted(os.listdir(state)):
        if f.endswith(".vols") and not os.path.exists(path(f[:-len(".vols")] + ".removed")):
            if volume in open(path(f)).read().split():
                print(f[:-len(".vols")])
elif args[:2] == ["container", "exists"]:
    sys.exit(0 if os.path.exists(path(args[2] + ".pid")) and not gone(args[2]) else 1)
elif args[:2] == ["rm", "-f"]:
    name = args[2]
    if os.path.exists(path("fail-rm")):
        sys.stderr.write(f"Error: cannot remove container {name}\n")
        sys.exit(125)
    try:
        for pid in open(path(name + ".pid")).read().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
    except FileNotFoundError:
        pass
    open(path(name + ".removed"), "w").close()
elif args[:2] == ["secret", "create"] and args[3:] == ["-"]:
    value = sys.stdin.read()
    if os.path.exists(path("fail-secret")) or not value or os.path.exists(path(args[2] + ".secret")):
        sys.stderr.write("Error: the secret cannot be made\n")
        sys.exit(125)
    with open(path(args[2] + ".secret"), "w") as f:
        f.write(value)
elif args[:2] == ["secret", "rm"]:
    for name in args[2:]:
        if not os.path.exists(path(name + ".secret")):
            sys.stderr.write(f"Error: no such secret {name}\n")
            sys.exit(1)
        os.remove(path(name + ".secret"))
elif args == ["secret", "ls", "--format", "{{.Name}}"]:
    for f in sorted(os.listdir(state)):
        if f.endswith(".secret"):
            print(f[:-len(".secret")])
elif args[:1] == ["volume"] or args[:3] == ["unshare", "du", "-sb"]:
    if os.path.exists(path("fail-volume")):
        sys.stderr.write("Error: the volume store is broken\n")
        sys.exit(125)
    if args[:2] == ["volume", "create"]:
        if os.path.exists(path("fail-create")):
            sys.stderr.write("Error: the volume store is broken\n")
            sys.exit(125)
        labels = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
        with open(path(args[-1] + ".volume"), "w") as f:
            json.dump(labels, f)
    elif args[:3] == ["volume", "ls", "-q"] and all(a == "--filter" for a in args[3::2]):
        wanted = dict(f.removeprefix("label=").split("=", 1) for f in args[4::2])
        for f in sorted(os.listdir(state)):
            if f.endswith(".volume"):
                text = open(path(f)).read()
                labels = json.loads(text) if text.strip() else {}
                if all(labels.get(k) == v for k, v in wanted.items()):
                    print(f[:-len(".volume")])
    elif args[:2] == ["volume", "exists"]:
        sys.exit(0 if os.path.exists(path(args[2] + ".volume")) else 1)
    elif args[:2] == ["volume", "rm"]:
        if os.path.exists(path("fail-volume-rm")):
            sys.stderr.write("Error: the volume store is broken\n")
            sys.exit(125)
        if not os.path.exists(path(args[2] + ".volume")):
            sys.stderr.write(f"Error: no such volume {args[2]}\n")
            sys.exit(1)
        os.remove(path(args[2] + ".volume"))
    elif args[:4] == ["volume", "inspect", "--format", "{{.Mountpoint}}"] and len(args) == 5:
        if not os.path.exists(path(args[4] + ".volume")):
            sys.stderr.write(f"Error: no such volume {args[4]}\n")
            sys.exit(125)
        print(path(args[4] + ".mnt"))
    elif args[:3] == ["unshare", "du", "-sb"] and len(args) == 4 and args[3].endswith(".mnt"):
        if os.path.exists(path("du-out")):
            print(open(path("du-out")).read(), end="")
        else:
            name = os.path.basename(args[3])[:-len(".mnt")]
            try:
                size = int(open(path(name + ".size")).read())
            except FileNotFoundError:
                size = 0
            print(f"{size}\t{args[3]}")
    else:
        sys.stderr.write(f"fake podman: unknown command {args}\n")
        sys.exit(125)
else:
    sys.stderr.write(f"fake podman: unknown command {args}\n")
    sys.exit(125)
