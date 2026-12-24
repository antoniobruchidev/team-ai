#!/usr/bin/env bash
# Creates the harness-operator OS user the backend always runs the operator as (Start is refused without it), and the one
# sudo rule that lets the owner start it and kill it. Idempotent: run it again after a Claude
# Code update to copy the new binary.
#
#   sudo scripts/setup-operator-user.sh [--owner USER] [--repo PATH] [--opencode PATH] [--codex PATH] [--podman] [--no-claude] [--from-installer]
#   scripts/setup-operator-user.sh --print-sudoers [--owner USER] [--opencode PATH] [--codex PATH] [--no-claude]   (no root, no changes)
#
# The Operator needs Claude Code or Codex. Claude Code is copied from the owner's ~/.local/bin/claude.
# --no-claude skips that copy (one an earlier run made stays, with its rule). With --codex, an owner
# without Claude Code needs no flag: the run says so and goes on.
# --opencode PATH also copies that OpenCode binary into the operator's home, lets the owner run it
# as the operator, and keeps OpenCode's own variables through sudo for it (no provider key: it
# reaches its provider through the key proxy, with a proxy token in its config). A re-run without
# --opencode keeps that rule while $OP_HOME/.local/bin/opencode exists (copied by an earlier run).
# --codex PATH does the same for Codex CLI: PATH is the npm install's node_modules/.bin/codex (or the
# native binary). The platform's whole vendor/<triple> dir is copied to $OP_HOME/.local/lib/codex
# (root's: the native binary finds bwrap and rg beside itself, and needs no Node), and
# $OP_HOME/.local/bin/codex is a small wrapper script that runs it. sudo keeps, for Codex, the
# variables its harness MCP server reads and the pane's app-server token (never a ChatGPT token).
# --podman sets up rootless Podman under its own system user, harness-containers, which the operator
# cannot reach (the user, a subuid/subgid range of 65536 of its own, linger, the wrapper
# scripts/teamai-podman at /usr/local/libexec/teamai-podman, and the owner's sudo rule to run it as
# that user); refused without /usr/bin/podman. A re-run without it keeps the rule while the wrapper
# is installed.
# --from-installer leaves out the steps printed at the end, which TeamAI's installer does itself.
# --print-sudoers without root cannot see into the operator's home: pass --opencode or --codex there
# to print that rule. (SETUP_OPERATOR_TEST_ROOT is read only by the tests, to find that file.)
set -euo pipefail

OP_USER=harness-operator
OP_HOME=/var/lib/harness-operator
CT_USER=harness-containers
CT_HOME=/var/lib/harness-containers
OP_FILES=/var/lib/harness/operator
REPOS=/var/lib/harness/repos
SUDOERS=/etc/sudoers.d/harness-operator
OWNER="${SUDO_USER:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPENCODE_SRC=""
CODEX_SRC=""
NO_CLAUDE=0
PRINT_SUDOERS=0
WITH_PODMAN=0
OWNER_READS_HOME=0
FROM_INSTALLER=0
PODMAN_WRAPPER=/usr/local/libexec/teamai-podman

usage() {
  echo "usage: sudo $0 [--owner USER] [--repo PATH] [--opencode PATH] [--codex PATH] [--podman] [--owner-reads-home] [--no-claude] [--from-installer] | --print-sudoers" >&2; exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --owner|--repo|--opencode|--codex) [ $# -ge 2 ] || usage ;;
  esac
  case "$1" in
    --owner) OWNER="$2"; shift 2 ;;
    --repo) REPO="$(cd "$2" && pwd)"; shift 2 ;;
    --opencode) OPENCODE_SRC="$2"; shift 2 ;;
    --codex) CODEX_SRC="$2"; shift 2 ;;
    --podman) WITH_PODMAN=1; shift ;;
    --no-claude) NO_CLAUDE=1; shift ;;
    --owner-reads-home) OWNER_READS_HOME=1; shift ;;
    --from-installer) FROM_INSTALLER=1; shift ;;
    --print-sudoers) PRINT_SUDOERS=1; shift ;;
    *) usage ;;
  esac
done

# Claude Code is in the rule when this run copies it, or when an earlier run did.
has_claude_copy() {
  [ -e "${SETUP_OPERATOR_TEST_ROOT:-}$OP_HOME/.local/bin/claude" ]
}

with_claude() {
  [ "$NO_CLAUDE" -eq 0 ] || has_claude_copy
}

# OpenCode's rule is written when --opencode is given, or when an earlier run installed it: a
# re-run without the flag (after a Claude Code update, say) must not drop it.
with_opencode() {
  [ -n "$OPENCODE_SRC" ] || [ -e "${SETUP_OPERATOR_TEST_ROOT:-}$OP_HOME/.local/bin/opencode" ]
}

# Codex's rule follows the same logic as OpenCode's.
with_codex() {
  [ -n "$CODEX_SRC" ] || [ -e "${SETUP_OPERATOR_TEST_ROOT:-}$OP_HOME/.local/bin/codex" ]
}

# --no-claude with no Claude Code copy and no Codex leaves the Operator nothing to run.
require_a_tool() {
  if ! with_claude && ! with_codex; then
    echo "--no-claude leaves the Operator nothing to run: pass --codex PATH" >&2; exit 2
  fi
}

# Podman's rule follows the same logic.
with_podman() {
  [ "$WITH_PODMAN" -eq 1 ] || [ -e "${SETUP_OPERATOR_TEST_ROOT:-}$PODMAN_WRAPPER" ]
}

# Prints the first uid/gid start of a free 65536-wide range: above the highest end found in BOTH
# /etc/subuid and /etc/subgid (never inside a gap, never below 100000). A range is never shared with
# another user: sharing the owner's would let the operator's containers own the owner's container files.
next_subid_start() {
  local etc="${SETUP_OPERATOR_TEST_ROOT:-}/etc" max=100000 f start count
  for f in "$etc/subuid" "$etc/subgid"; do
    [ -r "$f" ] || continue
    while IFS=: read -r _ start count _; do
      case "$start$count" in ''|*[!0-9]*) continue ;; esac
      [ $((start + count)) -gt "$max" ] && max=$((start + count))
    done < "$f"
  done
  echo "$max"
}

# Prints the vendor/<triple> dir behind the Codex path PATH ($1): either the native binary itself
# (vendor/<triple>/bin/codex) or npm's Node wrapper (@openai/codex/bin/codex.js), whose platform
# package sits beside it in node_modules (or, failing that, inside @openai/codex/vendor).
resolve_codex_vendor() {
  local real triple pkg nm dir
  case "$(uname -m)" in
    x86_64) triple=x86_64-unknown-linux-musl; pkg=codex-linux-x64 ;;
    aarch64|arm64) triple=aarch64-unknown-linux-musl; pkg=codex-linux-arm64 ;;
    *) echo "Codex has no build for $(uname -m)" >&2; return 1 ;;
  esac
  real="$(readlink -f "$1" 2>/dev/null || true)"
  if [ -f "$real" ] && [ "$(basename "$real")" = codex ] && [ "$(basename "$(dirname "$real")")" = bin ] \
      && [ "$(basename "$(dirname "$(dirname "$real")")")" = "$triple" ]; then
    dir="$(dirname "$(dirname "$real")")"
    [ -x "$dir/bin/codex" ] && { echo "$dir"; return 0; }
  elif [ -f "$real" ] && [ "$(basename "$real")" = codex.js ] && [ "$(basename "$(dirname "$real")")" = bin ]; then
    nm="$(dirname "$(dirname "$(dirname "$(dirname "$real")")")")"   # .../node_modules/@openai/codex/bin/codex.js
    for dir in "$nm/@openai/$pkg/vendor/$triple" "$(dirname "$(dirname "$real")")/vendor/$triple"; do
      [ -x "$dir/bin/codex" ] && { echo "$dir"; return 0; }
    done
  fi
  echo "no Codex native binary for $triple found from $1 (expected the npm install's node_modules/.bin/codex)" >&2
  return 1
}

# The sudo rules as text. Every environment name is listed literally (no wildcards). OpenCode's
# own variables and its four XDG homes are kept; no provider key is, since OpenCode gets only its
# proxy token (in its config).
sudoers_text() {
  local upload_pack cmds="/usr/bin/kill"
  upload_pack="$(command -v git-upload-pack || echo /usr/bin/git-upload-pack)"
  if with_claude; then cmds="$OP_HOME/.local/bin/claude, $cmds"; fi
  if with_opencode; then cmds="$cmds, $OP_HOME/.local/bin/opencode"; fi
  if with_codex; then cmds="$cmds, $OP_HOME/.local/bin/codex"; fi
  echo "$OWNER ALL=($OP_USER) NOPASSWD: $cmds"
  echo "$OWNER ALL=($OP_USER) NOPASSWD: ${UPLOAD_PACK:-$upload_pack}"
  if with_podman; then echo "$OWNER ALL=($CT_USER) NOPASSWD: $PODMAN_WRAPPER"; fi
  if with_opencode; then
    echo "Defaults!$OP_HOME/.local/bin/opencode env_keep += \"OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME\""
  fi
  if with_codex; then
    echo "Defaults!$OP_HOME/.local/bin/codex env_keep += \"HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN\""
  fi
}

if [ "$PRINT_SUDOERS" -eq 1 ]; then
  OWNER="${OWNER:-owner}"
  if [ -n "$CODEX_SRC" ]; then resolve_codex_vendor "$CODEX_SRC" >/dev/null || exit 1; fi
  require_a_tool
  sudoers_text
  exit 0
fi

# The operator can put a link anywhere in its home, and its own programs may run meanwhile. So what
# is done in there is done as that user: a link then leads to nothing that it could not change itself.
# From /, not from the folder of the start: that is the person's, and a program that begins in it can read what is
# open there, also when the folders above are closed. So every path given to it is a whole one.
as_operator() { (cd / && sudo -u "$OP_USER" -H "$@"); }

# must_say yes|no USER -r|-x PATH WORDS: USER's own shell says if it can read or enter PATH, or the setup ends here.
# Only a spoken answer counts: a sudo that refuses, or a check that is stopped, is not a "no". The owner is asked as
# a member of the Operator's group (-g: the new membership is not active in any running session yet).
must_say() {
  local want="$1" user="$2" how="$3" path="$4" words="$5" said as
  as=(-u "$user" -H)
  if [ "$user" != "$OP_USER" ]; then as+=(-g "$OP_USER"); fi
  case "$path" in /*) ;; *) path="$PWD/$path" ;; esac
  said="$(cd / && sudo "${as[@]}" sh -c 'test "$1" "$2"; case $? in 0) echo yes ;; 1) echo no ;; *) exit 1 ;; esac' sh "$how" "$path")" || said=""
  if [ "$said" = "$want" ]; then return 0; fi
  case "$said" in
    yes|no) echo "$user $words $path" >&2 ;;
    *) echo "Could not find out if $user can reach $path: the check itself failed. The setup stops here, unfinished. Run it again." >&2 ;;
  esac
  exit 1
}

folders_of_operator() { as_operator sh -c 'umask 022; mkdir -p -- "$@" && chmod 755 -- "$@"' sh "$@"; }

copy_for_operator() { # copy_for_operator PROGRAM TARGET: root only opens PROGRAM, in the owner's home
  as_operator sh -c 'umask 077; rm -f -- "$1.new" && cat >"$1.new" && chmod 755 -- "$1.new" && mv -Tf -- "$1.new" "$1"' sh "$2" <"$1"
}

# 1. Root only, and an owner to grant the rule to.
if [ "$(id -u)" -ne 0 ]; then
  echo "run this with sudo" >&2; exit 1
fi
if [ -z "$OWNER" ] || ! id "$OWNER" >/dev/null 2>&1; then
  echo "no owner: pass --owner USER" >&2; exit 1
fi
OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6)"

# 1b. Which tools there are, before anything is changed. Without Claude Code, Codex (given or
#     installed) or a copy an earlier run made must do.
OWNER_CLAUDE="$OWNER_HOME/.local/bin/claude"
if [ "$NO_CLAUDE" -eq 0 ] && [ ! -x "$OWNER_CLAUDE" ]; then
  if ! with_codex && ! has_claude_copy; then
    echo "no Claude Code at $OWNER_CLAUDE (to set up Codex alone, pass --codex PATH)" >&2; exit 1
  fi
  echo "note: no Claude Code at $OWNER_CLAUDE: going on without copying it"
  NO_CLAUDE=1
fi
require_a_tool

# 2. The system user, with a private home (its Claude Code login and transcripts live there).
#    700, not 750: the owner joins its group (step 6) and must still not read the home. The
#    chmod closes a home an earlier run left at 750.
if ! id "$OP_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$OP_HOME" --create-home --shell /bin/bash "$OP_USER"
fi
#    With --owner-reads-home it is 750 and the owner, in its group, reads it (the super-operator
#    reads the Operators' transcripts there). Its sessions run with umask 007, so what they write
#    is group-readable; its logins are files its tools keep at 600, which stay closed. A run
#    without the flag closes the home again.
OP_HOME_MODE=700
if [ "$OWNER_READS_HOME" -eq 1 ]; then OP_HOME_MODE=750; fi
install -d -o "$OP_USER" -g "$OP_USER" -m "$OP_HOME_MODE" "$OP_HOME"
chmod "$OP_HOME_MODE" "$OP_HOME"
if [ "$OWNER_READS_HOME" -eq 1 ] && [ -d "$OP_HOME/.claude/projects" ]; then
  as_operator chmod -R g+rX "$OP_HOME/.claude" 2>/dev/null || true  # transcripts written before the flag
  as_operator chmod g-rwx "$OP_HOME/.claude/.credentials.json" 2>/dev/null || true
fi
if [ "$OWNER_READS_HOME" -eq 1 ]; then
  as_operator chmod g-rwx "$OP_HOME/.codex/auth.json" 2>/dev/null || true
fi

# 3. A copy of the owner's current Claude Code binary (the owner's home should be closed to it). The
#    folder it goes in is made either way: OpenCode and Codex are copied there too.
folders_of_operator "$OP_HOME/.local" "$OP_HOME/.local/bin"
if [ "$NO_CLAUDE" -eq 0 ]; then
  SRC="$(readlink -f "$OWNER_HOME/.local/bin/claude")"
  [ -x "$SRC" ] || { echo "no Claude Code at $OWNER_HOME/.local/bin/claude" >&2; exit 1; }
  VERSIONS="$OP_HOME/.local/share/claude/versions"
  folders_of_operator "$OP_HOME/.local/share" "$OP_HOME/.local/share/claude" "$VERSIONS"
  copy_for_operator "$SRC" "$VERSIONS/$(basename "$SRC")"
  as_operator ln -sfn "$VERSIONS/$(basename "$SRC")" "$OP_HOME/.local/bin/claude"
fi

# 3b. Optional: a copy of OpenCode, next to the Claude Code one.
if [ -n "$OPENCODE_SRC" ]; then
  OC_SRC="$(readlink -f "$OPENCODE_SRC")"
  [ -x "$OC_SRC" ] || { echo "no OpenCode at $OPENCODE_SRC" >&2; exit 1; }
  copy_for_operator "$OC_SRC" "$OP_HOME/.local/bin/opencode"
fi

# 3d. Optional: rootless Podman for service nodes, as its own user (never the operator's). A subuid/subgid
#     range (none by default for a system user), linger (so its /run/user/<uid> exists with no login),
#     and the root-owned wrapper.
if [ "$WITH_PODMAN" -eq 1 ]; then
  [ -x /usr/bin/podman ] || { echo "no /usr/bin/podman: install podman and re-run with --podman" >&2; exit 1; }
  SUB_START="$(next_subid_start)"; SUB_END=$((SUB_START + 65535))
  if ! id "$CT_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$CT_HOME" --create-home --user-group --shell /usr/sbin/nologin "$CT_USER"
  fi
  install -d -o "$CT_USER" -g "$CT_USER" -m 700 "$CT_HOME"
  if ! grep -q "^$CT_USER:" /etc/subuid 2>/dev/null; then usermod --add-subuids "$SUB_START-$SUB_END" "$CT_USER"; fi
  if ! grep -q "^$CT_USER:" /etc/subgid 2>/dev/null; then usermod --add-subgids "$SUB_START-$SUB_END" "$CT_USER"; fi
  loginctl enable-linger "$CT_USER"
  install -d -o root -g root -m 755 "$(dirname "$PODMAN_WRAPPER")"
  install -o root -g root -m 755 "$REPO/scripts/teamai-podman" "$PODMAN_WRAPPER"
fi

# 3c. Optional: Codex. The whole platform vendor dir (the native binary finds bwrap and rg beside
#     itself), replaced cleanly on a re-run, behind a wrapper script (not a symlink, so any sudo
#     matches the rule path). The native binary is static: no Node needed. The copy is root's: the
#     operator only reads and runs it. The operator owns the lib dir it goes in, so it can rename
#     anything there, or put a link in its place, at any moment, and the lib dir itself too. So root
#     looks where it is after it entered a dir, not before, and does nothing until that is right:
#     - In the lib dir, it asks the kernel. Bash's own `pwd`, also with -P, tells the path that bash
#       remembers, and a link may have been there while bash entered. The owner is checked too.
#     - There it makes a dir that only root can enter, and enters that. (Not with mktemp: some
#       make a whole path of the name, which goes through a link again.)
#     From then on it works on names in its own dir only, which the operator cannot change, whatever
#     it renames around it. Outside it are only two names in the lib dir: `../codex`, and `../$NEW`,
#     which is its own dir unless the operator put something else there. rm deletes a link at either,
#     not what it leads to. A real folder that the operator moved there is deleted with all in it, also
#     files that it could not delete itself: it can only move one that it may write to, whose parent it
#     may write to, in the same file system. The finished copy gets the name codex with one rename,
#     which follows no link. (Not `mv`, which copies by name when a rename is not possible.)
if [ -n "$CODEX_SRC" ]; then
  CX_VENDOR="$(resolve_codex_vendor "$CODEX_SRC")" || exit 1
  CX_LIB="$OP_HOME/.local/lib/codex"
  folders_of_operator "$OP_HOME/.local/lib"
  (
    cd -P "$OP_HOME/.local/lib"
    HERE="$(readlink /proc/self/cwd)"
    if [ "$HERE" != "$(readlink -f "$OP_HOME")/.local/lib" ] || [ "$(stat -c %U .)" != "$OP_USER" ]; then
      echo "$OP_HOME/.local/lib leads to $HERE, or is not $OP_USER's, so Codex is not put there" >&2; exit 1
    fi
    find . -maxdepth 1 -type d -uid "$(id -u)" -name '.teamai-codex.*' -exec rm -rf -- {} +  # of a run cut off
    LIB="$(stat -c %d:%i .)"
    NEW="./.teamai-codex.$BASHPID.$RANDOM"
    (umask 077; mkdir "$NEW")
    cd -P "$NEW"
    # Root's, closed to others, and in the lib dir: the operator can neither make nor move such a dir.
    case "$(stat -c '%u %a' .) $(stat -c %d:%i ..)" in
      "$(id -u) "*"00 $LIB") ;;
      *) echo "$OP_HOME/.local/lib was changed meanwhile, so Codex is not put there. Try again." >&2; exit 1 ;;
    esac
    trap 'rm -rf ./codex "../$NEW"' EXIT
    install -d -o root -g root -m 755 ./codex
    cp -a "$CX_VENDOR/." ./codex
    chown -R root:root ./codex
    chmod -R go-w ./codex  # cp -a copied the source's modes, the top dir's too
    rm -rf ../codex
    /usr/bin/python3 -I -c 'import os; os.rename("codex", "../codex")'
  )
  copy_for_operator <(printf '#!/bin/sh\nexec %s "$@"\n' "$CX_LIB/bin/codex") "$OP_HOME/.local/bin/codex"
fi

# 4. A venv for the harness MCP server, which runs from the repo as this user.
# Ubuntu ships venv without ensurepip unless python3.X-venv is installed.
# Root's Python is always started with -I: without it, it runs a module from the folder it is started in.
if ! /usr/bin/python3 -I -c 'import ensurepip' 2>/dev/null; then
  PYV="$(/usr/bin/python3 -I -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
  echo "python3 cannot create a venv with pip: run 'apt install python${PYV}-venv' and re-run this script" >&2
  exit 1
fi
# Whether its python finds pip, not whether the files are there. A venv left half-made by a failed run has
# no pip. After a system upgrade that brought a new Python, all files are there, but the new one does not
# look in the old one's folder. It is the operator's, so only the operator runs it.
if ! as_operator "$OP_HOME/mcp-venv/bin/python" -I -c 'import pip' 2>/dev/null; then
  as_operator /usr/bin/python3 -I -m venv --clear "$OP_HOME/mcp-venv"
fi
# httpx for the API; websockets for the channel (mcp_server.py imports it when it connects).
as_operator "$OP_HOME/mcp-venv/bin/pip" install --quiet httpx==0.28.1 websockets==17.3

# 5. The operator files directory: the owner writes, the group reads, new files keep the group.
install -d -o "$OWNER" -g "$OP_USER" -m 2750 "$OP_FILES"

# 6. The operator's own git repos: it writes, the group (the owner joins it) reads. Its git
#    identity, so its commits work. The owner clones through git-upload-pack run as the operator
#    (the sudo rule in step 9), never with safe.directory, so nothing in a repo it wrote runs as
#    the owner.
install -d -o "$OP_USER" -g "$OP_USER" -m 2750 "$REPOS"
if ! id -nG "$OWNER" | tr ' ' '\n' | grep -x "$OP_USER" >/dev/null; then
  usermod -aG "$OP_USER" "$OWNER"
fi
if ! as_operator git config --global --get user.name >/dev/null; then
  as_operator git config --global user.name "TeamAI Operator"
fi
if ! as_operator git config --global --get user.email >/dev/null; then
  as_operator git config --global user.email harness-operator@localhost
fi
UPLOAD_PACK="$(command -v git-upload-pack || true)"
if [ -z "$UPLOAD_PACK" ]; then
  echo "git-upload-pack not found: install git" >&2; exit 1
fi

# 7. Close the workflows and the data to other users (data/ is made here, closed,
#    when the backend has not run yet, so it is never created open).
chmod o-rwx "$REPO/workflows"
if [ -d "$REPO/data" ]; then
  chmod o-rwx "$REPO/data"
else
  install -d -o "$OWNER" -g "$(id -gn "$OWNER")" -m 750 "$REPO/data"
fi

# 7b. The .env too. It is made here, empty and closed, when it is not there: one that `cp .env.example .env`
#     or an editor makes later would be open to every user, and a copy onto a file keeps the file's mode. The
#     owner makes it, not root, and only when nothing has that name, not even a link.
if [ -L "$REPO/.env" ] && [ ! -e "$REPO/.env" ]; then
  echo "$REPO/.env is a link that leads to nothing: remove it, or make the file it leads to with mode 600" >&2; exit 1
fi
if [ ! -e "$REPO/.env" ] && ! sudo -u "$OWNER" sh -c 'umask 077; set -C; : >"$1"' sh "$REPO/.env"; then
  echo "$OWNER cannot make $REPO/.env: make it yourself, owned by $OWNER with mode 600, and run this again" >&2; exit 1
fi
chmod o-rw "$REPO/.env"

# 8. The operator can read the MCP server's code and cannot read the workflows or the owner token.
must_say yes "$OP_USER" -r "$REPO/backend/app/operator/mcp_server.py" "cannot read"
must_say no "$OP_USER" -r "$REPO/workflows" "can still read"
# 8b. Nor the keys in the .env.
must_say no "$OP_USER" -r "$REPO/.env" "can still read"
# 8c. Nor what the backend keeps in the owner's home.
OWNER_TOKEN="$OWNER_HOME/.config/harness/owner_token"
if [ -e "$OWNER_TOKEN" ]; then
  must_say no "$OP_USER" -r "$OWNER_TOKEN" "can read"
else
  echo "note: $OWNER_TOKEN does not exist yet (the backend creates it); not checked"
fi
TICKETS="${HARNESS_TICKETS_DIR:-$OWNER_HOME/.local/share/harness/tickets}"
if [ -e "$TICKETS" ]; then
  must_say no "$OP_USER" -r "$TICKETS" "can read"
else
  echo "note: $TICKETS does not exist yet (the backend creates it); not checked"
fi

# The owner, as a member of the group (-g: the new membership is not active in any running
# session yet), can read the repos and cannot enter the operator's home.
if [ "$OWNER_READS_HOME" -eq 1 ]; then
  if ! sudo -u "$OWNER" -g "$OP_USER" test -r "$OP_HOME"; then
    echo "$OWNER cannot read $OP_HOME" >&2; exit 1
  fi
  for LOGIN in "$OP_HOME/.claude/.credentials.json" "$OP_HOME/.codex/auth.json"; do
    must_say no "$OWNER" -r "$LOGIN" "can read"
  done
else
  must_say no "$OWNER" -x "$OP_HOME" "can enter"
fi
if ! sudo -u "$OWNER" -g "$OP_USER" test -x "$REPOS" || ! sudo -u "$OWNER" -g "$OP_USER" test -r "$REPOS"; then
  echo "$OWNER cannot read $REPOS" >&2; exit 1
fi

# 9. The sudo rules, validated before they are moved into place (sudo skips dot files, so the
#    temporary one is never read).
TMP="$(mktemp /etc/sudoers.d/.harness-operator.XXXXXX)"
trap 'rm -f "$TMP"' EXIT
sudoers_text > "$TMP"
chmod 440 "$TMP"
visudo -cf "$TMP" >/dev/null
mv "$TMP" "$SUDOERS"
chown root:root "$SUDOERS"

# The installed rules, read back: the operator has no rule whose runas list holds $CT_USER or ALL; the owner has the wrapper as $CT_USER.
if with_podman; then
  if sudo -l -U "$OP_USER" 2>/dev/null | grep -E "\\(([^):]*,)? *($CT_USER|ALL) *(,[^):]*)?( *:[^)]*)?\\)" >/dev/null; then
    echo "$OP_USER has a sudo rule that runs as $CT_USER: the containers user must not be reachable by it" >&2; exit 1
  fi
  if ! sudo -l -U "$OWNER" 2>/dev/null | grep -E "\\($CT_USER( *:[^)]*)?\\).*$PODMAN_WRAPPER" >/dev/null; then
    echo "$OWNER has no sudo rule to run $PODMAN_WRAPPER as $CT_USER" >&2; exit 1
  fi
fi

# 10. What is left for the owner.
if [ "$WITH_PODMAN" -eq 1 ]; then
  echo "Containers left under $OP_USER from before can be removed with: sudo -u $OP_USER podman rm -f --filter label=teamai.install"
fi
if [ "$FROM_INSTALLER" -eq 1 ]; then exit 0; fi
cat <<DONE
Done. Add to $REPO/.env:

HARNESS_OPERATOR_OS_USER=$OP_USER
HARNESS_OPERATOR_DIR=$OP_FILES
HARNESS_OPERATOR_PYTHON=$OP_HOME/mcp-venv/bin/python
HARNESS_OPERATOR_REPOS=$REPOS

DONE
if with_claude; then
  cat <<DONE
Log the operator in to Claude Code once:

sudo -iu $OP_USER $OP_HOME/.local/bin/claude
then /login

DONE
fi
if with_codex; then
  cat <<DONE
To use Codex, sign the operator in once, by device code:

sudo -iu $OP_USER $OP_HOME/.local/bin/codex login --device-auth

DONE
fi
cat <<DONE
Then restart the backend.

You ($OWNER) are now in the $OP_USER group: log out and back in, or run
newgrp $OP_USER, for it to apply. Clone one of the operator's repos with:

git clone --upload-pack='sudo -n -u $OP_USER git-upload-pack' \\
  -c remote.origin.uploadpack='sudo -n -u $OP_USER git-upload-pack' \\
  file://$REPOS/<name> ~/<where you keep it>
DONE
