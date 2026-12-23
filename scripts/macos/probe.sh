#!/bin/bash
# Checks on a real Mac what TeamAI's Mac version needs from the system. For a throwaway machine only:
# it creates a user and a sudo rule. It prints PASS or FAIL per check and changes nothing in TeamAI.
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || { echo "only for a throwaway Mac in CI" >&2; exit 2; }
FAILED=0
ok() { echo "PASS  $1"; }
no() { echo "FAIL  $1"; FAILED=1; }
works() { local what="$1"; shift; if "$@" >/tmp/probe.out 2>&1; then ok "$what"; else no "$what"; tail -3 /tmp/probe.out; fi; }
refused() { local what="$1"; shift; if "$@" >/tmp/probe.out 2>&1; then no "$what"; tail -3 /tmp/probe.out; else ok "$what"; fi; }

echo "== system"; sw_vers; uname -m; bash --version | head -1; sysctl -n hw.memsize
for c in python3 git curl shasum flock setsid sandbox-exec launchctl dscl sysadminctl brew uv; do
  printf '%-14s %s\n' "$c" "$(command -v "$c" || echo missing)"; done
/usr/bin/python3 --version

WORK="$(cd "$(mktemp -d)" && pwd -P)"; mkdir "$WORK/in" "$WORK/out"; echo inside >"$WORK/in/f"
echo secret >"$HOME/teamai-secret"
PYTHON="${PROBE_PYTHON:-python3}"
PY="$("$PYTHON" -c 'import os,sys;print(os.path.realpath(sys.executable))')"
PREFIX="$("$PYTHON" -c 'import os,sys;print(os.path.realpath(sys.base_prefix))')"
echo "python $PY prefix $PREFIX"

profile() { # profile NETWORK-RULES
  cat <<P
(version 1)
(deny default)
(allow process-fork)
(allow process-exec)
(allow signal (target same-sandbox))
(allow sysctl-read)
(allow file-read-metadata)
(allow file-read* (literal "/") (subpath "/usr") (subpath "/bin") (subpath "/sbin") (subpath "/System")
  (subpath "/Library/Apple") (subpath "/private/var/db/dyld") (subpath "/private/var/db/timezone")
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom")
  (subpath "/private/etc/ssl") (subpath "$PREFIX") (subpath "$WORK/in") (subpath "$WORK/out"))
(allow file-write* (subpath "$WORK/out") (literal "/dev/null"))
$1
P
}
box() { local net="$1"; shift; (cd "$WORK/out" && env -i PATH=/usr/bin:/bin HOME="$WORK/out" TMPDIR="$WORK/out" /usr/bin/sandbox-exec -p "$(profile "$net")" "$@"); }

echo "== sandbox: files"
works "Python runs inside" box "" "$PY" -c 'import ssl, json, sqlite3, subprocess; subprocess.run(["/bin/echo","hi"],check=True)'
works "reads what it was given" box "" /bin/cat "$WORK/in/f"
works "writes its own folder" box "" /bin/sh -c 'echo x > made'
refused "cannot write a read-only folder" box "" /bin/sh -c "echo x > '$WORK/in/f'"
refused "cannot read the home folder" box "" /bin/cat "$HOME/teamai-secret"
refused "cannot list the home folder" box "" /bin/ls "$HOME"
refused "cannot read /etc/passwd" box "" /bin/cat /private/etc/passwd
refused "cannot signal another process" box "" /bin/kill -0 $$
refused "cannot leave through a second sandbox-exec" box "" /usr/bin/sandbox-exec -p '(version 1)(allow default)' /bin/cat "$HOME/teamai-secret"
refused "cannot start a program through launchctl" box "" /bin/launchctl submit -l teamai.escape -- /usr/bin/touch "$HOME/escaped"
refused "cannot use open" box "" /usr/bin/open -a Terminal
refused "osascript cannot read the home folder" box "" /usr/bin/osascript -e "do shell script \"cat '$HOME/teamai-secret'\""
refused "osascript cannot reach another app" box "" /usr/bin/osascript -e 'tell application "Finder" to get name of home'

echo "== sandbox: network"
(cd "$WORK/in" && exec python3 -m http.server 18080 --bind 127.0.0.1) >/dev/null 2>&1 & A=$!
(cd "$WORK/in" && exec python3 -m http.server 18081 --bind 127.0.0.1) >/dev/null 2>&1 & B=$!
for _ in $(seq 30); do curl -sf -m 1 http://127.0.0.1:18080/f && curl -sf -m 1 http://127.0.0.1:18081/f && break; sleep 1; done >/dev/null
ONE='(allow network-outbound (remote ip "localhost:18080"))'
works "the test server answers outside the sandbox" /usr/bin/curl -sf -m 5 http://127.0.0.1:18081/f
refused "no network: loopback closed" box "" /usr/bin/curl -sf -m 5 http://127.0.0.1:18080/f
refused "no network: internet closed" box "" /usr/bin/curl -sf -m 8 https://1.1.1.1/
works "one port: that port opens" box "$ONE" /usr/bin/curl -sf -m 5 http://127.0.0.1:18080/f
refused "one port: another port stays closed" box "$ONE" /usr/bin/curl -sf -m 5 http://127.0.0.1:18081/f
refused "one port: internet stays closed" box "$ONE" /usr/bin/curl -sf -m 8 https://1.1.1.1/
kill $A $B

echo "== limits"
box "" "$PY" -c 'import resource
for n in ("RLIMIT_AS","RLIMIT_RSS","RLIMIT_NPROC","RLIMIT_CPU","RLIMIT_FSIZE"):
    print(n, resource.getrlimit(getattr(resource,n)))
try:
    resource.setrlimit(resource.RLIMIT_DATA,(1<<28,1<<28)); b=bytearray(1<<30); print("NOTE memory limit is not enforced")
except Exception as e: print("NOTE memory limit:", type(e).__name__, e)'

echo "== the Operator's user"
OP=teamai-probe; ID=350
while dscl . -list /Groups PrimaryGroupID | grep -qE " $ID$" || dscl . -list /Users UniqueID | grep -qE " $ID$"; do ID=$((ID + 1)); done; echo "free id $ID"
works "create group" sudo dscl . -create "/Groups/$OP" PrimaryGroupID $ID
works "create user" sudo sh -c "dscl . -create /Users/$OP && dscl . -create /Users/$OP UniqueID $ID && dscl . -create /Users/$OP PrimaryGroupID $ID && dscl . -create /Users/$OP UserShell /bin/bash && dscl . -create /Users/$OP NFSHomeDirectory /var/$OP && dscl . -create /Users/$OP IsHidden 1 && install -d -o $OP -g $OP -m 700 /var/$OP"
echo "$(id -un) ALL=($OP) NOPASSWD: /usr/bin/id, /bin/kill, /bin/cat" | sudo tee /etc/sudoers.d/teamai-probe >/dev/null
sudo chmod 440 /etc/sudoers.d/teamai-probe
works "the sudo rule is valid" sudo visudo -cf /etc/sudoers.d/teamai-probe
works "run as that user" sudo -n -H -u $OP -- /usr/bin/id
chmod 700 "$HOME/teamai-secret"; chmod 600 "$HOME/teamai-secret"
refused "that user cannot read a private file" sudo -n -u $OP -- /bin/cat "$HOME/teamai-secret"
stat -f 'home folder mode %Sp' "$HOME"

echo "== background service"
L=dev.teamai.probe; P="$HOME/Library/LaunchAgents/$L.plist"; mkdir -p "$HOME/Library/LaunchAgents"
cat >"$P" <<X
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>$L</string><key>ProgramArguments</key>
<array><string>/bin/sleep</string><string>600</string></array><key>RunAtLoad</key><true/><key>KeepAlive</key><true/></dict></plist>
X
works "plist is valid" plutil -lint "$P"
launchctl print "gui/$(id -u)" >/dev/null 2>&1 && D="gui/$(id -u)" || D="user/$(id -u)"
echo "domain $D"
works "service starts" launchctl bootstrap "$D" "$P"
sleep 1; works "service is running" sh -c "launchctl print $D/$L | grep -q 'state = running'"
works "service stops" launchctl bootout "$D/$L"
exit $FAILED
