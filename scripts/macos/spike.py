"""Temporary: which process-info rules keep others closed and let the network library live; what "deny default" leaves open."""
import ctypes, os, subprocess, sys, time
sys.path.insert(0, "backend")
from app.sandbox.macprofile import profile
from pathlib import Path
import tempfile
D = os.path.realpath(tempfile.mkdtemp())
text, params = profile(marks=["dev.teamai.spike"], reads=[os.path.realpath(sys.base_prefix)], writes=[], scratch=D)
defs = [w for k, v in params.items() for w in ("-D", f"{k}={v}")]
PY = os.path.realpath(sys.executable)
CODE = """
import ctypes, socket, sys, os
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
def ask(*m):
    mib, size = (ctypes.c_int * len(m))(*m), ctypes.c_size_t(1 << 20)
    buf = ctypes.create_string_buffer(size.value)
    rc = lib.sysctl(mib, len(m), buf, ctypes.byref(size), None, 0)
    return "closed" if rc else "OPEN"
pid = int(sys.argv[1]); b = ctypes.create_string_buffer(4096)
print("args", ask(1, 49, pid), "own args", ask(1, 49, os.getpid()), "proc", ask(1, 14, 1, pid), "path", lib.proc_pidpath(pid, b, 4096) > 0,
      "info", lib.proc_pidinfo(pid, 3, 0, b, 136) > 0, "list", lib.proc_listallpids(b, 4096) > 0, end="; ", flush=True)
try: socket.gethostbyname("example.com")
except OSError: pass
print("lives", flush=True)
"""
def run(rules, *argv):
    r = subprocess.run(["/usr/bin/sandbox-exec", *defs, "-p", text + rules, *argv], capture_output=True, text=True, timeout=30, cwd=D, env={})
    return f"{r.stdout.strip()} {r.stderr.strip()[-160:]} rc={r.returncode}".replace("\n", " | ")
victim = subprocess.Popen([PY, "-c", "import time; time.sleep(300)"], env={"SPIKE": "1"}); time.sleep(1)
OPS = ["codesignature", "dirtycontrol", "ledger", "listpids", "pidfdinfo", "pidfileportinfo", "pidinfo", "rusage", "setcontrol"]
cases = {"none": ""}
cases |= {f"{op} self": f"(allow process-info-{op} (target self))" for op in OPS}
cases |= {f"{op} all": f"(allow process-info-{op})" for op in OPS}
cases["pidinfo same-sandbox"] = "(allow process-info-pidinfo (target same-sandbox))"
cases["all, others denied"] = "(allow process-info*) (deny process-info* (target others))"
cases["pidinfo, others denied"] = "(allow process-info-pidinfo) (deny process-info-pidinfo (target others))"
cases["all but pidinfo self"] = "(allow process-info-codesignature process-info-dirtycontrol process-info-rusage process-info-setcontrol (target self))"
for name, rules in cases.items():
    print("INFO", name, "=>", run(rules, PY, "-I", "-S", "-c", CODE, str(victim.pid)), "|| curl", run(rules, "/usr/bin/curl", "-sS", "-m", "3", "http://example.com/")[-90:], flush=True)

names = """appleevent-send authorization-right-obtain boot-arg-set darwin-notification-post device-camera device-microphone distributed-notification-post
dynamic-code-generation file-chroot file-clone file-ioctl file-issue-extension file-link file-lock file-map-executable file-mknod file-mount file-mount-update file-read-data
file-read-metadata file-read-xattr file-revoke file-search file-test-existence file-unmount file-write-acl file-write-create file-write-data file-write-flags file-write-mode
file-write-mount file-write-owner file-write-setugid file-write-times file-write-umount file-write-unlink file-write-xattr fs-quota-get fs-quota-on fs-quota-off fs-quota-set1 fs-quota-setquota
fs-quota-stat fs-quota-sync fs-rename fs-snapshot-create fs-snapshot-delete fs-snapshot-mount fs-snapshot-revert generic-issue-extension hid-control iokit-async-external-method
iokit-external-method iokit-external-trap iokit-get-properties iokit-issue-extension iokit-open iokit-open-service iokit-open-user-client iokit-set-properties ipc-posix-issue-extension ipc-posix-sem-create
ipc-posix-sem-open ipc-posix-sem-unlink ipc-posix-shm-read-data ipc-posix-shm-write-create ipc-posix-shm-write-data ipc-posix-shm-write-unlink ipc-sysv-msg ipc-sysv-sem ipc-sysv-shm
job-creation load-unsigned-code lsopen mach-bootstrap mach-cross-domain-lookup mach-derive-port mach-host-exception-port-set mach-host-special-port-set mach-issue-extension mach-kernel-endpoint mach-lookup
mach-message-send mach-per-user-lookup mach-priv-host-port mach-priv-task-port mach-register mach-task-exception-port-set mach-task-name mach-task-read mach-task-inspect mach-task-special-port-get mach-task-special-port-set
managed-preference-read network-bind network-inbound network-outbound nvram-delete nvram-get nvram-set opendirectory-user-modify process-codesigning-blob-get process-codesigning-cdhash-get process-codesigning-entitlements-blob-get
process-codesigning-identity-get process-codesigning-status-get process-codesigning-status-set process-codesigning-teamid-get process-codesigning-text-offset-get process-exec process-exec-interpreter process-exec-update-label process-fork
process-info-codesignature process-info-dirtycontrol process-info-ledger process-info-listpids process-info-pidfdinfo process-info-pidfileportinfo process-info-pidinfo process-info-rusage process-info-setcontrol
process-iopolicy-get process-iopolicy-set process-legacy-codesigning-status-get process-userfaultfd pseudo-tty qtn-user qtn-download qtn-sandbox sandbox-check signal socket-delegate socket-ioctl socket-option-get socket-option-set
storage-class-map syscall-mach syscall-mig syscall-unix sysctl-read sysctl-write system-acct system-audit system-automount-daemon system-automount system-chud system-debug system-fcntl system-fsctl system-info system-kas-info system-kext-load
system-kext-query system-kext-unload system-lcid system-mac-label system-mac-syscall system-memorystatus-control system-necp-client-action system-necp-client-open system-necp-session-action system-necp-session-open system-nfssvc system-package-check
system-pcontrol system-privilege system-reboot system-sched system-set-time system-shared-region system-socket system-suspend-resume system-swap system-write-bootstrap user-preference-managed-read user-preference-read user-preference-write
xpc-message-send""".split()
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
lib.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
p = subprocess.Popen(["/usr/bin/sandbox-exec", *defs, "-p", text, "/bin/sleep", "20"], cwd=D, env={}); time.sleep(1)
got = {n: lib.sandbox_check(p.pid, n.encode(), 0) for n in names}
print("DEFAULT open:", *[n for n, r in got.items() if r == 0], flush=True)
print("DEFAULT unknown:", *[n for n, r in got.items() if r not in (0, 1)], flush=True)
rules = "(deny iokit*) (deny nvram*)"
print("TOOLS ioreg", run(rules, "/usr/sbin/ioreg", "-l", "-d", "2")[:120], "|| nvram", run(rules, "/usr/sbin/nvram", "-p")[:120], flush=True)
p.kill(); victim.kill()
