#!/bin/bash
# What the Operator's hidden user can and cannot do on this Mac outside TeamAI's own checks: its logins, the
# Keychain, Codex's sandbox, and the desktop session of the person whose sudo started it. Called by
# test-operator.sh on a throwaway Mac in CI, after a setup. Uses made-up strings only, never a real login.
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || { echo "only for a throwaway Mac in CI" >&2; exit 2; }
OP=harness-operator HOME_OP=/private/var/lib/harness-operator APP=/opt/teamai/app OWNER_HOME=/Users/teamai-owner
note() { echo "NOTE  $1"; }
limit() { /usr/bin/perl -e 'alarm shift; exec @ARGV or die' "$@"; }
as_op() { (cd / && limit 60 sudo -n -u $OP -H "$@" </dev/null 2>&1); }
show() { local what="$1" text code; shift; text="$("$@" 2>&1)"; code=$?; note "$what: exit $code: $(echo "$text" | tr '\n' '|' | cut -c1-700)"; }

echo "-- sudo"
sudo -V | grep -i -E 'pty|umask|secure_path' | sed 's/^/NOTE  /'
sudo cat /private/etc/sudoers | grep -v '^#' | grep . | sed 's/^/NOTE  sudoers: /'
show "the variables the Operator gets" as_op /usr/bin/env
show "the session it is in" as_op /bin/launchctl managername

echo "-- the Keychain, as Claude Code uses it"
show "its keychains" as_op /usr/bin/security list-keychains
show "its default keychain" as_op /usr/bin/security default-keychain
show "storing a password" as_op /usr/bin/security add-generic-password -a test -s teamai-test -w made-up -U
show "reading it back" as_op /usr/bin/security find-generic-password -a test -s teamai-test -w
show "its Library" as_op /bin/ls -laR $HOME_OP/Library/Keychains
security add-generic-password -a test -s teamai-owner-test -w of-the-person -U 2>&1
show "the person reads their own entry" limit 20 security find-generic-password -s teamai-owner-test -w
show "the Operator reads the person's entry" as_op /usr/bin/security find-generic-password -s teamai-owner-test -w
note "the person's folders: $(ls -lde "$HOME" "$HOME/Library" "$HOME/Library/Keychains" "$HOME/Library/Keychains/login.keychain-db" 2>&1 | tr '\n' '|')"
show "the Operator names the person's keychain" as_op /usr/bin/security find-generic-password -s teamai-owner-test -w "$HOME/Library/Keychains/login.keychain-db"

echo "-- Claude Code's login"
CLAUDE=$HOME_OP/.local/bin/claude
show "version" as_op $CLAUDE --version
show "auth status without a login" as_op $CLAUDE auth status
as_op /bin/sh -c 'umask 077; mkdir -p ~/.claude; echo "{\"claudeAiOauth\":{\"accessToken\":\"made-up\",\"refreshToken\":\"made-up\",\"expiresAt\":4102444800000,\"scopes\":[\"user:inference\",\"user:profile\"],\"subscriptionType\":\"max\"}}" >~/.claude/.credentials.json'
show "doctor, on the Keychain" sh -c "cd /; sudo -n -H -u $OP /usr/bin/perl -e 'alarm 60; exec @ARGV' $CLAUDE doctor </dev/null 2>&1 | grep -i -A3 keychain"
show "auth status with a made-up login in ~/.claude/.credentials.json" as_op $CLAUDE auth status
show "logout" as_op $CLAUDE auth logout
show "what logout left" as_op /bin/ls -la $HOME_OP/.claude
as_op /bin/rm -f $HOME_OP/.claude/.credentials.json

echo "-- Codex's login and its sandbox"
CODEX=$HOME_OP/.local/bin/codex
show "login status" as_op $CODEX login status
show "storing a made-up API key as a login" as_op /bin/sh -c "echo sk-made-up | $CODEX login --with-api-key; ls -l ~/.codex/auth.json; $CODEX logout; ls -l ~/.codex/auth.json"
show "sandbox help" as_op $CODEX sandbox --help
# The flags that TeamAI starts Codex with, from its own code.
flags() { (cd $APP/backend && sudo -n -u teamai-owner /opt/teamai/venv/bin/python -c "
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\n'.join(_flags(_safety('$1', Path('$APP'), Path('$OWNER_HOME/.config/harness'), Path('$OWNER_HOME/.local/share/harness/tickets'), True))))"); }
W=$HOME_OP/sandbox-test
as_op /bin/sh -c "mkdir -p $W ~/outside; echo own >~/outside/f"
for MODE in edit monitor; do
  FLAGS=(); while IFS= read -r line; do FLAGS+=("$line"); done < <(flags $MODE)
  box() { (cd / && limit 60 sudo -n -u $OP -H /bin/sh -c 'cd "$1" && shift && exec "$@"' sh $W $CODEX sandbox "${FLAGS[@]}" -- "$@" </dev/null 2>&1); }
  show "$MODE: a program runs" box /bin/echo runs
  show "$MODE: writes its workspace" box /usr/bin/touch $W/made
  show "$MODE: writes outside it" box /usr/bin/touch $HOME_OP/outside/made
  show "$MODE: reads outside it" box /bin/cat $HOME_OP/outside/f
  show "$MODE: reads TeamAI's code" box /usr/bin/head -c 20 $APP/backend/pyproject.toml
  show "$MODE: reads the token's folder" box /bin/ls $OWNER_HOME/.config/harness
  show "$MODE: network" box /usr/bin/curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com
done
as_op /bin/rm -rf $W $HOME_OP/outside

echo "-- the desktop session of the person"
show "the person's session" launchctl managername
printf of-the-person | pbcopy
show "the Operator reads the person's clipboard" as_op /usr/bin/pbpaste
show "the Operator writes the person's clipboard" as_op /bin/sh -c 'printf changed | pbcopy'
show "the person's clipboard after it" pbpaste
show "the Operator takes a picture of the screen" as_op /bin/sh -c 'screencapture -x ~/s.png; ls -l ~/s.png; rm -f ~/s.png'
show "the Operator asks Finder" as_op /usr/bin/osascript -e 'tell application "Finder" to get name of home'
show "the Operator opens an app" as_op /usr/bin/open -g -a Calculator
sleep 2; show "whose app it is" pgrep -lU "$(id -u $OP)"
show "the Operator starts a job of the person" as_op /bin/launchctl asuser "$(id -u)" /usr/bin/touch "$HOME/planted"
show "or submits one" as_op /bin/launchctl submit -l teamai.planted -- /usr/bin/touch "$HOME_OP/planted"
sleep 3; show "what came of it" sh -c "ls -l '$HOME/planted'; sudo ls -l $HOME_OP/planted"
as_op /bin/launchctl remove teamai.planted >/dev/null
sudo pkill -9 -U "$(id -u $OP)"

echo "-- the same from a background service, outside the desktop session"
service() { # service NAME DOMAIN USER: runs the clipboard check there
  local plist="/tmp/$1.plist" out="/tmp/$1.out"
  rm -f "$out"
  cat >"$plist" <<X
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>$1</string>$3
<key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string>
<string>cd /; launchctl managername; sudo -n -u $OP -H /usr/bin/pbpaste; echo " exit \$?"; echo finder; sudo -n -u $OP -H /usr/bin/perl -e 'alarm 20; exec @ARGV' /usr/bin/osascript -e 'tell application "Finder" to get name of home'; echo "exit \$?"; echo keychain of the person; /usr/bin/perl -e 'alarm 20; exec @ARGV' /usr/bin/security find-generic-password -s teamai-owner-test -w; echo "exit \$?"; sudo -n -u $OP -H /usr/bin/security add-generic-password -a t -s teamai-test -w made-up; echo "store exit \$?"</string></array>
<key>StandardOutPath</key><string>$out</string><key>StandardErrorPath</key><string>$out</string>
<key>RunAtLoad</key><true/></dict></plist>
X
  sudo chown root:wheel "$plist"; [ "$2" = system ] || sudo chown "$(id -u)" "$plist"
  printf of-the-person | pbcopy
  if [ "$2" = system ]; then sudo launchctl bootstrap system "$plist"; else launchctl bootstrap "$2" "$plist"; fi
  sleep 25; show "$1" cat "$out"
  sudo launchctl bootout "$2/$1" 2>/dev/null
}
service teamai.agent-gui "gui/$(id -u)" ""
service teamai.agent-background "user/$(id -u)" "<key>LimitLoadToSessionType</key><string>Background</string>"
service teamai.daemon system "<key>UserName</key><string>$(id -un)</string>"
exit 0
