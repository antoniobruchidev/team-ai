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
HOME_OP=/private/var/lib/harness-operator BASE=/private/var/lib/harness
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

echo "== the first setup"
time works "setup" setup --codex $CODEX
cat "$OUT" | grep -i '^note' || true
sudo cat /private/etc/sudoers.d/$OP
state() { # what a second setup must leave the same
  dscl . -read /Users/$OP UniqueID PrimaryGroupID GeneratedUID NFSHomeDirectory UserShell IsHidden
  dscl . -read /Groups/$OP PrimaryGroupID GeneratedUID GroupMembership
  sudo cat /private/etc/sudoers.d/$OP /private/var/db/teamai-operator.record
  sudo stat -f '%N %Su:%Sg %Lp' /private/var/lib $HOME_OP $BASE $BASE/operator $BASE/repos $BASE/codex /private/etc/sudoers.d/$OP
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
  works "Claude Code runs as the Operator, through the rule" as_owner sudo -n -H -u $OP -- $HOME_OP/.local/bin/claude --version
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
  works "Codex runs as the Operator, through the rule" as_owner sudo -n -H -u $OP -- $HOME_OP/.local/bin/codex --version
  refused "the owner's rule runs no other program" as_owner sudo -n -u $OP -- /usr/bin/id
  refused "nor anything as root" as_owner sudo -n /usr/bin/id
  works "the owner reads the repos" as_owner /bin/ls $BASE/repos
  as_op /usr/bin/git init -q $BASE/repos/demo 2>/dev/null
  as_op /usr/bin/git -C $BASE/repos/demo commit -q --allow-empty -m demo
  sudo rm -rf $OWNER_HOME/demo
  works "the owner clones a repo through the rule" as_owner /usr/bin/git clone -q --upload-pack="sudo -n -u $OP /usr/bin/git-upload-pack" file://$BASE/repos/demo $OWNER_HOME/demo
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

echo "== a session through the sudo rule, with the real programs"
as_owner /bin/bash -c "cd $APP/backend && TEAMAI_MAC_OPERATOR=1 $VENV/bin/python -m pytest -q -rs -p no:cacheprovider tests/macos/test_operator_real.py" 2>&1 | tail -60
[ "${PIPESTATUS[0]}" -eq 0 ] && ok "a session through the sudo rule" || no "a session through the sudo rule"

echo "== findings"
"$SOURCE/scripts/macos/operator-findings.sh" || no "findings"

echo "== uninstall"
echo keep | as_op /usr/bin/tee $BASE/repos/work >/dev/null
says "uninstall stops at the Operators' work" "--delete-work" sudo "$SETUP" --uninstall
state >"$OUT.second" 2>&1
works "and changed nothing" diff "$OUT.first" "$OUT.second"
as_op /bin/sh -c 'mkdir ~/locked; echo x >~/locked/f; chflags uchg ~/locked/f ~/locked; ln -s /opt/victim ~/victim; ln -s /opt/victim /private/var/lib/harness/repos/victim; chflags uchg ~'
echo '* * * * * /usr/bin/true' | as_op /usr/bin/crontab - 2>/dev/null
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
  works "/private/var/lib is as it was" test "$HAD_LIB" -eq "$([ -e /private/var/lib ] && echo 1 || echo 0)"
}
gone
untouched "uninstall"
works "sudo accepts all its rules" sudo visudo -c
works "the owner's files are there" sudo test -e $OWNER_HOME/.config/harness/owner_token -a -e $APP/workflows
says "a second uninstall has nothing to do" "nothing to remove" sudo "$SETUP" --uninstall
sudo mkdir -p $BASE/other
works "setup after an uninstall" setup --no-claude --codex $CODEX
works "uninstall after it" sudo "$SETUP" --uninstall
works "a folder that was there before stays" test -d $BASE/other
refused "without what the setup put beside it" test -e $BASE/repos
exit $FAILED
