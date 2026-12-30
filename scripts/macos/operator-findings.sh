#!/bin/bash
# What the Operator's hidden user can and cannot do on this Mac outside TeamAI's own checks: its logins, the
# Keychain, Codex's sandbox and the sign-ins, in its own session. Called by
# test-operator.sh on a throwaway Mac in CI, after a setup. Uses made-up strings only, never a real login.
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || { echo "only for a throwaway Mac in CI" >&2; exit 2; }
OP=harness-operator HOME_OP=/private/var/lib/harness-operator APP=/opt/teamai/app OWNER_HOME=/Users/teamai-owner
note() { echo "NOTE  $1"; }
limit() { /usr/bin/perl -e 'alarm shift; exec @ARGV or die' "$@"; }
RUN=/private/var/lib/harness/bin/run-as-operator
as_op() { (cd / && limit 60 sudo -n launchctl asuser "$(id -u $OP)" sudo -n -u $OP -H "$@" </dev/null 2>&1); } # as the launcher does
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
show "doctor, on the Keychain" sh -c "cd /; sudo -n launchctl asuser $(id -u $OP) sudo -n -H -u $OP /usr/bin/perl -e 'alarm 60; exec @ARGV' $CLAUDE doctor </dev/null 2>&1 | grep -i -A3 keychain"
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
  box() { (cd / && limit 60 sudo -n launchctl asuser "$(id -u $OP)" sudo -n -u $OP -H /bin/sh -c 'cd "$1" && shift && exec "$@"' sh $W $CODEX sandbox "${FLAGS[@]}" -- "$@" </dev/null 2>&1); }
  show "$MODE: a program runs" box /bin/echo runs
  show "$MODE: writes its workspace" box /usr/bin/touch $W/made
  show "$MODE: writes outside it" box /usr/bin/touch $HOME_OP/outside/made
  show "$MODE: reads outside it" box /bin/cat $HOME_OP/outside/f
  show "$MODE: reads TeamAI's code" box /usr/bin/head -c 20 $APP/backend/pyproject.toml
  show "$MODE: reads the token's folder" box /bin/ls $OWNER_HOME/.config/harness
  show "$MODE: network" box /usr/bin/curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com
done
as_op /bin/rm -rf $W $HOME_OP/outside

echo "-- signing in, up to the page that the person opens (no login is made)"
signin() { # signin PROGRAM ARGUMENT...: whether it names a page; the page itself holds a code, so it is not shown
  local text; text="$(/usr/bin/script -q /dev/null /usr/bin/perl -e 'alarm 25; exec @ARGV' sudo -n -H -- $RUN "$@" 2>&1 </dev/null)"
  if echo "$text" | grep -a 'https://' >/dev/null; then note "$*: shows a page to open"; else note "$*: shows no page: $(echo "$text" | tr -cd '[:print:]' | cut -c1-300)"; fi
}
signin codex login --device-auth
signin claude auth login
sudo pkill -9 -U "$(id -u $OP)"
exit 0
