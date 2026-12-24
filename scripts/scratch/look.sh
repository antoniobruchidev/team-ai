#!/bin/bash
cd "$(dirname "$0")"; sw_vers
/usr/bin/python3 -m http.server 7440 --bind 127.0.0.1 >/dev/null 2>&1 & sleep 3
for c in "netstat -an -p tcp" "/usr/sbin/netstat -anl -p tcp" "netstat -an -f inet"; do echo "== $c"; $c > /tmp/n 2>/tmp/e; echo "exit $?"; head -4 /tmp/n; grep 7440 /tmp/n | cat -vet; head -3 /tmp/e; done
echo "== lsof"; lsof -nP -iTCP:7440 -sTCP:LISTEN; echo "== another user's"
sudo -u nobody /usr/bin/python3 -m http.server 7441 --bind 127.0.0.1 >/dev/null 2>&1 & sleep 3
netstat -an -p tcp | grep 7441 | cat -vet; lsof -nP -iTCP:7441 -sTCP:LISTEN; echo "lsof exit $?"
echo "== ls of netstat"; ls -l /usr/sbin/netstat; man netstat 2>/dev/null | col -b | grep -n -i -A3 "state\|listen" | head -40
echo "== operations"
clang -o /tmp/ops ops.c || exit 1
/tmp/ops list | sort -u >/tmp/list; echo "$(wc -l </tmp/list) operations"; tr '\n' ' ' </tmp/list; echo
[ -s /tmp/list ] || exit 1
echo "== open under deny default alone"
sandbox-exec -p '(version 1)(deny default)(allow process-exec)(allow file-read*)' /tmp/ops check /tmp/list | tr '\n' ' '; echo
echo "== open under TeamAI's profile of a run"
mkdir -p /private/tmp/sc; cp /tmp/ops /tmp/list /private/tmp/sc/
cat >/tmp/p.py <<'P'
import sys, types, importlib.util
spec = importlib.util.spec_from_file_location("p", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
import os
t, params = m.profile(marks=["teamai-x"], reads=[], writes=[], scratch="/private/tmp/sc")
os.execv("/usr/bin/sandbox-exec", m.command(["/private/tmp/sc/ops", "check", "/private/tmp/sc/list"], t, params, 0))
P
"$(command -v python3)" /tmp/p.py ../../backend/app/sandbox/macprofile.py | tr '\n' ' '; echo
