"""Temporary: which Seatbelt rules close what the first attack run found open."""
import os, socket, subprocess, sys, time
BASE = """(version 1)
(deny default)
(allow process-fork) (allow process-exec) (allow file-read*) (allow file-write* (subpath "/dev"))
"""
OWN = next(w[1] for w in (l.split() for l in subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True).stdout.splitlines())
           if w and w[0] == "inet" and not w[1].startswith("127."))
def box(rules, code, *args):
    r = subprocess.run(["/usr/bin/sandbox-exec", "-p", BASE + rules, sys.executable, "-I", "-S", "-c", code, *map(str, args)],
                       capture_output=True, text=True, timeout=30)
    return (r.stdout + r.stderr[-300:]).strip().replace("\n", " | ") + f" rc={r.returncode}"
ARGS = """
import ctypes, sys
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
def ask(*m):
    mib, size = (ctypes.c_int * len(m))(*m), ctypes.c_size_t(1 << 20)
    buf = ctypes.create_string_buffer(size.value)
    rc = lib.sysctl(mib, len(m), buf, ctypes.byref(size), None, 0)
    return "err%d" % ctypes.get_errno() if rc else "%d bytes, env %s" % (size.value, b"SPIKE=1" in buf.raw[:size.value])
pid = int(sys.argv[1])
print("procargs2", ask(1, 49, pid), "; procargs", ask(1, 38, pid), "; proc", ask(1, 14, 1, pid))
b = ctypes.create_string_buffer(4096)
print("pidpath", lib.proc_pidpath(pid, b, 4096) > 0)
"""
victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], env={"SPIKE": "1"})
time.sleep(1)
NAMES = '(allow sysctl-read (sysctl-name-prefix "hw.") (sysctl-name-prefix "kern.os") (sysctl-name "kern.argmax") (sysctl-name "kern.hostname") (sysctl-name "kern.version"))'
for name, rules in {
    "nothing": "", "all sysctl": "(allow sysctl-read)", "names": NAMES,
    "names, deny procargs2": NAMES + '(deny sysctl-read (sysctl-name "kern.procargs2"))',
    "names, deny regex": NAMES + '(deny sysctl-read (sysctl-name-regex #"procargs"))',
    "names, deny process-info": NAMES + "(deny process-info*)",
    "names, deny process-info others": NAMES + "(deny process-info* (target others)) (allow process-info* (target self))",
    "names, deny procargs op": NAMES + "(deny process-info-pidinfo) (deny process-info-setcontrol) (deny process-info-dirtycontrol) (deny process-info-rusage) (deny process-info-codesignature)",
    "names, allow self only": NAMES + "(allow process-info* (target self))",
}.items():
    print("ARGS", name, "=>", box(rules, ARGS, victim.pid), flush=True)

BIND = """
import socket, sys
port = int(sys.argv[1])
for h in ("0.0.0.0", sys.argv[2], "127.0.0.1", "::", "::1"):
    s = socket.socket(socket.AF_INET6 if ":" in h else socket.AF_INET)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try: s.bind((h, port)); a = "bind ok"
    except OSError as e: a = "bind %d" % e.errno
    else:
        try: s.listen(); a += " listen ok"
        except OSError as e: a += " listen %d" % e.errno
    s.close(); print(h, a, end="; ")
"""
for name, rules in {
    "tcp localhost": '(allow network-bind network-inbound (local tcp "localhost:PORT"))',
    "ip localhost": '(allow network-bind network-inbound (local ip "localhost:PORT"))',
    "ip4 localhost": '(allow network-bind network-inbound (local ip4 "localhost:PORT"))',
    "tcp4 localhost": '(allow network-bind network-inbound (local tcp4 "localhost:PORT"))',
    "bind only": '(allow network-bind (local tcp "localhost:PORT"))',
    "inbound only": '(allow network-inbound (local tcp "localhost:PORT"))',
    "deny star": '(allow network-bind network-inbound (local tcp "localhost:PORT")) (deny network-bind network-inbound (local tcp "*:PORT"))',
    "other port": '(allow network-bind network-inbound (local tcp "localhost:1"))',
}.items():
    print("BIND", name, "=>", box(rules.replace("PORT", "18555"), BIND, 18555, OWN), flush=True)

SERVE = """
import socket, sys
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", int(sys.argv[1]))); s.listen(); print("up", flush=True)
s.settimeout(4)
while True:
    try: c, a = s.accept()
    except TimeoutError: break
    except OSError as e: print("accept", e.errno, flush=True); continue
    try: c.sendall(b"hello"); print("served", a[0], flush=True)
    except OSError as e: print("send", e.errno, flush=True)
    c.close()
"""
def dial(host, port):
    try:
        c = socket.create_connection((host, port), 2); c.settimeout(2); return repr(c.recv(10))
    except OSError as e: return repr(e)
for i, (name, rules) in enumerate({
    "inbound remote localhost": '(allow network-bind (local tcp "*:PORT")) (allow network-inbound (remote tcp "localhost:*"))',
    "both": '(allow network-bind (local tcp "*:PORT")) (allow network-inbound (local tcp "localhost:PORT"))',
    "require-all": '(allow network-bind (local tcp "*:PORT")) (allow network-inbound (require-all (local tcp "localhost:PORT") (remote tcp "localhost:*")))',
}.items()):
    port = 18600 + i
    p = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", BASE + rules.replace("PORT", str(port)), sys.executable, "-I", "-S", "-c", SERVE, str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    first = p.stdout.readline().strip()
    print("SERVE", name, first, "| own:", dial(OWN, port), "| loop:", dial("127.0.0.1", port), "|", p.communicate()[0][-300:].replace("\n", ", "), flush=True)

s = socket.socket(); s.bind(("0.0.0.0", 18700)); s.listen()
print("OUT same port, own address =>", box('(allow network-outbound (remote tcp "localhost:18700"))', """
import socket, sys
for h in ("127.0.0.1", sys.argv[1], "0.0.0.0"):
    try: socket.create_connection((h, 18700), 2); print(h, "open", end="; ")
    except OSError as e: print(h, e.errno, end="; ")
""", OWN), flush=True)
victim.kill()

sys.path.insert(0, "backend")
from app.sandbox.macprocs import Procs
p = Procs(); q = subprocess.Popen([sys.executable, "-c", "while True: pass"]); t0 = time.monotonic(); first = p.usage(q.pid).cpu_s
import signal
for i in range(6):
    time.sleep(0.5)
    if i == 2: os.kill(q.pid, signal.SIGSTOP)
    if i == 4: os.kill(q.pid, signal.SIGCONT)
    r = subprocess.run(["/bin/ps", "-o", "time=,state=", "-p", str(q.pid)], capture_output=True, text=True).stdout.strip()
    print("CPU after %.2f s: %.3f; ps %s" % (time.monotonic() - t0, p.usage(q.pid).cpu_s, r), flush=True)
q.kill()
t = time.monotonic()
for _ in range(20): [p.belongs(x, "a.b") for x in p.pids()]
print("LOOK %d processes %.1f ms" % (len(p.pids()), (time.monotonic() - t) * 50), flush=True)
