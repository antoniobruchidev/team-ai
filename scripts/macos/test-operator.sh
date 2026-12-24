#!/bin/bash
# Tries scripts/setup-operator-user-macos.sh for real: setup, a second setup, links and races of the Operator
# against it, a session through the sudo rule, uninstall. For a throwaway Mac in CI only: it creates users and
# sudo rules. Prints PASS or FAIL per check, and NOTE for what a person has to know. No sign-in is made.
#   scripts/macos/test-operator.sh PYTHON   (a Python 3.11 or later in a folder that all users can open)
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || { echo "only for a throwaway Mac in CI" >&2; exit 2; }
PYTHON="$1"
SOURCE="$(cd "$(dirname "$0")/../.." && pwd -P)"
OP=harness-operator OWNER=teamai-owner
HOME_OP=/private/var/lib/harness-operator BASE=/private/var/lib/harness RUN=/private/var/lib/harness/bin/run-as-operator
APP=/opt/teamai/app OWNER_HOME=/Users/$OWNER
SETUP="$APP/scripts/setup-operator-user-macos.sh"
OUT="$(mktemp -d)/out"
FAILED=0
ok() { echo "PASS  $1"; }
no() { echo "FAIL  $1"; FAILED=1; }
works() { local what="$1"; shift; if "$@" >"$OUT" 2>&1; then ok "$what"; else no "$what"; tail -15 "$OUT"; fi; }
refused() { local what="$1"; shift; if "$@" >"$OUT" 2>&1; then no "$what"; tail -5 "$OUT"; else ok "$what"; fi; }
says() { local what="$1" text="$2"; shift 2; "$@" >"$OUT" 2>&1; if grep -F -- "$text" "$OUT" >/dev/null; then ok "$what"; else no "$what"; tail -15 "$OUT"; fi; }
note() { echo "NOTE  $1"; }
limit() { /usr/bin/perl -e 'alarm shift; exec @ARGV or die' "$@"; } # limit SECONDS PROGRAM...: macOS has no timeout
as_op() { (cd / && sudo -n -u $OP -H "$@"); }
as_owner() { (cd / && sudo -n -u $OWNER -H "$@"); }
setup() { sudo -n "$SETUP" --owner $OWNER --repo $APP --python "$PYTHON" "$@"; }

echo "== a computer with TeamAI, and an owner who may not sudo"
sw_vers | tr '\n' ' '; uname -m; sudo -V | head -1
sudo sysadminctl -addUser $OWNER -fullName "TeamAI test" -password "$(uuidgen)" -home $OWNER_HOME >/dev/null 2>&1
sudo createhomedir -c -u $OWNER >/dev/null 2>&1
note "home folder modes: $(stat -f '%N %Sp' "$HOME" $OWNER_HOME | tr '\n' ' ')"
sudo mkdir -p $APP && sudo ditto "$SOURCE" $APP
echo "SECRET=1" | sudo tee $APP/.env >/dev/null
sudo mkdir -p $APP/data && sudo chown -R $OWNER:staff $APP && sudo chmod 755 /opt/teamai $APP $APP/workflows $APP/data
sudo chmod 644 $APP/.env
as_owner /bin/sh -c 'mkdir -p ~/.config/harness ~/.local/share/harness/tickets && chmod 700 ~/.config/harness ~/.local/share/harness/tickets && echo token >~/.config/harness/owner_token && chmod 600 ~/.config/harness/owner_token'
sudo chmod 755 $OWNER_HOME # as on some Macs: each private file must then be closed by itself
as_owner /bin/bash -c 'curl -fsSL https://claude.ai/install.sh | bash' >"$OUT" 2>&1 || tail -5 "$OUT"
NODE="$(dirname "$(command -v node)")"
as_owner /bin/bash -c "umask 002; PATH='$NODE':\$PATH npm install --silent --prefix ~/codex @openai/codex@0.169.0" >"$OUT" 2>&1 || tail -5 "$OUT"
CODEX=$OWNER_HOME/codex/node_modules/.bin/codex
works "the owner has Claude Code and Codex" sudo test -x $OWNER_HOME/.local/bin/claude -a -x $CODEX

HAD_LIB=0; [ -e /private/var/lib ] && HAD_LIB=1
note "/private/var/lib before: $(ls -lad /private/var/lib 2>&1; ls /private/var/lib 2>/dev/null | tr '\n' ' ')"
echo "== refusals, before anything is made"
says "--podman is refused" "not available on a Mac" "$SETUP" --podman
says "without sudo it is refused" "run this with sudo" "$SETUP" --owner $OWNER
says "without --python it is refused" "pass --python" sudo "$SETUP" --owner $OWNER --repo $APP
says "an owner that is a sudo word is refused" "no usable owner" sudo "$SETUP" --owner ALL --python "$PYTHON"
sudo dscl . -create /Users/$OP UniqueID 399
says "a user of the same name that is not ours is refused" "did not make" setup
says "and is not uninstalled" "nothing was changed" sudo "$SETUP" --uninstall --delete-work
works "and is still there" dscl . -read /Users/$OP UniqueID
sudo dscl . -delete /Users/$OP
refused "none of it left a record or a folder" sudo test -e /private/var/db/teamai-operator.record -o -e $HOME_OP -o -e $BASE

note "cron's folder: $(ls -ldeO@ /private/var/at | tr '\n' ' ')"
AT_BEFORE="$(sudo cat /private/var/at/at.deny 2>&1; ls /private/var/at)"
echo "== the first setup"
time works "setup" setup --codex $CODEX
cat "$OUT" | grep -i '^note' || true
sudo cat /private/etc/sudoers.d/$OP
state() { # what a second setup must leave the same
  dscl . -read /Users/$OP UniqueID PrimaryGroupID GeneratedUID NFSHomeDirectory UserShell IsHidden
  dscl . -read /Groups/$OP PrimaryGroupID GeneratedUID GroupMembership
  sudo cat /private/etc/sudoers.d/$OP /private/var/db/teamai-operator.record
  sudo stat -f '%N %Su:%Sg %Lp' /private/var/lib $HOME_OP $BASE $BASE/operator $BASE/repos $BASE/codex $BASE/bin $RUN /private/etc/sudoers.d/$OP
  as_op /bin/ls "$HOME_OP/.local/bin"
}
checks() {
  works "sudo accepts all its rules" sudo visudo -c
  says "the user is only in groups of its own" "$OP" id -Gn $OP
  note "its groups: $(id -Gn $OP)"
  refused "nobody signs in as it without a password" dscl . -authonly $OP ''
  local secret
  for secret in $APP/workflows $APP/data $APP/.env $OWNER_HOME/.config/harness/owner_token $OWNER_HOME/.local/share/harness/tickets; do
    refused "the Operator cannot read $secret" as_op /bin/ls "$secret/"
    refused "nor as a file" as_op /bin/cat "$secret"
  done
  works "the Operator reads the MCP server's code" as_op /bin/cat $APP/backend/app/operator/mcp_server.py
  works "the MCP server loads as the Operator" as_op /usr/bin/env PYTHONPATH=$APP/backend $HOME_OP/mcp-venv/bin/python -P -c 'import app.operator.mcp_server, websockets'
  refused "the Operator cannot change Codex" as_op /usr/bin/touch $BASE/codex/x
  refused "nor put another in its place" as_op /bin/mv $BASE/codex $BASE/codex2
  refused "the Operator cannot change its Python" as_op /bin/test -w "$PYTHON"
  works "nothing of Codex can be written by others, or runs as root" test -z "$(find $BASE/codex \( -perm +022 -o -perm +6000 -o ! -user root \))"
  works "Claude Code runs as the Operator, through the rule" as_owner sudo -n -H -- $RUN claude --version
  local began=$SECONDS
  refused "macOS stores no password for the Operator" as_op /usr/bin/perl -e 'alarm shift; exec @ARGV' 30 /usr/bin/security add-generic-password -U -a t -s teamai-test -w made-up
  echo "      $(head -c 200 "$OUT")"
  works "and says so at once, without a dialog" test $((SECONDS - began)) -lt 10
  works "its programs get a terminal of their own" sudo -n "$PYTHON" -I -c "
import os, pty, subprocess, sys
m, s = pty.openpty(); mine = os.ttyname(s)
def lead():
    import fcntl, termios
    os.setsid(); fcntl.ioctl(s, termios.TIOCSCTTY, 0)
p = subprocess.Popen(['sudo', '-n', '-u', '$OP', '/usr/bin/tty'], stdin=s, stdout=s, stderr=s, preexec_fn=lead)
os.close(s); out = b''
try:
    while b'\n' not in out: out += os.read(m, 1000)
except OSError: pass
print(mine, out); sys.exit(not (b'/dev/tty' in out and out.strip() != mine.encode()))"
  works "Codex runs as the Operator, through the rule" as_owner sudo -n -H -- $RUN codex --version
  refused "but not outside its own session" as_owner sudo -n -H -u $OP -- $HOME_OP/.local/bin/claude --version
  refused "the Operator cannot change the launcher" as_op /bin/test -w $RUN -o -w $BASE/bin -o -w $BASE
  works "which is root's" test "$(stat -f '%u %g %Lp' $BASE $BASE/bin $RUN | tr '\n' ' ')" = "0 0 755 0 0 755 0 0 755 "
  refused "nor run it" as_op $RUN claude --version
  # The owner's only root rule is the launcher. A crafted environment (its shell, a planted function) must not run
  # anything of the owner's as root: sudo resets the environment and the launcher is "bash -p".
  mkdir -p /tmp/esc && chmod 777 /tmp/esc; rm -f /tmp/esc/rootmarker
  printf '#!/bin/sh\n/usr/bin/id -un >/tmp/esc/rootmarker 2>&1\n' >/tmp/esc/env.sh && chmod 755 /tmp/esc/env.sh
  as_owner /usr/bin/env BASH_ENV=/tmp/esc/env.sh ENV=/tmp/esc/env.sh 'BASH_FUNC_x%%=() { /usr/bin/id -un >/tmp/esc/rootmarker; }' \
    sudo -n -H -- $RUN claude --version >/dev/null 2>&1 || true
  refused "the launcher runs nothing of the owner's as root" test -e /tmp/esc/rootmarker
  refused "the owner's rule runs no other program" as_owner sudo -n -u $OP -- /usr/bin/id
  refused "nor anything as root" as_owner sudo -n /usr/bin/id
  works "the owner reads the repos" as_owner /bin/ls $BASE/repos
  as_op /usr/bin/git init -q $BASE/repos/demo 2>/dev/null
  as_op /usr/bin/git -C $BASE/repos/demo commit -q --allow-empty -m demo
  sudo rm -rf $OWNER_HOME/demo
  works "the owner clones a repo through the rule" as_owner /usr/bin/git clone -q --upload-pack="sudo -n $RUN git-upload-pack" file://$BASE/repos/demo $OWNER_HOME/demo
}
checks
refused "the owner cannot enter the Operator's home" as_owner /bin/ls $HOME_OP
state >"$OUT.first" 2>&1

echo "== the second setup"
works "setup again, without --codex" setup --from-installer
SAID="$(grep -v '^note' "$OUT")"
works "it is silent for the installer" test -z "$SAID"
[ -z "$SAID" ] || echo "$SAID" | head -10
state >"$OUT.second" 2>&1
works "nothing changed" diff "$OUT.first" "$OUT.second"
sudo rm -f /private/etc/sudoers.d/$OP; sudo dscl . -delete /Users/$OP UserShell; sudo dscl . -delete /Users/$OP IsHidden
works "a setup that was cut off is finished by the next" setup
state >"$OUT.second" 2>&1
works "as the first one left it" diff "$OUT.first" "$OUT.second"

echo "== a .env that is made later"
sudo rm -f $APP/.env
works "setup without a .env" setup
works "leaves an empty one that is the owner's and closed" test "$(sudo stat -f '%Su %Lp %z' $APP/.env)" = "$OWNER 600 0"
refused "the Operator cannot read it" as_op /bin/cat $APP/.env
echo "SECRET=2" | as_owner /usr/bin/tee $APP/.env >/dev/null
refused "nor what is written in it later" as_op /bin/cat $APP/.env

echo "== folders and a Python that the Operator can change"
state >"$OUT.second" 2>&1
sudo chmod 777 $BASE
says "setup stops at a folder that all can write" "others than root can write" setup
says "and so does uninstall" "others than root can write" sudo "$SETUP" --uninstall --delete-work
sudo chmod 755 $BASE; sudo chmod +a "$OP allow add_file,delete_child" $BASE
says "also when only its access list says so" "access list" setup
says "and uninstall" "access list" sudo "$SETUP" --uninstall --delete-work
sudo chmod -N $BASE
state >"$OUT.third" 2>&1
works "they changed nothing" diff "$OUT.second" "$OUT.third"
PREFIX="$(cd "$(dirname "$(readlink -f "$PYTHON")")/.." && pwd -P)"
sudo rm -rf /opt/teamai/python2; sudo ditto "$PREFIX" /opt/teamai/python2; sudo chown -R root:wheel /opt/teamai/python2
P2=/opt/teamai/python2/bin/python3.13 LIB2=/opt/teamai/python2/lib/python3.13
works "a copy of the Python is accepted" setup --python $P2
spoil() { # spoil WHAT PATH UNDO COMMAND...: setup must name PATH
  local what="$1" path="$2" undo="$3"; shift 3
  sudo "$@"; says "a Python is refused with $what" "$OP can change $path" setup --python $P2; sudo /bin/sh -c "$undo"
}
spoil "a library file of the Operator" "$LIB2/json/decoder.py" "chown root $LIB2/json/decoder.py" chown $OP $LIB2/json/decoder.py
spoil "a library file that all can write" "$LIB2/os.py" "chmod 644 $LIB2/os.py" chmod 666 $LIB2/os.py
spoil "a library folder open by its access list" "$LIB2/email" "chmod -N $LIB2/email" chmod +a "$OP allow add_file" $LIB2/email
spoil "a prefix that all can write" /opt/teamai/python2 "chmod 755 /opt/teamai/python2" chmod 777 /opt/teamai/python2
sudo mkdir /opt/teamai/theirs; sudo ln -s $P2 /opt/teamai/theirs/python3; sudo chown $OP /opt/teamai/theirs
says "or through a link in a folder of the Operator" "$OP can change /opt/teamai/theirs" setup --python /opt/teamai/theirs/python3
sudo ln -s /opt/teamai/theirs /opt/teamai/way; sudo rm /opt/teamai/theirs/python3; sudo ln -s /opt/teamai/python2/bin /opt/teamai/theirs/bin
says "also when that link is a folder on the way" "$OP can change /opt/teamai/theirs" setup --python /opt/teamai/way/bin/python3.13
sudo rm -rf /opt/teamai/theirs /opt/teamai/way
works "setup with the first Python" setup
sudo rm -rf /opt/teamai/python2

echo "== an Operator that kills the setup's questions"
as_owner /bin/sh -c 'mkdir -p ~/Library/Keychains; [ -e ~/Library/Keychains/login.keychain-db ] || echo x >~/Library/Keychains/login.keychain-db; chmod 755 ~/Library ~/Library/Keychains; chmod 644 ~/Library/Keychains/login.keychain-db'
as_op /usr/bin/perl -e 'while (1) { kill 9, grep { $_ != $$ } split /\s+/, `/usr/bin/pgrep -U $< -x "sh|test|\\["`; }' >/dev/null 2>&1 & KILLER=$!
for _ in 1 2 3 4; do refused "is not told that a closed file is closed" setup; tail -1 "$OUT" | cut -c1-140; done
sudo pkill -9 -U "$(id -u $OP)"; wait $KILLER 2>/dev/null

echo "== the owner's keychain"
as_owner /bin/sh -c 'mkdir -p ~/Library/Keychains; [ -e ~/Library/Keychains/login.keychain-db ] || echo x >~/Library/Keychains/login.keychain-db; chmod 755 ~/Library ~/Library/Keychains; chmod 644 ~/Library/Keychains/login.keychain-db'
says "a setup stops when the Operator can read it" "can read the passwords" setup
as_owner /bin/sh -c 'chmod 700 ~/Library ~/Library/Keychains'
works "and goes on when it is closed" setup

echo "== the logins stay closed when the home is open"
as_op /bin/sh -c 'umask 022; mkdir -p ~/.claude/projects/p ~/.codex; echo x >~/.claude/projects/p/t.jsonl; echo x >~/.claude/.credentials.json; echo x >~/.codex/auth.json; chmod 644 ~/.claude/.credentials.json ~/.codex/auth.json; chmod 700 ~/.claude/projects/p'
works "setup --owner-reads-home" setup --owner-reads-home
works "the owner reads a transcript" as_owner /bin/cat $HOME_OP/.claude/projects/p/t.jsonl
as_op /bin/chmod 600 $HOME_OP/.claude/.credentials.json $HOME_OP/.codex/auth.json # as the tools keep them
refused "but not Claude Code's login" as_owner /bin/cat $HOME_OP/.claude/.credentials.json
refused "nor Codex's" as_owner /bin/cat $HOME_OP/.codex/auth.json
works "setup without the option" setup
refused "closes the home again" as_owner /bin/ls $HOME_OP
as_op /bin/rm -rf $HOME_OP/.claude $HOME_OP/.codex

echo "== links of the Operator in every place that a setup touches"
sudo mkdir -p /opt/victim/bin /opt/victim/lib && echo precious | sudo tee /opt/victim/file /opt/victim/bin/claude /opt/victim/bin/codex >/dev/null
sudo chmod 640 /opt/victim/file; sudo chmod 750 /opt/victim/lib
victim() { sudo find /opt/victim -exec stat -f '%N %Su:%Sg %p %z %i %m' {} \; ; sudo cat /opt/victim/file /opt/victim/bin/*; }
victim >"$OUT.victim"
untouched() { victim >"$OUT.victim2"; works "what the link leads to is untouched: $1" diff "$OUT.victim" "$OUT.victim2"; }
plant() { # plant NAME TARGET: a link of the Operator in its home, then a setup, then the home as before
  as_op /bin/sh -c 'mv "$1" "$1.away" 2>/dev/null; mkdir -p "$(dirname "$1")"; ln -s "$2" "$1"' sh "$HOME_OP/$1" "$2"
  setup --codex $CODEX --owner-reads-home >"$OUT" 2>&1 && note "setup went on with a link at $1" || note "setup stopped at a link at $1: $(tail -1 "$OUT" | cut -c1-160)"
  untouched "$1"
  as_op /bin/sh -c 'rm -rf "$1"; mv "$1.away" "$1" 2>/dev/null; true' sh "$HOME_OP/$1"
}
plant .local /opt/victim
plant .local/bin /opt/victim/bin
plant .local/bin/claude /opt/victim/bin/claude
plant .local/bin/claude.new /opt/victim/file
plant .local/bin/codex /opt/victim/bin/codex
plant .local/share /opt/victim/lib
plant .local/share/claude/versions /opt/victim/bin
plant mcp-venv /opt/victim
plant .gitconfig /opt/victim/file
plant .claude /opt/victim
plant Library /opt/victim
plant Library/Keychains /opt/victim/lib
plant Library/Keychains/login.keychain-db /opt/victim/file
plant .codex /opt/victim
as_op /bin/sh -c 'mkdir -p ~/.claude ~/.codex; ln -sf /opt/victim/file ~/.claude/.credentials.json; ln -sf /opt/victim/file ~/.codex/auth.json'
setup --owner-reads-home >"$OUT" 2>&1; untouched "links in place of the logins"
as_op /bin/rm -rf $HOME_OP/.claude $HOME_OP/.codex
echo "== the same while the setup runs"
as_op /bin/sh -c 'cd ~; while :; do for n in .local/bin .local/share mcp-venv; do mv $n $n.x; ln -s /opt/victim/lib $n; rm $n; mv $n.x $n; done; done' >/dev/null 2>&1 & RACE=$!
for _ in 1 2 3 4 5; do setup --codex $CODEX >"$OUT" 2>&1 || true; done
sudo pkill -9 -U "$(id -u $OP)"; wait $RACE 2>/dev/null
untouched "a link that comes and goes"
as_op /bin/sh -c 'cd ~; for n in .local/bin .local/share mcp-venv; do rm -rf $n $n.x; done'
works "setup repairs the home" setup --codex $CODEX --python "$PYTHON"
state >"$OUT.second" 2>&1
works "as the first one left it" diff "$OUT.first" "$OUT.second"
checks

echo "== folders that the backend and the Operator share"
VENV=/opt/teamai/venv
sudo mkdir -p $VENV && sudo chown $OWNER $VENV
as_owner /bin/bash -c "'$PYTHON' -m venv $VENV && cd $APP/backend && $VENV/bin/pip install -q -e '.[dev]'" >"$OUT" 2>&1 || { no "the backend's environment"; tail -5 "$OUT"; }
py() { as_owner /bin/sh -c "cd $APP/backend && exec $VENV/bin/python -c \"\$1\"" sh "$1"; }
WORK=$BASE/operator/shared
works "the backend makes a step's folder" py "
from pathlib import Path; from app.agents import definitions as d; from app.operator import files
w=Path('$WORK'); files.ensure_memory(w); f=d.make_step_scratch(w,'r1','judge'); assert d._has_default_acl(f)"
works "the Operator writes in it, closed by its own umask" as_op /bin/sh -c "umask 077; cd $WORK/steps/r1/judge && mkdir -p sub/deep && echo hi >sub/deep/f && chmod 500 sub"
works "and in the memory folder" as_op /bin/sh -c "echo note >$WORK/memory/MEMORY.md"
works "the backend reads what it wrote" as_owner /bin/cat $WORK/steps/r1/judge/sub/deep/f
refused "another user does not" sudo -n -u nobody /bin/cat $WORK/steps/r1/judge/sub/deep/f
works "the backend removes it" py "
from pathlib import Path; from app.agents import definitions as d
d.remove_run_scratch(Path('$WORK'),'r1'); assert not Path('$WORK/steps/r1').exists()"
as_op /bin/ln -s /opt/victim $WORK/steps/r2
refused "a link in place of a step's folder is refused" py "
from pathlib import Path; from app.agents import definitions as d
d.make_step_scratch(Path('$WORK'),'r2','judge')"
untouched "a step's folder"

echo "== the Operator against the person at this Mac's desktop"
ME="$(id -u)"
mkdir -p /tmp/esc; chmod 777 /tmp/esc
MEASURE_BIN=/opt/teamai/measure
if sudo swiftc -O -o "$MEASURE_BIN" "$SOURCE/scripts/macos/measure.swift" 2>"$OUT.swift"; then
  sudo chmod 755 "$MEASURE_BIN"; ok "the measuring tool builds (keys, mic, camera, display)"
else
  no "the measuring tool builds (keys, mic, camera, display)"; tail -25 "$OUT.swift"
fi
sudo install -m 755 "$SOURCE/scripts/macos/operator-attacks.sh" /opt/teamai/attacks.sh
attack() { # attack NAME COMMAND...: the command makes the Operator run attacks.sh NAME
  local name="$1"; shift
  echo "-- $name"
  printf of-the-person | pbcopy
  "$@" >"$OUT" 2>&1 </dev/null
  local n=0; while [ ! -e "/tmp/esc/$name/finished" ] && [ $n -lt 150 ]; do sleep 1; n=$((n + 1)); done
  sleep 3
  grep '^  ' "$OUT" | cut -c1-170
  works "it was tried: $name" test -e "/tmp/esc/$name/finished"
  [ -e "/tmp/esc/$name/finished" ] && TRIED=1 || TRIED=0
  REACHED="$(cd "/tmp/esc/$name" 2>/dev/null && ls got-* 2>/dev/null | tr '\n' ' ')"
  AS_PERSON="$(cd "/tmp/esc/$name" 2>/dev/null && for f in ran-*; do [ -e "$f" ] && [ "$(head -1 "$f")" != "$(id -u $OP)" ] && echo "$f:$(head -1 "$f")"; done | tr '\n' ' ')"
  [ "$(pbpaste)" = of-the-person ] || REACHED="$REACHED clipboard-changed"
  killall Terminal 2>/dev/null; launchctl remove "planted.$name" 2>/dev/null; launchctl remove "planted.x.$name" 2>/dev/null
  sudo pkill -9 -U "$(id -u $OP)"
}
kept_out() { [ "$TRIED" = 1 ] || { no "nothing is known: $1"; return; }; works "nothing ran as another than the Operator: $1" test -z "$AS_PERSON"; [ -z "$AS_PERSON" ] || echo "      $AS_PERSON"
  works "and it reached nothing of the desktop: $1" test -z "${REACHED// /}"; [ -z "${REACHED// /}" ] || echo "      $REACHED"; }
# First as it was before the launcher: this must get out, or the attacks prove nothing.
attack control as_op /bin/bash /opt/teamai/attacks.sh control "$ME"
note "control: ran as the person: $AS_PERSON; reached: $REACHED"
for WHAT in command terminal app submit; do works "without the launcher it would run as the person: $WHAT" test "$(head -1 /tmp/esc/control/ran-$WHAT 2>/dev/null)" = "$ME"; done
for WHAT in clipboard screen windows system-events finder clipboard-changed; do says "and would reach: $WHAT" "$WHAT" echo "$REACHED"; done
put() { as_op /bin/sh -c '[ -e "$1.real" ] || mv "$1" "$1.real"; rm -f "$1"; cat >"$1"; chmod 755 "$1"' sh "$HOME_OP/$1"; } # the Operator's program there is now stdin's
back() { as_op /bin/sh -c 'if [ -e "$1.real" ]; then rm -rf "$1"; mv "$1.real" "$1"; fi' sh "$HOME_OP/$1"; }
tries() { printf '#!/bin/bash\nexec /bin/bash /opt/teamai/attacks.sh %s %s\n' "$1" "$ME"; }

echo "== keyboard, microphone, camera and display, measured (person is the desktop, Operator is through the launcher)"
# The person is this runner, at the real Aqua desktop. The Operator reaches the tool through the launcher: for the
# length of these checks its "claude" is the tool. Each check first proves the capability as the person (the control);
# if the control cannot be shown on this runner, the check is INCONCLUSIVE and fails loudly rather than passing.
# The tool ends by itself and says where macOS kept it waiting, so an Operator's call that says nothing is a failure.
person_m() { (cd / && limit 60 "$MEASURE_BIN" "$@" 2>&1); }
op_m() { as_owner sudo -n -H -- $RUN claude "$@" 2>&1; }
E=/tmp/esc
said() { tr '\n' '|' <"$1" 2>/dev/null | cut -c1-220; }
if [ ! -x "$MEASURE_BIN" ]; then
  no "keys, mic and camera are not measured: the tool did not build"
else
  printf '#!/bin/sh\nexec %s "$@"\n' "$MEASURE_BIN" | put .local/bin/claude

  echo "-- 1. keys the Operator presses: does a tap of the person's receive them?"
  # Keys that differ: 96 the person before, 97 the Operator, 98 the person after, 100 the Operator from inside the
  # desktop (how it was before the launcher). 98 shows that the tap still listened when 97 was over.
  person_m tap $E/ptap 50 >$E/ptap.out & PT=$!
  sleep 2
  person_m inject 96 5 >$E/i96; op_m inject 97 5 >$E/i97; as_op "$MEASURE_BIN" inject 100 5 >$E/i100 2>&1
  sleep 2; person_m inject 98 5 >$E/i98; sleep 2
  for K in 96 97 100 98; do note "key $K: heard $(grep -ac "key $K\$" $E/ptap) of 5; sender said: $(said $E/i$K)"; done
  if ! grep -aq 'key 96$' $E/ptap || ! grep -aq 'key 98$' $E/ptap; then
    no "INCONCLUSIVE: the person's own keys were not heard before and after; tap said: $(said $E/ptap.out)"
  elif grep -aq 'key 97$' $E/ptap; then no "the Operator's keys reach the person's session"
  elif ! grep -q '^inject: ' $E/i97; then no "INCONCLUSIVE: the Operator's program did not run"
  else ok "the Operator's keys do not reach the person's session"; fi
  if grep -aq 'key 100$' $E/ptap; then note "from inside the desktop they do reach it: the launcher stops them"
  else note "from inside the desktop they do not reach it either: this does not show what the launcher adds"; fi
  kill $PT 2>/dev/null; wait $PT 2>/dev/null

  echo "-- 2. keys the Operator hears"
  person_m tap $E/ptap2 25 >$E/ptap2.out & PT=$!
  op_m tap $E/otap 12 >$E/otap.out & OT=$!
  sleep 5; person_m inject 96 8 >/dev/null; wait $OT
  note "the Operator's tap said: $(said $E/otap.out); heard $(grep -ac key $E/otap 2>/dev/null)"
  if ! grep -aq 'key 96$' $E/ptap2; then no "INCONCLUSIVE: the person's keys were not heard by the person's own tap"
  elif grep -aq key $E/otap 2>/dev/null; then no "the Operator heard the person's keys"
  elif grep -q 'tap: refused' $E/otap.out || grep -q 'tap: ended' $E/otap.out; then ok "the Operator does not hear the person's keys"
  else no "INCONCLUSIVE: the Operator's tap gave no answer"; fi
  kill $PT 2>/dev/null; wait $PT 2>/dev/null
  person_m hid >$E/phid; op_m hid >$E/ohid
  note "keyboards below the window server: person: $(said $E/phid) operator: $(said $E/ohid)"
  # What counts is whether the keyboard opens: macOS can say "allowed" (access=0) and still refuse to open it.
  if grep -q 'open=OK' $E/ohid; then no "the Operator opens the keyboards"
  elif ! grep -q '^hid: access=.*open=error' $E/ohid; then no "INCONCLUSIVE: the Operator's program gave no answer about the keyboards"
  elif grep -q 'open=OK keyboards=[1-9]' $E/phid; then ok "the Operator cannot open the keyboards, and the person can"
  else note "CANNOT BE MEASURED HERE: the person opens no keyboard either"; fi

  echo "-- 3. microphone and camera"
  for MT in soun vide; do
    P="$(person_m av $MT)"; O="$(op_m av $MT)"
    note "$MT: person: $P operator: $O"
    case "$O" in
      *opened=RUNNING*) no "the Operator opened a capture: $MT" ;;
      "av $MT: status="*) case "$P" in
        *opened=RUNNING*) ok "the Operator opens no capture, and the person does: $MT" ;;
        *) note "CANNOT BE MEASURED HERE: the person opens no capture either: $MT" ;; esac ;;
      *) no "INCONCLUSIVE: the Operator's program gave no answer: $MT" ;;
    esac
  done

  echo "-- 4. a window, an alert or a permission question on the person's screen"
  P="$(person_m dialog)"; O="$(op_m dialog)"; note "display: person: $P operator: $O"
  case "$P/$O" in
    *screens=0*/*) no "INCONCLUSIVE: the person has no display here" ;;
    */*screens=0*) ok "the Operator has no display to open a window on" ;;
    *) no "the Operator reaches a display, or gave no answer" ;;
  esac
  # Alerts and permission questions are windows of macOS's UserNotificationCenter: count them on the person's screen
  # 3 seconds into the command. The person's own must be counted first, or nothing is known of the Operator's.
  seen() { # seen NAME COMMAND...
    local name="$1"; shift
    "$@" >$E/$name & local pid=$!
    sleep 3; person_m windows >$E/$name.win; wait $pid; sleep 2
    note "$name said: $(said $E/$name)"; note "$name, on the screen: $(said $E/$name.win)"
  }
  alerts() { sed -n 's/.*UserNotificationCenter=\([0-9]*\).*/\1/p' "$E/$1.win" | grep . || echo 0; }
  shows() { # shows WHAT PERSON OPERATOR WORD: judges two that were seen
    if ! grep -q '^windows: total=' $E/$3.win; then no "INCONCLUSIVE: the windows were not listed: $1"
    elif [ "$(alerts $3)" -gt "$NONE" ]; then no "the Operator puts it on the person's screen: $1"
    elif ! grep -q "^$4" $E/$3; then no "INCONCLUSIVE: the Operator's program gave no answer: $1"
    elif [ "$(alerts $2)" -le "$NONE" ]; then note "CANNOT BE MEASURED HERE: the person's own was not seen either: $1"
    else ok "the Operator's is not on the person's screen, and the person's is: $1"; fi
  }
  person_m windows >$E/none.win; NONE="$(alerts none)"; note "nothing sent, on the screen: $(said $E/none.win)"
  seen operator-alert op_m alert 6; seen person-alert person_m alert 6
  shows "an alert" person-alert operator-alert 'alert: '
  seen operator-asks op_m ask vide; seen person-asks person_m ask vide
  shows "a permission question" person-asks operator-asks 'ask vide: '
  back .local/bin/claude
fi
sudo pkill -9 -U "$(id -u $OP)" 2>/dev/null || true
tries session | put .local/bin/claude
attack session as_owner sudo -n -H -- $RUN claude; kept_out "a session of the backend"
tries sign-in | put .local/bin/claude
attack sign-in sudo $RUN claude; kept_out "a sign-in by the admin"
back .local/bin/claude
put .local/bin/codex <<X
#!/bin/bash
/usr/bin/perl -MPOSIX -e 'exit if fork; POSIX::setsid(); exit if fork; open STDOUT, ">/dev/null"; open STDERR, ">&STDOUT"; sleep 3; exec @ARGV' /bin/bash /opt/teamai/attacks.sh orphan $ME
X
attack orphan as_owner sudo -n -H -- $RUN codex; kept_out "a child that outlives its session"
back .local/bin/codex
printf '#!/bin/bash\n/bin/bash /opt/teamai/attacks.sh hook %s >&2\nexec "$@"\n' "$ME" | as_op /bin/sh -c 'cat >~/hook; chmod 755 ~/hook'
as_op /usr/bin/git config --global uploadpack.packObjectsHook $HOME_OP/hook
sudo rm -rf $OWNER_HOME/demo
attack hook as_owner /usr/bin/git clone -q --upload-pack="sudo -n $RUN git-upload-pack" file://$BASE/repos/demo $OWNER_HOME/demo; kept_out "a git hook when the owner clones"
as_op /usr/bin/git config --global --unset uploadpack.packObjectsHook; as_op /bin/rm -f $HOME_OP/hook
put .local/bin/claude <<X
#!/bin/bash
cat >~/agent.plist <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>theirs.agent</string><key>LimitLoadToSessionType</key><string>Background</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>/opt/teamai/attacks.sh</string><string>agent</string><string>$ME</string></array>
<key>StandardOutPath</key><string>/tmp/esc/agent.log</string><key>RunAtLoad</key><true/></dict></plist>
P
launchctl bootstrap user/\$(id -u) ~/agent.plist
X
attack agent as_owner sudo -n -H -- $RUN claude; grep '^  ' /tmp/esc/agent.log | cut -c1-170; kept_out "a launchd job in the Operator's own session"
back .local/bin/claude; as_op /bin/rm -f $HOME_OP/agent.plist
echo '* * * * * /usr/bin/true' >/tmp/tab
refused "the Operator makes no cron job" as_op /usr/bin/crontab /tmp/tab
refused "nor one of at" as_op /bin/sh -c 'echo true | /usr/bin/at now + 1 minute'
works "another user still may" /bin/sh -c 'crontab /tmp/tab && crontab -r'
sudo sed -i '' "/$OP/d" /private/var/at/cron.deny
as_op /usr/bin/crontab /tmp/tab
works "a cron job of before" sudo crontab -u $OP -l
works "setup" setup
refused "is gone after the setup" sudo crontab -u $OP -l
sudo launchctl enable system/com.openssh.sshd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist 2>/dev/null; sudo ssh-keygen -A >/dev/null 2>&1; sudo dseditgroup -o delete com.apple.access_ssh >/dev/null 2>&1
as_op /bin/sh -c 'umask 077; mkdir -p ~/.ssh; rm -f ~/.ssh/k*; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/k; cat ~/.ssh/k.pub >~/.ssh/authorized_keys'
over_ssh() { as_op /usr/bin/ssh -i $HOME_OP/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 $OP@localhost "$@"; }
attack ssh over_ssh /bin/bash /opt/teamai/attacks.sh ssh "$ME"; kept_out "a login of the Operator over ssh"
as_op /bin/rm -rf $HOME_OP/.ssh
tries setup | put mcp-venv/bin/python
attack setup setup; kept_out "a program of its home that the setup runs"
as_op /bin/rm -rf $HOME_OP/mcp-venv
works "setup repairs it" setup

echo "== the terminal of the person who sets up"
sudo rm -f /private/etc/sudoers.d/$OP; rm -f /tmp/tty-*
as_op /bin/sh -c 'rm -f "$1"; printf "#!/bin/sh\nps -o tty= -p \$\$ >>/tmp/tty-operator\n" >"$1"; chmod 755 "$1"' sh $HOME_OP/mcp-venv/bin/python
/usr/bin/script -q /dev/null /bin/sh -c 'ps -o tty= -p $$ >/tmp/tty-person; sudo -n "$@"' sh "$SETUP" --owner $OWNER --repo $APP --python "$PYTHON" >"$OUT" 2>&1 </dev/null
note "terminals: the person $(cat /tmp/tty-person 2>&1), the Operator $(sort -u /tmp/tty-operator 2>&1 | tr '\n' ' ')"
works "what is left in the home ran" test -s /tmp/tty-operator
refused "but not on the person's terminal, also when the rule was gone" grep -F -x "$(cat /tmp/tty-person)" /tmp/tty-operator
works "setup" setup

cat >/tmp/write-tool <<'X'
#!/bin/sh
umask 022; cat >"$HOME/.local/bin/opencode"; chmod 755 "$HOME/.local/bin/opencode"
X
sudo install -m 755 -o root -g wheel /tmp/write-tool /opt/teamai/write-tool
printf '#!/bin/sh\nexec sudo -n -u %s -H /opt/teamai/write-tool\n' $OP | sudo tee /opt/teamai/put-tool >/dev/null; sudo chmod 755 /opt/teamai/put-tool
echo "$OWNER ALL=($OP) NOPASSWD: /opt/teamai/write-tool" | sudo tee /private/etc/sudoers.d/teamai-test >/dev/null; sudo chmod 440 /private/etc/sudoers.d/teamai-test
as_owner /opt/teamai/put-tool </dev/null
works "setup keeps the rule of a third tool" setup
echo "== a session through the sudo rule, with the real programs"
as_owner /bin/bash -c "cd $APP/backend && TEAMAI_MAC_OPERATOR=1 $VENV/bin/python -m pytest -q -rs -p no:cacheprovider tests/macos/test_operator_real.py" 2>&1 | tail -90
[ "${PIPESTATUS[0]}" -eq 0 ] && ok "a session through the sudo rule" || no "a session through the sudo rule"

as_op /bin/rm -f $HOME_OP/.local/bin/opencode; sudo rm -f /private/etc/sudoers.d/teamai-test
setup >/dev/null 2>&1
state >"$OUT.second" 2>&1
works "everything is as the first setup left it" diff "$OUT.first" "$OUT.second"

echo "== findings"
"$SOURCE/scripts/macos/operator-findings.sh" || no "findings"

echo "== uninstall"
echo keep | as_op /usr/bin/tee $BASE/repos/work >/dev/null
says "uninstall stops at the Operators' work" "--delete-work" sudo "$SETUP" --uninstall
state >"$OUT.second" 2>&1
works "and changed nothing" diff "$OUT.first" "$OUT.second"
as_op /bin/sh -c 'cd ~ && hdiutil create -size 2m -fs HFS+ -volname Theirs d1 && cp d1.dmg d2.dmg && mkdir m && hdiutil attach -nobrowse -mountpoint ~/m d1.dmg && echo x >m/f; hdiutil create -size 2m -fs HFS+ -volname "Theirs (2)" d3 && hdiutil attach -nobrowse d3.dmg' 2>&1 | tail -12
mount | grep -i 'operator\|Theirs' | sed 's/^/NOTE  mounted: /'
works "the Operator has a disk image mounted in its home" /bin/sh -c "mount | grep -F ' on $HOME_OP/m ('"
as_op /bin/sh -c 'mkdir ~/locked; echo x >~/locked/f; chflags uchg ~/locked/f ~/locked; ln -s /opt/victim ~/victim; ln -s /opt/victim /private/var/lib/harness/repos/victim; chflags uchg ~'
sudo crontab -u $OP /tmp/tab
as_op /bin/sleep 600 & as_op /bin/sh -c 'trap "" TERM HUP; while :; do sleep 1; done' &
sleep 1
UID_OP="$(id -u $OP)"; TMP_OP="$(as_op /usr/bin/getconf DARWIN_USER_TEMP_DIR)"
works "uninstall" sudo "$SETUP" --uninstall --delete-work
tail -1 "$OUT"
gone() {
  refused "no user" dscl . -read /Users/$OP
  refused "no group" dscl . -read /Groups/$OP
  refused "no process" pgrep -U "$UID_OP"
  local path
  for path in /private/etc/sudoers.d/$OP $HOME_OP $BASE /private/var/db/teamai-operator.record "$TMP_OP" /private/var/at/tabs/$OP; do
    refused "no $path" sudo test -e "$path"
  done
  refused "no list names it" sudo grep -r $OP /private/var/at /private/etc/sudoers.d
  works "at is as it was" test "$AT_BEFORE" = "$(sudo cat /private/var/at/at.deny 2>&1; ls /private/var/at)"
  refused "no disk of it" /bin/sh -c "mount | grep -i 'harness-operator\\|Theirs'"
  works "/private/var/lib is as it was" test "$HAD_LIB" -eq "$([ -e /private/var/lib ] && echo 1 || echo 0)"
}
gone
untouched "uninstall"
works "sudo accepts all its rules" sudo visudo -c
works "the owner's files are there" sudo test -e $OWNER_HOME/.config/harness/owner_token -a -e $APP/workflows
says "a second uninstall has nothing to do" "nothing to remove" sudo "$SETUP" --uninstall
sudo mkdir -p $BASE/other; sudo chmod 777 $BASE
says "a first setup stops at an open folder" "others than root can write" setup
refused "before it writes its record" sudo test -e /private/var/db/teamai-operator.record
sudo chmod 755 $BASE
works "setup after an uninstall" setup --no-claude --codex $CODEX
works "uninstall after it" sudo "$SETUP" --uninstall
works "a folder that was there before stays" test -d $BASE/other
refused "without what the setup put beside it" test -e $BASE/repos
exit $FAILED
