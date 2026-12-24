#!/bin/bash
# Scratch: can a program of the Operator be kept from putting an alert on the person's screen? CI only.
sed '/^HAD_LIB=0/,$d; s|^SOURCE=.*|SOURCE="'"$PWD"'"|' scripts/macos/test-operator.sh >/tmp/head.sh; . /tmp/head.sh
as_owner true; setup --codex $CODEX >"$OUT" 2>&1; tail -2 "$OUT"
OPID="$(id -u $OP)" ME="$(id -u)" M=/opt/teamai/measure UNC=com.apple.UNCUserNotification
sudo swiftc -O -o $M scripts/macos/measure.swift 2>&1 | grep -E 'error|warning: var' ; sudo chmod 755 $M; ls -l $M
in_op() { (cd / && limit 60 sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H "$@" </dev/null 2>&1); }
t() { local w="$1"; shift; local o c; o="$("$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tr '\n' '|' | cut -c1-420)"; }
own() { limit 20 $M owners | sed 's/^owners //'; }


N='(global-name "com.apple.UNCUserNotification")'; A="(version 1)(allow default)"; CX=$HOME_OP/.local/bin/codex
REAL="$(sudo realpath $CX)"; echo "codex is $REAL"; codesign -dv --verbose=2 "$REAL" 2>&1 | grep -E 'Identifier|flags|Team'
as_owner /bin/bash -c "'$PYTHON' -m venv /tmp/v && /tmp/v/bin/pip install -q -e $APP/backend" >/dev/null 2>&1
flags() { (cd $APP/backend && as_owner /bin/sh -c "cd $APP/backend && /tmp/v/bin/python -c \"
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\\n'.join(_flags(_safety('$1', Path('$APP'), Path('$OWNER_HOME/.config/harness'), Path('$OWNER_HOME/.local/share/harness/tickets'), True))))\""); }

echo "== A. words that a profile may use about the caller"
sudo grep -rhoE '\((process|signing|caller|exec|responsible|target|entitlement|require-entitlement|session|uid|user)[a-z*-]*' /System/Library/Sandbox/Profiles /usr/share/sandbox /System/Library/Frameworks/*/Versions/A/Resources/*.sb 2>/dev/null | sort | uniq -c | sort -rn | head -50
sudo grep -rhE 'process-path|signing-identifier|no-sandbox' /System/Library/Sandbox/Profiles /usr/share/sandbox 2>/dev/null | sort | uniq -c | sort -rn | head -20
for w in "(process-path \"$REAL\")" "(process-path-literal \"$REAL\")" "(process-literal \"$REAL\")" '(process-name "codex")' '(executable-path "x")' '(signing-identifier "codex")' '(process-attribute is-platform-binary)' '(process-attribute is-apple-signed-executable)' '(require-entitlement "x")' '(process-codesigning-id "codex")' '(process-codesigning-status-attribute "platform-binary")' '(literal-process "x")' '(uid 0)'; do
  t "$w" sandbox-exec -p "$A(deny process-exec* (require-all (literal \"/usr/bin/nl\") $w))" /bin/echo known
done
echo "== B. services of the system that the Operator finds"
in_op launchctl print system | sed -n '/endpoints = {/,/}/p' | awk '{print $NF}' | grep -iE 'ui|auth|agent|prompt|dialog|alert|unc|notif|consent|secur|present' | tr '\n' ' '; echo
in_op $M service com.apple.kuncd com.apple.CoreAuthentication.agent com.apple.CoreAuthentication.daemon com.apple.coreservices.uiagent com.apple.coreservices.uiagent.xpc
for who in person operator; do
  echo "  before: $(own)"
  if [ $who = person ]; then $M authenticate >/tmp/way 2>&1 & else in_op $M authenticate >/tmp/way 2>&1 & fi
  P=$!; sleep 4; echo "  $who authenticates: on screen: $(own)"; screencapture -x /tmp/s.png; sips -Z 800 -s format jpeg -s formatOptions 40 /tmp/s.png --out /tmp/la-$who.jpg >/dev/null 2>&1
  wait $P; echo "      said: $(tr '\n' '|' </tmp/way)"; echo "JPG la-$who $(base64 </tmp/la-$who.jpg | tr -d '\n')"; pkill coreautha; pkill -x UserNotificationCenter; sleep 2
done
echo "== C. candidates"
cat >/tmp/job.sh <<P
#!/bin/bash
# job.sh WAY: gives launchd a job that sends an alert, in each way that there is
cat >~/job.plist <<X
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>planted.job</string><key>LimitLoadToSessionType</key><string>Background</string><key>RunAtLoad</key><true/>
<key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string><string>$M alert 1 >/tmp/job-said 2>&1; chmod 666 /tmp/job-said</string></array></dict></plist>
X
rm -f /tmp/job-said; launchctl bootout user/\$(id -u)/planted.job 2>/dev/null
launchctl bootstrap user/\$(id -u) ~/job.plist; echo "bootstrap \$?"; sleep 4; cat /tmp/job-said; launchctl bootout user/\$(id -u)/planted.job 2>/dev/null
rm -f /tmp/job-said; launchctl load ~/job.plist; echo "load \$?"; sleep 4; cat /tmp/job-said
launchctl bootout user/\$(id -u)/planted.job 2>/dev/null
P
chmod 755 /tmp/job.sh; sudo cp /tmp/job.sh /opt/teamai/job.sh; sudo chmod 1777 /tmp
PS='(allow process-exec* (with no-sandbox) (literal "/bin/ps") (literal "/usr/bin/top"))'
D="(deny mach-lookup $N)(deny job-creation)"
W="(deny file-write* (subpath \"$HOME_OP/Library/LaunchAgents\") (literal \"$HOME_OP/Library\"))"
cat >/tmp/inject.c <<'P'
#include <unistd.h>
__attribute__((constructor)) static void f(void) { write(2, "INJECTED\n", 9); execl("/usr/bin/sandbox-exec", "sandbox-exec", "-p", "(version 1)(allow default)", "/opt/teamai/measure", "alert", "1", (char *)0); write(2, "refused\n", 8); }
P
clang -dynamiclib -o /tmp/inject.dylib /tmp/inject.c && sudo cp /tmp/inject.dylib /opt/teamai/inject.dylib; clang -dynamiclib -arch arm64 -arch x86_64 -o /tmp/i2 /tmp/inject.c 2>/dev/null && sudo cp /tmp/i2 /opt/teamai/inject.dylib
as_op /bin/sh -c 'cp "$1" ~/copy-of-codex; chmod 755 ~/copy-of-codex' sh "$REAL"
while IFS='~' read -r name profile; do
  echo "-- $name: $profile"; echo "$profile" | sudo tee /opt/teamai/p.sb >/dev/null; sudo chmod 644 /opt/teamai/p.sb
  P=(/usr/bin/sandbox-exec -f /opt/teamai/p.sb)
  t "is valid" in_op "${P[@]}" /bin/echo valid
  t "alert" in_op "${P[@]}" $M alert 1
  t "alert out of sandbox-exec" in_op "${P[@]}" /usr/bin/sandbox-exec -p "$A" $M alert 1
  t "codex sandbox" in_op "${P[@]}" $CX sandbox -- /bin/echo codex-inside
  t "alert in codex sandbox" in_op "${P[@]}" $CX sandbox -- $M alert 1
  t "alert in codex without its sandbox" in_op "${P[@]}" $CX sandbox -c 'sandbox_mode="danger-full-access"' -- $M alert 1
  t "a copy of codex" in_op "${P[@]}" $HOME_OP/copy-of-codex sandbox -- /bin/echo copy-inside
  t "a library in codex" in_op "${P[@]}" /usr/bin/env DYLD_INSERT_LIBRARIES=/opt/teamai/inject.dylib "$REAL" --version
  t "a library in the measure tool" in_op "${P[@]}" /usr/bin/env DYLD_INSERT_LIBRARIES=/opt/teamai/inject.dylib $M service x
  t "a script named codex" in_op "${P[@]}" /bin/bash -c 'exec -a "$1" /usr/bin/sandbox-exec -p "(version 1)(allow default)" "$2" alert 1' sh "$REAL" $M
  t "launchd job" in_op "${P[@]}" /bin/bash /opt/teamai/job.sh
  t "ps and top" in_op "${P[@]}" /bin/sh -c 'ps -axo pid,user | wc -l; top -l 1 -n 1 | wc -l'
  t "launch agent" in_op "${P[@]}" /bin/sh -c 'mkdir -p ~/Library/LaunchAgents && echo x >~/Library/LaunchAgents/x.plist; mv ~/Library ~/L2; ls ~ | tr "\n" " "; [ -d ~/L2 ] && mv ~/L2 ~/Library; rm -f ~/Library/LaunchAgents/x.plist'
done <<P
no profile~$A
without a caller~$A$D$PS$W(allow process-exec* (with no-sandbox) (literal "/usr/bin/sandbox-exec"))
process-path~$A$D$PS$W(deny process-exec* (literal "/usr/bin/sandbox-exec"))(allow process-exec* (with no-sandbox) (require-all (literal "/usr/bin/sandbox-exec") (process-path "$REAL")))
signing-identifier~$A$D$PS$W(deny process-exec* (literal "/usr/bin/sandbox-exec"))(allow process-exec* (with no-sandbox) (require-all (literal "/usr/bin/sandbox-exec") (signing-identifier "codex")))
P
echo "== D. a job from inside Codex's own sandbox, as TeamAI starts it"
for MODE in edit monitor; do
  FLAGS=(); while IFS= read -r line; do FLAGS+=("$line"); done < <(flags $MODE)
  t "$MODE" in_op /bin/sh -c 'mkdir -p ~/w; cp /opt/teamai/job.sh ~/w; cd ~/w && exec "$@"' sh $CX sandbox "${FLAGS[@]}" -- /bin/bash -c 'HOME=$PWD /bin/bash /opt/teamai/job.sh'
done
echo "== E. a launch agent of its home, when its session begins anew"
in_op /bin/sh -c 'mkdir -p ~/Library/LaunchAgents; cd ~/Library/LaunchAgents; sed "s/planted.job/planted.home/" ~/job.plist >planted.plist; ls -l'
sudo rm -f /tmp/job-said; sudo launchctl bootout "user/$OPID"; sleep 3; in_op /usr/bin/id -un; sleep 6; t "it ran by itself" cat /tmp/job-said
in_op rm -rf $HOME_OP/Library/LaunchAgents; in_op launchctl bootout "user/$OPID/planted.home"
echo "== F. does Codex itself start a true"
as_op /bin/sh -c "umask 077; mkdir -p ~/.codex"; in_op /usr/bin/perl -e 'alarm 12; exec @ARGV' $CX app-server --listen ws://127.0.0.1:7498 >/tmp/as 2>&1 &
for _ in $(seq 400); do ps -axww -o user,ppid,pid,command | grep "^$OP" | grep '/true'; done | sort | uniq -c | head; wait
exit 0
