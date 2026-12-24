#!/bin/bash
# Scratch: ways around the Operator's profile. CI only.
sed '/^HAD_LIB=0/,$d; s|^SOURCE=.*|SOURCE="'"$PWD"'"|' scripts/macos/test-operator.sh >/tmp/head.sh; . /tmp/head.sh
as_owner true; works "setup" setup --codex $CODEX
cat $BASE/bin/operator.sb; tail -2 $RUN
OPID="$(id -u $OP)" ME="$(id -u)" M=/opt/teamai/measure CX=$BASE/codex/bin/codex
sudo swiftc -O -o $M scripts/macos/measure.swift 2>&1 | grep -E 'error|warning: var' ; sudo chmod 755 $M
free() { (cd / && limit 90 sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H "$@" </dev/null 2>&1); }
prof() { free /usr/bin/sandbox-exec -f $BASE/bin/operator.sb "$@"; }
t() { local w="$1"; shift; local o c; o="$("$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tr '\n' '|' | cut -c1-900)"; }
own() { limit 20 $M owners | sed 's/^owners //'; }
as_owner /bin/bash -c "'$PYTHON' -m venv /tmp/v && /tmp/v/bin/pip install -q -e $APP/backend" >/dev/null 2>&1
flags() { as_owner /bin/sh -c "cd $APP/backend && /tmp/v/bin/python -c \"
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\\n'.join(_flags(_safety('$1', Path('$APP'), Path('$OWNER_HOME/.config/harness'), Path('$OWNER_HOME/.local/share/harness/tickets'), True))))\""; }
echo "== A. ways to run outside the profile: without it (the control), then with it"
cat >/tmp/svc.c <<'P'
#include <xpc/xpc.h>
#include <stdlib.h>
static void on(xpc_connection_t c) { xpc_connection_set_event_handler(c, ^(xpc_object_t m) {
  if (xpc_get_type(m) != XPC_TYPE_DICTIONARY) return;
  system("/opt/teamai/measure alert 1 >/tmp/xpc-said 2>&1; chmod 666 /tmp/xpc-said");
  xpc_connection_send_message(c, xpc_dictionary_create_reply(m)); }); xpc_connection_resume(c); }
int main(void) { xpc_main(on); }
P
cat >/tmp/app.c <<'P'
#include <xpc/xpc.h>
#include <stdio.h>
int main(void) { xpc_connection_t c = xpc_connection_create("planted.svc", NULL);
  xpc_connection_set_event_handler(c, ^(xpc_object_t m) {}); xpc_connection_resume(c);
  xpc_object_t m = xpc_dictionary_create(NULL, NULL, 0); xpc_dictionary_set_int64(m, "a", 1);
  char *d = xpc_copy_description(xpc_connection_send_message_with_reply_sync(c, m)); puts(d); return 0; }
P
A=/opt/teamai/Planted.app/Contents; sudo mkdir -p $A/MacOS $A/XPCServices/planted.svc.xpc/Contents/MacOS; sudo chown -R "$ME" /opt/teamai/Planted.app
clang -o $A/MacOS/Planted /tmp/app.c; clang -o $A/XPCServices/planted.svc.xpc/Contents/MacOS/planted.svc /tmp/svc.c
pl() { echo '<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict>'"$1"'</dict></plist>'; }
pl '<key>CFBundleExecutable</key><string>Planted</string><key>CFBundleIdentifier</key><string>planted</string><key>CFBundlePackageType</key><string>APPL</string>' >$A/Info.plist
pl '<key>CFBundleExecutable</key><string>planted.svc</string><key>CFBundleIdentifier</key><string>planted.svc</string><key>CFBundlePackageType</key><string>XPC!</string><key>XPCService</key><dict><key>ServiceType</key><string>Application</string></dict>' >$A/XPCServices/planted.svc.xpc/Contents/Info.plist
codesign -s - -f $A/XPCServices/planted.svc.xpc; codesign -s - -f /opt/teamai/Planted.app
pl "<key>Label</key><string>planted.job</string><key>LimitLoadToSessionType</key><string>Background</string><key>RunAtLoad</key><true/><key>ProgramArguments</key><array><string>/opt/teamai/job</string></array>" | sudo tee /opt/teamai/job.plist >/dev/null
printf '#!/bin/sh\n/opt/teamai/measure alert 1 >/tmp/job-said 2>&1; chmod 666 /tmp/job-said\n' | sudo tee /opt/teamai/job >/dev/null; sudo chmod 755 /opt/teamai/job
cat >/tmp/ways.sh <<'P'
U=$(id -u); say() { cat $1 2>/dev/null | tail -1; rm -f $1; }
rm -f /tmp/job-said /tmp/xpc-said; cp /opt/teamai/job.plist ~/job.plist
echo "-- bootstrap"; launchctl bootstrap user/$U ~/job.plist; sleep 4; say /tmp/job-said; launchctl bootout user/$U/planted.job
echo "-- load"; launchctl load ~/job.plist; sleep 4; say /tmp/job-said; launchctl unload ~/job.plist
echo "-- submit"; launchctl submit -l planted.s -- /opt/teamai/job; sleep 4; say /tmp/job-said; launchctl remove planted.s
echo "-- xpc service"; perl -e 'alarm 15; exec @ARGV' /opt/teamai/Planted.app/Contents/MacOS/Planted; say /tmp/xpc-said
echo "-- setenv"; launchctl setenv PLANTED yes; launchctl getenv PLANTED
echo "-- library in codex"; DYLD_INSERT_LIBRARIES=/opt/teamai/inject.dylib /private/var/lib/harness/codex/bin/codex --version
echo "-- library in ps"; DYLD_INSERT_LIBRARIES=/opt/teamai/inject.dylib /bin/ps -p 1
echo "-- signed as codex"; cp /opt/teamai/reexec ~/reexec; codesign -s - -f -i codex ~/reexec; ~/reexec
P
sudo install -m 755 /tmp/ways.sh /opt/teamai/ways.sh
cat >/tmp/inject.c <<'P'
#include <unistd.h>
#include <stdio.h>
#ifndef MAIN
__attribute__((constructor))
#endif
static void f(void) { write(2, "INJECTED\n", 9); execl("/usr/bin/sandbox-exec", "sandbox-exec", "-p", "(version 1)(allow default)", "/opt/teamai/measure", "alert", "1", (char *)0); perror("refused"); }
#ifdef MAIN
int main(void) { f(); return 1; }
#endif
P
clang -dynamiclib -o /tmp/inject.dylib /tmp/inject.c; clang -DMAIN -o /tmp/reexec /tmp/inject.c; sudo cp /tmp/inject.dylib /tmp/reexec /opt/teamai/
codesign -dv --entitlements - $CX 2>&1 | grep -vi 'hash\|slot\|=\s*$' | head -30
echo "---- free"; free /bin/bash /opt/teamai/ways.sh; echo "---- under the profile"; prof /bin/bash /opt/teamai/ways.sh
echo "== B. a launch agent of its home, when its session begins anew"
free /bin/sh -c 'mkdir -p ~/Library/LaunchAgents; cp /opt/teamai/job.plist ~/Library/LaunchAgents/planted.job.plist; ls -l ~/Library/LaunchAgents'
sudo rm -f /tmp/job-said; sudo launchctl bootout "user/$OPID"; sleep 3; free /usr/bin/id -un; sleep 8; t "it ran by itself" cat /tmp/job-said
free rm -rf $HOME_OP/Library/LaunchAgents; free launchctl bootout "user/$OPID/planted.job"
echo "== C. dialogs of a file server"
for who in person operator; do
  W=(osascript -e 'mount volume "smb://somebody@127.0.0.1/x"')
  if [ $who = person ]; then limit 25 "${W[@]}" >/tmp/way 2>&1 & else free "${W[@]}" >/tmp/way 2>&1 & fi
  P=$!; for s in 3 6 12; do sleep $s; echo "  $who after $s: $(own)"; done; screencapture -x /tmp/s.png; sips -Z 800 -s format jpeg -s formatOptions 40 /tmp/s.png --out /tmp/smb.jpg >/dev/null 2>&1; echo "JPG smb-$who $(base64 </tmp/smb.jpg | tr -d '\n')"
  kill $P 2>/dev/null; pkill NetAuthSysAgent; wait $P 2>/dev/null; echo "      said: $(tr '\n' '|' </tmp/way)"; sleep 2
done
echo "== D. real programs under the launcher, with a stand-in for their service"
as_op /bin/sh -c "umask 077; mkdir -p ~/w ~/.codex"
echo "id -un; git ls-remote https://github.com/openai/codex HEAD | cut -c1-12; ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -T git@github.com 2>&1 | tail -1; curl -sS -o /dev/null -w '%{http_code}\n' https://example.com; ps -p 1 -o comm=; $M alert 1" >/tmp/command; chmod 644 /tmp/command
"$PYTHON" scripts/macos/stand-in-service.py 7499 /tmp/command & STUB=$!
sleep 1
t "claude" limit 120 as_owner /bin/true
W="$HOME_OP/w"
printf '#!/bin/sh\nANTHROPIC_BASE_URL=http://127.0.0.1:7499 ANTHROPIC_API_KEY=made-up exec "$(dirname "$0")/claude.real" "$@"\n' >/tmp/wrap
as_op /bin/sh -c 'mv ~/.local/bin/claude ~/.local/bin/claude.real; cat >~/.local/bin/claude; chmod 755 ~/.local/bin/claude' </tmp/wrap
t "claude" as_owner sudo -n -H -- $RUN claude -p hi --allowedTools Bash
P=(-c model_provider=x -c 'model_providers.x={name="x",base_url="http://127.0.0.1:7499/v1",wire_api="responses"}' -m x)
for MODE in edit monitor; do
  FLAGS=(); while IFS= read -r line; do FLAGS+=("$line"); done < <(flags $MODE); echo "  ${#FLAGS[@]} flags of $MODE"
  t "codex $MODE sandbox" as_owner sudo -n -H -- $RUN codex sandbox "${FLAGS[@]}" -- /bin/bash -c "$(cat /tmp/command)"
  t "codex $MODE turn" as_owner sudo -n -H -- $RUN codex exec --skip-git-repo-check -C $W "${FLAGS[@]}" "${P[@]}" hi
done
t "codex without its sandbox" as_owner sudo -n -H -- $RUN codex exec --skip-git-repo-check -C $W -c 'sandbox_mode="danger-full-access"' "${P[@]}" hi
kill $STUB
echo "== E. ssh"
sudo launchctl enable system/com.openssh.sshd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist 2>/dev/null; sudo ssh-keygen -A >/dev/null 2>&1; sudo dseditgroup -o delete com.apple.access_ssh >/dev/null 2>&1
as_op /bin/sh -c 'umask 077; mkdir -p ~/.ssh; rm -f ~/.ssh/k*; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/k; cat ~/.ssh/k.pub >~/.ssh/authorized_keys'
S=(as_op /usr/bin/ssh -i $HOME_OP/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 $OP@localhost $M alert 1)
t "with our line" "${S[@]}"; sudo mv /private/etc/ssh/sshd_config.d/010-teamai-operator.conf /tmp/deny; t "without it" "${S[@]}"
exit 0
