#!/bin/bash
cd "$(dirname "$0")"; sw_vers
/usr/bin/python3 -m http.server 7440 --bind 127.0.0.1 >/dev/null 2>&1 &
(cd / && sudo -u nobody /usr/bin/nc -lk 127.0.0.1 7441 >/dev/null 2>&1) &
(cd / && sudo -u nobody /usr/bin/nc -lk 7442 >/dev/null 2>&1) & sleep 4
echo "== as the person"; netstat -an -p tcp | grep -c LISTEN; echo "== as root"; sudo netstat -an -p tcp | grep '744[0-9]'
sudo sysctl -a 2>/dev/null | grep -i 'pcblist\|netstat' | cut -c1-160 | head
for p in 7440 7441 7442 7443; do for a in 127.0.0.1 ::1; do t=$(date +%s); nc -z -w 2 $a $p </dev/null >/tmp/o 2>&1; echo "nc $a $p: exit $? in $(($(date +%s)-t)) s: $(cat /tmp/o)"; done; done
clang -o /tmp/ops ops.c && /tmp/ops list | sort -u >/tmp/list
mkdir -p /private/tmp/sc; cp /tmp/ops /tmp/list /private/tmp/sc/
cat >/tmp/p.py <<'P'
import sys, importlib.util, os
spec = importlib.util.spec_from_file_location("p", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
t, params = m.profile(marks=["teamai-x"], reads=[], writes=[], scratch="/private/tmp/sc")
if sys.argv[2] == "closed":
    t += "".join(f"(when (defined? '{o}) (deny {o}))\n" for o in ("asr-parser-enter", "coalition-info", "fs-info", "isp-command-send", "not-an-operation"))
os.chdir("/private/tmp/sc"); os.execv("/usr/bin/sandbox-exec", m.command(sys.argv[3:], t, params, 0))
P
for how in open closed; do echo "== $how"; r() { echo "-- $*"; "$(command -v python3)" /tmp/p.py ../../backend/app/sandbox/macprofile.py $how "$@" 2>&1 | head -12; }
  r /private/tmp/sc/ops check /private/tmp/sc/list | grep -E '^--|asr|coalition|fs-info|isp|ound'; r /bin/df -k .; r /bin/df; r /sbin/mount; r /usr/bin/python3 -c 'import os; print(os.statvfs(".").f_bavail > 0); print(os.statvfs("/Users"))'; r /bin/cp /private/tmp/sc/list /private/tmp/sc/list2; done
