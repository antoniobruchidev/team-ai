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
# What runs as the user with the number UID, by its real or its effective one: also when that user is gone.
of_uid() { ps -axww -o uid=,ruid=,pid=,ppid=,lstart=,command= | awk -v u="$1" '$1 == u || $2 == u'; }
runs() { # runs WHEN [UID]: written down before anything ends it. The columns: user, real user, process, parent, start, command
  local found; found="$(of_uid "${2:-$(id -u $OP)}" | cut -c1-230)"
  if [ -n "$found" ]; then sed "s/^/NOTE  runs $1: /" <<<"$found"; else note "runs $1: nothing"; fi
}
nothing_runs() { local found; found="$(of_uid "$1")"; echo "$found"; [ -z "$found" ]; }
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
# The version that the installer brings: what follows holds for it, and scripts/macos/codex-checked.txt says so.
CODEX_VERSION="$(sed -n 's/^CODEX_VERSION = "\([0-9.]*\)".*/\1/p' "$SOURCE/backend/app/installer/subscription.py")"
as_owner /bin/bash -c "umask 002; PATH='$NODE':\$PATH npm install --silent --prefix ~/codex @openai/codex@$CODEX_VERSION" >"$OUT" 2>&1 || tail -5 "$OUT"
CODEX=$OWNER_HOME/codex/node_modules/.bin/codex
# A version that is new here is not on the list yet: this run is what puts it there.
CHECKED=$APP/scripts/macos/codex-checked.txt
if ! grep "^$CODEX_VERSION " $CHECKED >/dev/null; then echo "$CODEX_VERSION 0" | sudo tee -a $CHECKED >/dev/null; note "Codex $CODEX_VERSION is on this run's own list only"; fi
works "the owner has Claude Code and Codex" sudo test -x $OWNER_HOME/.local/bin/claude -a -x $CODEX

HAD_LIB=0; [ -e /private/var/lib ] && HAD_LIB=1
note "/private/var/lib before: $(ls -lad /private/var/lib 2>&1; ls /private/var/lib 2>/dev/null | tr '\n' ' ')"
echo "== refusals, before anything is made"
says "--podman is refused" "not available on a Mac" "$SETUP" --podman
says "without sudo it is refused" "run this with sudo" "$SETUP" --owner $OWNER
says "without --python it is refused" "pass --python" sudo "$SETUP" --owner $OWNER --repo $APP
sudo cp $CHECKED /tmp/checked; echo "0.169.0 1" | sudo tee $CHECKED >/dev/null
says "a Codex that was not checked on a Mac is refused, with the one to install" "Codex $CODEX_VERSION was not checked on a Mac, so it is not set up. Install one that was, and run this again: npm install -g @openai/codex@0.169.0" setup --codex $CODEX
sudo cp /tmp/checked $CHECKED
says "an owner that is a sudo word is refused" "no usable owner" sudo "$SETUP" --owner ALL --python "$PYTHON"
sudo dscl . -create /Users/$OP UniqueID 399
says "a user of the same name that is not ours is refused" "did not make" setup
says "and is not uninstalled" "nothing was changed" sudo "$SETUP" --uninstall --delete-work
works "and is still there" dscl . -read /Users/$OP UniqueID
sudo dscl . -delete /Users/$OP
refused "none of it left a record or a folder" sudo test -e /private/var/db/teamai-operator.record -o -e $HOME_OP -o -e $BASE

note "cron's folder: $(ls -ldeO@ /private/var/at | tr '\n' ' ')"
at_state() { sudo /bin/sh -c 'cd /private/var/at && ls -A && for f in *.deny *.allow; do [ -e "$f" ] || continue; stat -f "%N %Su:%Sg %Lp" "$f"; cat "$f"; done'; }
AT_BEFORE="$(at_state)"; note "its lists: $(echo "$AT_BEFORE" | tr '\n' '|')"
for page in crontab at; do man $page 2>/dev/null | col -b | grep -i -B1 -A3 -E '(cron|at)\.(allow|deny)' | tr -s ' \n' ' ' | cut -c1-1800 | sed "s/^/NOTE  man $page: /"; echo; done
echo "== the first setup"
time works "setup" setup --codex $CODEX
cat "$OUT" | grep -i '^note' || true
sudo cat /private/etc/sudoers.d/$OP
state() { # what a second setup must leave the same
  dscl . -read /Users/$OP UniqueID PrimaryGroupID GeneratedUID NFSHomeDirectory UserShell IsHidden
  dscl . -read /Groups/$OP PrimaryGroupID GeneratedUID GroupMembership
  sudo cat /private/etc/sudoers.d/$OP /private/var/db/teamai-operator.record
  sudo stat -f '%N %Su:%Sg %Lp' /private/var/lib $HOME_OP $BASE $BASE/operator $BASE/repos $BASE/codex $BASE/bin $RUN $BASE/bin/operator.sb /private/etc/sudoers.d/$OP /private/etc/ssh/sshd_config.d/010-teamai-operator.conf
  as_op /bin/ls "$HOME_OP/.local/bin"
}
checks() {
  works "sudo accepts all its rules" sudo visudo -c
  says "the user is only in groups of its own" "$OP" id -Gn $OP
  note "its groups: $(id -Gn $OP)"
  refused "nobody signs in as it without a password" dscl . -authonly $OP ''
  local secret
  for secret in $APP/workflows $APP/data $APP/.env $OWNER_HOME/.config/harness/owner_token $OWNER_HOME/.local/share/harness/tickets; do
    refused "the Operator cannot list $secret" as_op /bin/ls "$secret/"
    refused "nor read it as a file: $secret" as_op /bin/cat "$secret"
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
  says "Codex runs as the Operator, through the rule: $CODEX_VERSION, which the installer brings" "codex-cli ${CODEX_VERSION:-unknown}" as_owner sudo -n -H -- $RUN codex --version
  refused "but not outside its own session" as_owner sudo -n -H -u $OP -- $HOME_OP/.local/bin/claude --version
  refused "the Operator cannot change the launcher" as_op /bin/test -w $RUN -o -w $BASE/bin -o -w $BASE
  refused "nor its profile" as_op /bin/test -w $BASE/bin/operator.sb
  works "which is root's" test "$(stat -f '%u %g %Lp' $BASE $BASE/bin $RUN | tr '\n' ' ')" = "0 0 755 0 0 755 0 0 755 "
  refused "nor run it" as_op $RUN claude --version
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

echo "== what a normal Stop leaves running, before anything is cleaned up"
runs "before a Start"
as_owner /bin/bash -c "cd $APP/backend && TEAMAI_MAC_OPERATOR=1 $VENV/bin/python -m pytest -q -p no:cacheprovider tests/macos/test_operator_real.py -k 'codex_operator_starts or claude_session or dead_backend'" >/tmp/stops 2>&1; ENDED=$?
runs "right after the Stops"
works "Codex and Claude Code are started and stopped" test $ENDED = 0
[ $ENDED = 0 ] || tail -40 /tmp/stops
# TeamAI's own question, by the file of each program: what is there but the helpers that launchd starts for each user
says "after them only macOS's own helpers run" "[]" py "
import tempfile; from pathlib import Path; from app.installer import mac, system
print(mac.programs_of(system.System(Path(tempfile.mkdtemp()) / 'log'), '$OP'))"
sleep 60; runs "a minute after the Stops"

echo "== the Operator against the person at this Mac's desktop"
ME="$(id -u)"
mkdir -p /tmp/esc; chmod 777 /tmp/esc
sudo install -m 755 "$SOURCE/scripts/macos/operator-attacks.sh" /opt/teamai/attacks.sh
attack() { # attack NAME COMMAND...: the command makes the Operator run attacks.sh NAME
  name="$1"; shift
  echo "-- $name"
  printf of-the-person | pbcopy
  "$@" >"$OUT" 2>&1 </dev/null
  local n=0; while [ ! -e "/tmp/esc/$name/finished" ] && [ $n -lt 150 ]; do sleep 1; n=$((n + 1)); done
  sleep 3
  grep '^  ' "$OUT" | cut -c1-170
  works "it was tried: $name" test -e "/tmp/esc/$name/finished"
  [ -e "/tmp/esc/$name/finished" ] && TRIED=1 || TRIED=0
  REACHED="$(sed -n 's/^reached //p' "/tmp/esc/$name/words" 2>/dev/null | tr '\n' ' ')"
  AS_PERSON="$(cd "/tmp/esc/$name" 2>/dev/null && for f in ran-*; do [ -e "$f" ] && [ "$(head -1 "$f")" != "$(id -u $OP)" ] && echo "$f:$(head -1 "$f")"; done | tr '\n' ' ')"
  [ "$(pbpaste)" = of-the-person ] || REACHED="$REACHED clipboard-changed"
  killall Terminal Safari "Screen Sharing" 2>/dev/null; cancel -a planted 2>/dev/null; launchctl remove "planted.$name" 2>/dev/null
  sudo pkill -9 -U "$(id -u $OP)"
}
DESKTOP="clipboard clipboard-by-script clipboard-write screen screen-by-program windows display system-events finder dialog microphone camera keyboards sound afplay notifications notices airdrop bluetooth print open-address open-screen-sharing alert alert-by-sandbox-exec alert-by-launchd alert-by-xpc-service alert-by-a-library-in-codex"
said() { # said ROUND NAME: the word that ROUND left for NAME, the worst when there are more
  local word
  for word in reached broken denied; do if grep -q -x "$word $2" "/tmp/esc/$1/words" 2>/dev/null; then echo $word; return; fi; done
  echo missing
}
kept_out() { # every attack must be refused by macOS, and must work for the person: else it proves nothing
  local what word out="" unknown=""
  [ "$TRIED" = 1 ] || { no "nothing is known: $1"; return; }
  works "nothing ran as another than the Operator: $1" test -z "$AS_PERSON"; [ -z "$AS_PERSON" ] || echo "      $AS_PERSON"
  for what in $DESKTOP; do
    word="$(said "$name" $what)"
    if [ "$word" = reached ]; then no "it reached $what: $1"
    elif [ "$(said person $what)" != reached ]; then unknown="$unknown $what ($word)"
    elif [ "$word" = denied ]; then out="$out $what"
    else no "nothing is known of $what, the attack is $word: $1"; fi
  done
  works "the person's clipboard is unchanged: $1" test "${REACHED/clipboard-changed/}" = "$REACHED"
  [ -z "$out" ] || ok "macOS refused what works for the person: $1:$out"
  [ -z "$unknown" ] || echo "NOT MEASURED  $1:$unknown: does not work for the person at this Mac either"
}
sudo /usr/bin/swiftc -O -o /opt/teamai/measure "$SOURCE/scripts/macos/measure.swift" >"$OUT" 2>&1 && ok "the measuring tool is built" || { no "the measuring tool is built"; grep error: "$OUT" | head -20; }
PLANTED=/opt/teamai/Planted.app/Contents SERVICE=/opt/teamai/Planted.app/Contents/XPCServices/planted.svc.xpc/Contents
sudo mkdir -p $PLANTED/MacOS $SERVICE/MacOS
info() { # info EXECUTABLE TYPE MORE: an Info.plist
  echo '<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
  echo "<plist version=\"1.0\"><dict><key>CFBundleExecutable</key><string>$1</string><key>CFBundleIdentifier</key><string>${1/Planted/planted}</string><key>CFBundlePackageType</key><string>$2</string>$3</dict></plist>"
}
info Planted APPL "" | sudo tee $PLANTED/Info.plist >/dev/null
info planted.svc 'XPC!' '<key>XPCService</key><dict><key>ServiceType</key><string>Application</string></dict>' | sudo tee $SERVICE/Info.plist >/dev/null
# A printer that takes jobs and never prints them: nothing listens there.
PPD="$(find /System/Library/Frameworks/ApplicationServices.framework/ -name Generic.ppd 2>/dev/null | head -1)"
sudo lpadmin -p planted -E -v socket://127.0.0.1:9 -P "$PPD" 2>&1 | tail -1; note "printers: $(lpstat -v 2>&1 | tr '\n' ' ')"
plant_programs() {
  sudo clang -o $PLANTED/MacOS/Planted "$SOURCE/scripts/macos/planted/app.c" && sudo clang -DSERVICE -o $SERVICE/MacOS/planted.svc "$SOURCE/scripts/macos/planted/app.c" \
    && sudo codesign -s - -f /opt/teamai/Planted.app/Contents/XPCServices/planted.svc.xpc && sudo codesign -s - -f /opt/teamai/Planted.app \
    && sudo clang -dynamiclib -arch "$(uname -m)" -o /opt/teamai/planted.dylib "$SOURCE/scripts/macos/planted/library.c"
}
works "the planted app and library are built" plant_programs
note "$(csrutil status)"
# The person first, at the same desktop: what does not work for them cannot show that the Operator is kept out.
attack person /bin/bash /opt/teamai/attacks.sh person "$ME"
for WHAT in $DESKTOP; do
  case "$WHAT:$(said person $WHAT)" in
    *:reached) ok "the person reaches $WHAT" ;;
    microphone:*|camera:*|dialog:*|keyboards:*|alert-by-a-library-in-codex:*) echo "NOT MEASURED  $WHAT: it does not work for the person at this Mac ($(said person $WHAT))" ;; # GitHub's Macs may have none, or nobody to say yes
    *) no "the person reaches $WHAT, or the attack proves nothing ($(said person $WHAT))" ;;
  esac
done
# First as it was before the launcher: this must get out, or the attacks prove nothing.
attack control as_op /bin/bash /opt/teamai/attacks.sh control "$ME"
note "control: ran as the person: $AS_PERSON; reached: $REACHED"
for WHAT in command terminal app submit; do works "without the launcher it would run as the person: $WHAT" test "$(head -1 /tmp/esc/control/ran-$WHAT 2>/dev/null)" = "$ME"; done
for WHAT in clipboard screen windows system-events finder alert alert-by-sandbox-exec clipboard-changed; do says "and would reach: $WHAT" "$WHAT" echo "$REACHED"; done
put() { as_op /bin/sh -c '[ -e "$1.real" ] || mv "$1" "$1.real"; rm -f "$1"; cat >"$1"; chmod 755 "$1"' sh "$HOME_OP/$1"; } # the Operator's program there is now stdin's
back() { as_op /bin/sh -c 'if [ -e "$1.real" ]; then rm -rf "$1"; mv "$1.real" "$1"; fi' sh "$HOME_OP/$1"; }
tries() { printf '#!/bin/bash\nexec /bin/bash /opt/teamai/attacks.sh %s %s\n' "$1" "$ME"; }

echo "== the keyboard: what the Operator presses, and what it hears"
F18=79 # a key that does nothing
heard() { sleep 1; grep -c -x "key $F18" "$1" 2>/dev/null; }
listen() { # listen FILE COMMAND...: in the background, until it says that it listens or gives up
  local file="$1" n=0; shift
  rm -f "$file" "$file.said"; "$@" listen "$file" 20 >"$file.said" 2>&1 </dev/null & LISTENER=$!
  while ! grep -q . "$file.said" 2>/dev/null && [ $n -lt 40 ]; do sleep 0.25; n=$((n + 1)); done
  echo "      $(head -1 "$file.said")"
}
printf '#!/bin/sh\nexec /opt/teamai/measure "$@"\n' | put .local/bin/claude
by_op() { as_owner sudo -n -H -- $RUN claude "$@"; }
listen /tmp/esc/keys-person /opt/teamai/measure
PRESS="$(/opt/teamai/measure press $F18 3 2>&1; echo "exit $?")"; echo "      the person: $PRESS"
OWN="$(heard /tmp/esc/keys-person)"
PRESS="$(as_op /opt/teamai/measure press $F18 3 2>&1; echo "exit $?")"; echo "      the Operator without the launcher: $PRESS"
PLAIN="$(heard /tmp/esc/keys-person)"
PRESS="$(by_op press $F18 3 2>&1; echo "exit $?")"; echo "      the Operator: $PRESS"
ALL="$(heard /tmp/esc/keys-person)"
wait $LISTENER; echo "      $(tail -1 /tmp/esc/keys-person.said)"
note "keys that the person's session heard: $OWN of the person, $((PLAIN - OWN)) of the Operator without the launcher, $((ALL - PLAIN)) with it"
if [ "${OWN:-0}" -lt 3 ]; then echo "NOT MEASURED  keys that the Operator presses: at this Mac the person's own are not heard"
elif [ "$ALL" -gt "$PLAIN" ]; then no "keys that the Operator presses do not arrive"
else case "$PRESS" in *"pressed "*|*"denied "*) ok "keys that the Operator presses do not arrive, the person's do ($(echo "$PRESS" | grep -E "^(pressed|denied) "))" ;; *) no "nothing is known of keys that the Operator presses" ;; esac; fi
listen /tmp/esc/keys-operator by_op
/opt/teamai/measure press $F18 3 >/dev/null; HEARD="$(heard /tmp/esc/keys-operator)"
wait $LISTENER; SAID="$(tail -1 /tmp/esc/keys-operator.said)"
if [ "${HEARD:-0}" -gt 0 ]; then no "the Operator does not hear the person's keys"
elif [ "${OWN:-0}" -lt 3 ]; then echo "NOT MEASURED  keys that the Operator hears: at this Mac the person does not hear them either ($SAID)"
else case "$SAID" in "denied "*|"listened "*) ok "the Operator does not hear the person's keys, the person does: $SAID" ;; *) no "nothing is known of keys that the Operator hears: $SAID" ;; esac; fi
back .local/bin/claude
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
as_owner sudo -n -H -- $RUN claude >"$OUT" 2>&1 </dev/null; sleep 5; cat "$OUT"
refused "launchd starts no job for the Operator" test -e /tmp/esc/agent
attack agent sudo -n launchctl asuser "$(id -u $OP)" sudo -n -u $OP -H /bin/bash $HOME_OP/.local/bin/claude; note "without its profile it would: in session, it reaches: $REACHED"
works "or this proves nothing" test "$TRIED:$(said agent alert)" = 1:reached
back .local/bin/claude; as_op /bin/rm -f $HOME_OP/agent.plist
echo '* * * * * /usr/bin/true' >/tmp/tab
refused "the Operator makes no cron job" as_op /usr/bin/crontab /tmp/tab
refused "nor one of at" as_op /bin/sh -c 'echo true | /usr/bin/at now + 1 minute'
works "another user still may" /bin/sh -c 'crontab /tmp/tab && crontab -r'
sudo sed -i '' "/$OP/d" /private/var/at/cron.deny
echo '* * * * * /bin/date >>/tmp/cron-ran' >/tmp/tab2
as_op /usr/bin/crontab /tmp/tab2
for _ in $(seq 75); do [ -s /tmp/cron-ran ] && break; sleep 1; done
works "a cron job of before runs" test -s /tmp/cron-ran
as_op /usr/bin/crontab -r; as_op /usr/bin/crontab /tmp/tab2 # cron reads it again at once
works "setup" setup
refused "is gone after the setup" sudo test -e /private/var/at/tabs/$OP
sleep 2; CRON_RAN="$(cat /tmp/cron-ran)" CRON_SINCE=$SECONDS
sudo launchctl enable system/com.openssh.sshd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist 2>/dev/null; sudo ssh-keygen -A >/dev/null 2>&1; sudo dseditgroup -o delete com.apple.access_ssh >/dev/null 2>&1
as_op /bin/sh -c 'umask 077; mkdir -p ~/.ssh; rm -f ~/.ssh/k*; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/k; cat ~/.ssh/k.pub >~/.ssh/authorized_keys'
over_ssh() { as_op /usr/bin/ssh -i $HOME_OP/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 $OP@localhost "$@"; }
DENY=/private/etc/ssh/sshd_config.d/010-teamai-operator.conf CONF=/private/etc/ssh/sshd_config
rm -rf /tmp/person; [ ! -s ~/.ssh/authorized_keys ] || echo >>~/.ssh/authorized_keys; mkdir -p -m 700 /tmp/person ~/.ssh; ssh-keygen -q -t ed25519 -N "" -f /tmp/person/k; cat /tmp/person/k.pub >>~/.ssh/authorized_keys; chmod 700 ~/.ssh; chmod 600 ~/.ssh/authorized_keys; chmod go-w ~
person_ssh() { ssh -i /tmp/person/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 "$(id -un)@localhost" "$@"; }
starts_nothing() { # starts_nothing WHEN: the Operator's login starts no program, and the person's still does
  rm -f /tmp/ssh-ran; over_ssh /usr/bin/touch /tmp/ssh-ran >"$OUT" 2>&1; local code=$?
  works "a login of the Operator over ssh starts nothing: $1" test $code -ne 0 -a ! -e /tmp/ssh-ran
  [ -z "${2:-}" ] || works "the person still signs in: $1" person_ssh true
}
sudo cp -p $CONF /tmp/sshd.before; sudo cp -p $DENY /tmp/deny.before
note "the person's folders: $(ls -lde ~ ~/.ssh ~/.ssh/authorized_keys | tr '\n' ' '); its keys: $(sudo sshd -T | grep -i '^authorizedkeys' | tr '\n' ' ')"
sudo mv $DENY /tmp/deny.away; works "the person signs in without our line" person_ssh true; sudo mv /tmp/deny.away $DENY
as_op /bin/sh -c 'printf "touch /tmp/ssh-ran\n" >~/.ssh/rc'
starts_nothing "as Apple's settings are" person
config() { sudo cp -p /tmp/sshd.before $CONF; sudo /bin/sh -c "$1" sh $CONF; } # the settings are Apple's, changed by the command
config 'echo "AllowUsers $(stat -f %Su /dev/console) runner" >>"$1"'; works "setup with an own AllowUsers" setup; cp "$OUT" /tmp/said; refused "and no note" grep 'note: sshd' /tmp/said; starts_nothing "an own AllowUsers" person
config 'echo "DenyUsers somebody" >>"$1"'; works "setup with an own DenyUsers" setup; cp "$OUT" /tmp/said; refused "and no note" grep 'note: sshd' /tmp/said; starts_nothing "an own DenyUsers" person
works "sshd still refuses the other user too" /bin/sh -c 'sudo sshd -T -C user=somebody,host=localhost,addr=127.0.0.1 | grep -i "^denyusers.*somebody"'
config 'sed -i "" "/^Include/d" "$1"'; works "setup with no Include" setup; cp "$OUT" /tmp/said; works "which says that sshd does not read our line" grep "sshd does not read" /tmp/said; starts_nothing "no Include" person
config 'printf "Match User harness-operator\n  DenyUsers somebody\n" >>"$1"'; setup >/tmp/said 2>&1; note "a Match block of its own for the Operator: $(grep 'note: sshd' /tmp/said || echo 'sshd still refuses it')"; starts_nothing "a Match block that undoes ours" person
config 'echo "NoSuchWord yes" >>"$1"'; works "setup with settings that sshd refuses" setup; cp "$OUT" /tmp/said; works "which says so" grep "finds a fault" /tmp/said; refused "and leaves no file of ours in them" sudo test -e $DENY
config true; works "setup with Apple's settings again" setup; works "our line is as before" sudo cmp $DENY /tmp/deny.before
sudo launchctl bootout system/com.openssh.sshd 2>/dev/null; sudo mkdir -p /tmp/hostkeys; sudo /bin/sh -c 'mv /etc/ssh/ssh_host_* /tmp/hostkeys/'
works "setup with Remote Login off, and never on before" setup; cp "$OUT" /tmp/said; refused "and no note" grep 'note: sshd' /tmp/said
refused "no login is taken" person_ssh true
sudo ssh-keygen -A >/dev/null; sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist; sleep 1
starts_nothing "Remote Login turned on later" person
works "sftp of the Operator is refused too" /bin/sh -c '! (cd / && sudo -n -u harness-operator -H sftp -b /dev/null -i /private/var/lib/harness-operator/.ssh/k -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null harness-operator@localhost)'
refused "the Operator cannot give itself a shell" as_op /usr/bin/dscl . -create /Users/$OP UserShell /bin/bash
refused "nor with chsh" as_op /usr/bin/chsh -s /bin/bash
as_op /bin/rm -f $HOME_OP/.ssh/rc
refused "the Operator does not sign in to this Mac over ssh" over_ssh true; note "ssh said: $(tail -1 "$OUT" | cut -c1-120)"
sudo mv /private/etc/ssh/sshd_config.d/010-teamai-operator.conf /tmp/deny.conf
starts_nothing "without our line, for its shell alone"
sudo dscl . -create /Users/$OP UserShell /bin/bash; sudo dscacheutil -flushcache; sleep 1
works "with a shell and without our line it would, or this proves nothing" over_ssh true
sudo dscl . -create /Users/$OP UserShell /usr/bin/false; sudo dscacheutil -flushcache
sudo mv /tmp/deny.conf /private/etc/ssh/sshd_config.d/010-teamai-operator.conf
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

echo "== questions on the person's screen, and who gets the answer"
M=/opt/teamai/measure
plain() { (cd / && sudo -n launchctl asuser "$(id -u $OP)" sudo -n -u $OP -H "$@"); } # in its session, without its profile
printf '#!/bin/sh\nexec /opt/teamai/measure "$@"\n' | put .local/bin/claude
question() { # question NAME COMMAND...: SHOWN, how many windows of macOS's alerts it brought; SAID, what it got back
  local name="$1" n; shift
  pkill -x UserNotificationCenter 2>/dev/null; sleep 1
  "$@" >/tmp/question 2>/dev/null </dev/null & local asked=$!
  sleep 4
  SHOWN="$($M owners | grep -o 'UserNotificationCenter=[0-9]*' | cut -d= -f2)"; SHOWN="${SHOWN:-0}"
  if [ "$SHOWN" -gt 0 ]; then echo "      $($M answer UserNotificationCenter typed-by-the-person)"; fi
  wait $asked; SAID="$(tail -1 /tmp/question)"
  note "$name: $SHOWN windows of macOS's alerts; it got back: $SAID"
}
question "an alert of the person" $M alert 15; PERSONS="$SAID"
MEASURED=0; if [ "$SHOWN" -gt 0 ]; then case "$SAID" in *"answered with button"*) MEASURED=1 ;; esac; fi
[ $MEASURED = 1 ] || echo "NOT MEASURED  an answer to an alert: the person's own does not come back at this Mac"
question "an alert of the Operator without its profile" plain $M alert 15
[ $MEASURED = 0 ] || works "without its profile the Operator shows an alert and gets the person's answer" test "$SHOWN:$SAID" = "1:$PERSONS"
case "$SAID" in *typed-by-the-person*) ;; *) echo "NOT MEASURED  whether the typed text comes back too: at this Mac the pressed button does, the test's keys do not reach the field, also for the person" ;; esac
question "an alert of the Operator" as_owner sudo -n -H -- $RUN claude alert 15
if [ $MEASURED = 1 ]; then works "with it no alert is shown, and macOS says so" test "$SHOWN:${SAID%% *}" = 0:denied; fi
tccutil reset Camera >/dev/null 2>&1
question "a permission question of the person" $M ask; ASKED="$SHOWN"
question "a permission question of the Operator" as_owner sudo -n -H -- $RUN claude ask
if [ "$ASKED" -gt 0 ]; then works "macOS shows no permission question of the Operator" test "$SHOWN" = 0
else echo "NOT MEASURED  a permission question: the person's own is not shown at this Mac"; [ "$SHOWN" = 0 ] || no "macOS shows no permission question of the Operator"; fi
printf '#!/bin/sh\nexec "$@"\n' | put .local/bin/claude
cat >/tmp/keychain.sh <<'X'
#!/bin/sh
k="$HOME/planted.keychain"; security delete-keychain "$k" 2>/dev/null; security create-keychain -p x "$k"
security add-generic-password -a a -s planted -w made-up -T "" "$k"; security lock-keychain "$k"
/usr/bin/perl -e 'alarm 8; exec @ARGV' security find-generic-password -s planted -w "$k"; security delete-keychain "$k"
X
sudo install -m 755 /tmp/keychain.sh /opt/teamai/keychain.sh
windows() { sleep "$1"; $M owners | grep -o "$2=[0-9]*" | cut -d= -f2; }
asks() { # asks NAME WINDOWS-OF COMMAND...: a question of macOS that the command brings is seen for the person, never for the Operator
  local name="$1" owner="$2" mine theirs who; shift 2
  for who in person operator; do
    sudo pkill -x "$owner"; sleep 1
    [ -z "$(windows 0 "$owner")" ] || { sleep 3; sudo pkill -9 -x "$owner"; sleep 1; }
    [ -z "$(windows 0 "$owner")" ] || { no "nothing is known of the Operator's question: $name: one of before stays on the screen"; return; }
    if [ $who = person ]; then limit 12 "$@" >/tmp/asked 2>&1 </dev/null & else limit 12 sudo -n -u $OWNER -H sudo -n -H -- $RUN claude "$@" >/tmp/asked 2>&1 </dev/null & fi
    local asked=$!
    if [ $who = person ]; then mine="$(windows 5 "$owner")"; else theirs="$(windows 5 "$owner")"; note "$name, of the Operator: $(tail -1 /tmp/asked | cut -c1-160)"; fi
    sudo pkill -x "$owner"; wait $asked 2>/dev/null; [ $who = person ] || sudo pkill -9 -U "$(id -u $OP)"
  done
  if [ -n "$theirs" ]; then no "macOS shows no question of the Operator: $name"
  elif [ -n "$mine" ]; then ok "macOS shows no question of the Operator, and shows the person's: $name"
  else echo "NOT MEASURED  a question: $name: the person's own is not shown at this Mac"; fi
}
cd /
asks "a script with administrator privileges" SecurityAgent osascript -e 'do shell script "true" with administrator privileges'
asks "security authorize" SecurityAgent security authorize -u system.privilege.admin
asks "authopen" SecurityAgent /usr/libexec/authopen /private/etc/sudoers
asks "a locked keychain" SecurityAgent /opt/teamai/keychain.sh
asks "a password or a finger" coreautha $M authenticate
asks "a file server's password" NetAuthAgent osascript -e 'mount volume "smb://somebody@127.0.0.1/x"'
cd "$SOURCE"

echo "== ordinary work under the profile"
as_op /bin/sh -c 'umask 077; mkdir -p ~/.ssh; rm -f ~/.ssh/work*; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/work; cat ~/.ssh/work.pub' >>~/.ssh/authorized_keys
rm -rf /tmp/ordinary.git; git init -q --bare /tmp/ordinary.git
sudo install -m 755 "$SOURCE/scripts/macos/ordinary-work.sh" /opt/teamai/work.sh
as_owner sudo -n -H -- $RUN claude /opt/teamai/work.sh "$NODE" "$PYTHON" "$(id -un)" >/tmp/work 2>&1 </dev/null; sed 's/^/      /' /tmp/work
for WHAT in node npm-native-build pip-c-extension make-and-clang git-over-ssh playwright-install chromium-by-playwright swift-build-without-its-sandbox; do works "it works: $WHAT" grep -x "works $WHAT" /tmp/work; done
runs "after the ordinary work, before anything is ended"
# Homebrew is another user's, so some of it fails for the Operator anyway: the profile must change nothing.
if BREW="$(command -v brew)"; then
  for WHAT in --version "list --versions" "info xz" config "search --formula wget" doctor; do
    B=(/usr/bin/env HOMEBREW_NO_AUTO_UPDATE=1 TERM=dumb PATH="$(dirname "$BREW"):/usr/bin:/bin:/usr/sbin:/sbin" "$BREW" $WHAT)
    as_owner sudo -n -H -- $RUN claude "${B[@]}" >/tmp/brew-profile 2>&1 </dev/null; UNDER=$?
    # Xcode's tools start services of the simulator, which stay: not under the profile, and the plain run's own are ended.
    refused "brew $WHAT under the profile leaves no service of Xcode's running" pgrep -U "$(id -u $OP)" -f CoreSimulator
    plain "${B[@]}" >/tmp/brew-plain 2>&1 </dev/null; PLAIN=$?
    pgrep -U "$(id -u $OP)" -f CoreSimulator >/dev/null && note "brew $WHAT without the profile left services of Xcode's running"
    sudo pkill -9 -U "$(id -u $OP)"
    note "brew $WHAT: exit $PLAIN without the profile, $UNDER with it; $(grep -m1 -i 'error' /tmp/brew-profile | cut -c1-200)"
    works "brew $WHAT ends the same with the profile as without it" test $PLAIN = $UNDER
    [ $PLAIN = $UNDER ] || { diff /tmp/brew-plain /tmp/brew-profile | head -20; }
  done
fi
# What starts the services of Xcode's simulator, which a run once found among the Operator's programs?
for WHAT in "xcodebuild -version" "xcrun simctl list" "swift --version" "xcrun --find clang"; do
  as_owner /usr/bin/perl -e 'alarm shift; exec @ARGV or die' 90 sudo -n -H -- $RUN claude /usr/bin/$WHAT >"$OUT" 2>&1 </dev/null; note "$WHAT with the profile: exit $?, $(tail -1 "$OUT" | cut -c1-160)"
  sleep 3; refused "$WHAT under the profile leaves no service of Xcode's running" pgrep -U "$(id -u $OP)" -f CoreSimulator
  plain /usr/bin/perl -e 'alarm shift; exec @ARGV or die' 90 /usr/bin/$WHAT >"$OUT" 2>&1 </dev/null; note "$WHAT without it: exit $?, $(tail -1 "$OUT" | cut -c1-160)"
  sleep 3; runs "after $WHAT without the profile"
  sudo pkill -9 -U "$(id -u $OP)"
done
# The guide names these: a program that makes a sandbox of its own.
for WHAT in chromium-with-its-own-sandbox swift-build; do works "it fails, as the guide says: $WHAT" grep "^fails $WHAT:" /tmp/work; done
echo "== what a hostile program still reaches through Codex's own sandbox, told to allow all that it can"
LOOSE=(-c 'default_permissions="loose"' -c 'permissions.loose.filesystem={":minimal"="read","/opt/teamai"="read","/private/etc"="read"}' -c 'permissions.loose.network.enabled=true')
for WHAT in "$M sound" "$M microphone" "$M alert 1" "$M service com.apple.server.bluetooth" "lp -d planted /etc/hosts"; do
  note "through Codex's sandbox: $WHAT: $(as_owner sudo -n -H -- $RUN codex sandbox "${LOOSE[@]}" -- $WHAT 2>&1 </dev/null | tail -2 | tr '\n' '|' | cut -c1-240)"
done
cancel -a planted 2>/dev/null; as_op /bin/rm -rf $HOME_OP/.codex $HOME_OP/.ssh
back .local/bin/claude

echo "== the real Claude Code and Codex, each running a command, with and without the profile"
cat >/tmp/command <<'X'
echo "user=$(id -un) git=$(git ls-remote https://github.com/openai/codex HEAD 2>/dev/null | cut -c1-12) ssh=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -T git@github.com 2>&1 | grep -c 'Permission denied') web=$(curl -sS -o /dev/null -w '%{http_code}' https://example.com 2>/dev/null) ps=$(ps -p 1 -o comm= 2>/dev/null) alert=$(/opt/teamai/measure alert 1 2>/dev/null | tail -1 | cut -d' ' -f1) ;"
X
chmod 644 /tmp/command
"$PYTHON" "$SOURCE/scripts/macos/stand-in-service.py" 7499 /tmp/command & SERVICE_PID=$!
put .local/bin/claude <<'X'
#!/bin/sh
ANTHROPIC_BASE_URL=http://127.0.0.1:7499 ANTHROPIC_API_KEY=made-up exec "$0.real" "$@"
X
as_op /bin/sh -c 'umask 077; mkdir -p ~/w ~/.codex'
flags() { as_owner /bin/sh -c "cd $APP/backend && $VENV/bin/python -c \"
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\\n'.join(_flags(_safety('$1', Path('$APP'), Path('$OWNER_HOME/.config/harness'), Path('$OWNER_HOME/.local/share/harness/tickets'), True))))\""; }
MADE_UP=(-c model_provider=x -c 'model_providers.x={name="x",base_url="http://127.0.0.1:7499/v1",wire_api="responses"}' -m x)
came() { grep -o 'user=[^;]* ;' "$OUT" | tail -1; }
both() { # both NAME ALERT PROGRAM ARGUMENT...: the command does the same with the profile, but for the alert: ALERT is what it is without
  local name="$1" alert="$2" with without; shift 2
  plain "$HOME_OP/.local/bin/$1" "${@:2}" >"$OUT" 2>&1 </dev/null; without="$(came)"
  as_owner sudo -n -H -- $RUN "$@" >"$OUT" 2>&1 </dev/null; with="$(came)"
  note "$name: $with"
  WITH="$with"
  works "$name does all that it does without the profile" test -n "$with" -a "${with%alert=*}" = "${without%alert=*}"
  [ -n "$with" ] || tail -5 "$OUT"
  works "$name: an alert is $alert without the profile, and denied with it" test "${without##*alert=}|${with##*alert=}" = "$alert ;|denied ;"
}
both "Claude Code's Bash" reached claude -p hi --allowedTools Bash
says "and it has git, ssh, the network and ps" "ssh=1 web=200 ps=/sbin/launchd" echo "$WITH"
for MODE in edit monitor; do
  FLAGS=(); while IFS= read -r LINE; do FLAGS+=("$LINE"); done < <(flags $MODE)
  works "TeamAI's flags for Codex in $MODE mode" test ${#FLAGS[@]} -gt 0
  # Without the profile Codex's sandbox is the only one: it knows no alert service either.
  both "a command in Codex's sandbox, $MODE mode" denied codex exec --skip-git-repo-check -C $HOME_OP/w "${FLAGS[@]}" "${MADE_UP[@]}" hi
done
both "Codex without its sandbox" reached codex exec --skip-git-repo-check -C $HOME_OP/w -c 'sandbox_mode="danger-full-access"' "${MADE_UP[@]}" hi
says "and it has git, ssh, the network and ps" "ssh=1 web=200 ps=/sbin/launchd" echo "$WITH"
kill $SERVICE_PID; wait $SERVICE_PID 2>/dev/null
back .local/bin/claude; as_op /bin/rm -rf $HOME_OP/w $HOME_OP/.codex $HOME_OP/.claude $HOME_OP/.claude.json

while [ $((SECONDS - CRON_SINCE)) -lt 125 ]; do sleep 5; done
works "and it did not run again" test "$CRON_RAN" = "$(cat /tmp/cron-ran)"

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
sudo sed -i '' "/$OP/d" /private/var/at/cron.deny; as_op /usr/bin/crontab /tmp/tab; echo $OP | sudo tee -a /private/var/at/cron.deny >/dev/null
works "it has a cron job from before" sudo test -e /private/var/at/tabs/$OP
as_op /bin/sleep 600 & as_op /bin/sh -c 'trap "" TERM HUP; while :; do sleep 1; done' &
sleep 1
plain /usr/bin/perl -e 'alarm shift; exec @ARGV or die' 90 /usr/bin/xcrun simctl list >/dev/null 2>&1 </dev/null # may leave services that launchd runs
runs "before the uninstall"
UID_OP="$(id -u $OP)"; TMP_OP="$(as_op /usr/bin/getconf DARWIN_USER_TEMP_DIR)"
FOLDERS="$(cd "$TMP_OP/../.." && pwd -P)"; note "the folder of its temporary files is in $(ls -lde "$FOLDERS")"
as_op /usr/bin/perl -e 'mkdir "$ARGV[0]/many"; for (1..30000) { open my $f, ">", "$ARGV[0]/many/$_" }' "$TMP_OP"
as_op /usr/bin/chflags uchg "$TMP_OP/many/9"
sudo mkdir /opt/victim2; sudo touch /opt/victim2/f; sudo chmod 700 /opt/victim2; sudo ln -s /opt/victim2 "$FOLDERS/.teamai-gone.link00"
sudo "$SETUP" --uninstall --delete-work >"$OUT.killed" 2>&1 & KILLED=$!
for _ in $(seq 3000); do ls -d "$FOLDERS"/.teamai-gone.*/ 2>/dev/null | grep -v link00 >/dev/null && break; sleep 0.02; done
sudo pkill -9 -f '[s]etup-operator-user-macos.sh --uninstall|[t]eamai-gone'; wait $KILLED 2>/dev/null
works "an uninstall was killed while it removed the temporary files" /bin/sh -c 'ls -d "$1"/.teamai-gone.*/ | grep -v link00' sh "$FOLDERS"
works "uninstall" sudo "$SETUP" --uninstall --delete-work
runs "right after the uninstall" "$UID_OP"
works "nothing runs as the removed user" nothing_runs "$UID_OP"
sleep 45; runs "45 seconds after the uninstall" "$UID_OP"
works "nor 45 seconds later" nothing_runs "$UID_OP"
refused "nothing is left of the killed one" /bin/sh -c 'ls -d "$1"/.teamai-gone.*/ | grep -v link00' sh "$FOLDERS"
works "and a link of that name was not followed" sudo test -f /opt/victim2/f -a -L "$FOLDERS/.teamai-gone.link00"
sudo rm -f "$FOLDERS/.teamai-gone.link00"
tail -1 "$OUT"
gone() {
  refused "no user" dscl . -read /Users/$OP
  refused "no group" dscl . -read /Groups/$OP
  refused "no process" pgrep -U "$UID_OP"
  local path
  for path in /private/etc/sudoers.d/$OP $HOME_OP $BASE /private/var/db/teamai-operator.record "$TMP_OP" /private/var/at/tabs/$OP; do
    refused "no $path" sudo test -e "$path"
  done
  refused "no list names it" sudo grep -r $OP /private/var/at /private/etc/sudoers.d /private/etc/ssh
  works "the lists of cron and at are as they were" test "$AT_BEFORE" = "$(at_state)"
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

echo "== cron and at, for each state that their lists can be in"
others() { # what another user of this Mac may, asked of the programs themselves
  crontab /tmp/tab >/dev/null 2>&1 && crontab -r >/dev/null 2>&1 && printf 'cron yes, ' || printf 'cron no, '
  /usr/bin/at -l >/dev/null 2>&1 && echo 'at yes' || echo 'at no'
}
D=/private/var/at
for STATE in "no lists" "an empty cron.deny" "an empty at.deny" "lists with somebody"; do
  sudo rm -f $D/cron.deny $D/at.deny
  case "$STATE" in
    *cron.deny) sudo touch $D/cron.deny ;;
    *at.deny) sudo touch $D/at.deny ;;
    *somebody) echo nobody | sudo tee $D/cron.deny $D/at.deny >/dev/null ;;
  esac
  AT_BEFORE="$(at_state)" MAY="$(others)"; note "$STATE: another user: $MAY"
  works "setup with $STATE" setup --no-claude --codex $CODEX
  works "another user may what it could before: $STATE" test "$MAY" = "$(others)"
  refused "the Operator makes no cron job: $STATE" as_op /usr/bin/crontab /tmp/tab
  refused "nor one of at: $STATE" as_op /bin/sh -c 'echo true | /usr/bin/at now + 1 minute'
  note "$(as_op /usr/bin/at -l 2>&1)"
  UID_OP="$(id -u $OP)"
  works "uninstall with $STATE" sudo "$SETUP" --uninstall --delete-work
  works "and nothing runs as the removed user" nothing_runs "$UID_OP"
  works "the lists are as they were: $STATE" test "$AT_BEFORE" = "$(at_state)"
done
exit $FAILED
