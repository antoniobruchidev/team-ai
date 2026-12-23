#!/bin/bash
# The Mac's counterpart of setup-operator-user.sh: creates the hidden harness-operator user that the backend
# always runs the Operator as (Start is refused without it), and the one sudo rule that lets the owner start it
# and kill it. Idempotent: run it again after a Claude Code update to copy the new binary. For macOS 15 and later.
#
#   sudo scripts/setup-operator-user-macos.sh --python PATH [--owner USER] [--repo PATH] [--codex PATH]
#        [--opencode PATH] [--no-claude] [--owner-reads-home] [--from-installer]
#   scripts/setup-operator-user-macos.sh --print-sudoers [--owner USER] [--codex PATH] [--opencode PATH] [--no-claude]
#   sudo scripts/setup-operator-user-macos.sh --uninstall [--delete-work]
#
# --python PATH is the Python (3.11 or later) that the harness MCP server's environment is made with: Apple's is
# too old, or missing. Only the Operator's user runs it, never root; that user must be able to read it and must
# not be able to change it.
# The other options are those of the Linux script; its comments say more. --podman is refused: there is no
# rootless Podman user on a Mac.
# --uninstall removes the user, its group, the sudo rule, the folders and what runs as that user: only what this
# script made, by its record (RECORD below). It stops when the Operators' work folders or repos hold something,
# until --delete-work says that this may go too. The modes that a setup closed in the repo stay closed.
#
# How it stays safe for root:
# - PATH is fixed: macOS sets no secure_path for sudo, so root would look in the owner's folders (Homebrew's).
# - Root makes and changes things only in folders that root owns and nobody else can write, by their real paths
#   (/var is a link to /private/var). What is inside the Operator's own folders is done as the Operator.
# - Codex's copy is root's, in root's folder, not in the Operator's home as on Linux.
# (SETUP_OPERATOR_TEST_ROOT is read only by the tests and only without root, to find copies of an earlier run.)
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
umask 022
if [ "${TERM:-unknown}" = unknown ]; then export TERM=dumb; fi  # sudo without a terminal says "unknown", and Python warns about it

OP_USER=harness-operator
LIB=/private/var/lib
OP_HOME=$LIB/harness-operator
BASE=$LIB/harness
OP_FILES=$BASE/operator
REPOS=$BASE/repos
CX_LIB=$BASE/codex
SUDOERS=/private/etc/sudoers.d/harness-operator
RECORD=/private/var/db/teamai-operator.record
OWNER="${SUDO_USER:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
OPENCODE_SRC=""
CODEX_SRC=""
PYTHON=""
NO_CLAUDE=0
PRINT_SUDOERS=0
OWNER_READS_HOME=0
FROM_INSTALLER=0
UNINSTALL=0
DELETE_WORK=0
TEST_ROOT=""
if [ "$(id -u)" -ne 0 ]; then TEST_ROOT="${SETUP_OPERATOR_TEST_ROOT:-}"; fi

usage() {
  echo "usage: sudo $0 --python PATH [--owner USER] [--repo PATH] [--opencode PATH] [--codex PATH] [--owner-reads-home] [--no-claude] [--from-installer] | --print-sudoers | --uninstall [--delete-work]" >&2; exit 2
}

fail() { echo "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --owner|--repo|--opencode|--codex|--python) [ $# -ge 2 ] || usage ;;
  esac
  case "$1" in
    --owner) OWNER="$2"; shift 2 ;;
    --repo) REPO="$(cd "$2" && pwd -P)"; shift 2 ;;
    --opencode) OPENCODE_SRC="$2"; shift 2 ;;
    --codex) CODEX_SRC="$2"; shift 2 ;;
    --python) PYTHON="$2"; shift 2 ;;
    --no-claude) NO_CLAUDE=1; shift ;;
    --owner-reads-home) OWNER_READS_HOME=1; shift ;;
    --from-installer) FROM_INSTALLER=1; shift ;;
    --print-sudoers) PRINT_SUDOERS=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --delete-work) DELETE_WORK=1; shift ;;
    --podman) echo "--podman is not available on a Mac: service nodes need Linux's rootless Podman" >&2; exit 2 ;;
    *) usage ;;
  esac
done

# A tool is in the rule when this run copies it, or when an earlier run did: a run without its option must not
# drop it.
has_copy() { [ -e "$TEST_ROOT$OP_HOME/.local/bin/$1" ]; }
with_claude() { [ "$NO_CLAUDE" -eq 0 ] || has_copy claude; }
with_opencode() { [ -n "$OPENCODE_SRC" ] || has_copy opencode; }
with_codex() { [ -n "$CODEX_SRC" ] || has_copy codex; }

require_a_tool() {
  if ! with_claude && ! with_codex; then
    echo "--no-claude leaves the Operator nothing to run: pass --codex PATH" >&2; exit 2
  fi
}

# The owner's name goes into the sudo rule, where ALL, %group, #id, commas and spaces have a meaning.
check_owner() {
  local plain='^[A-Za-z0-9_][A-Za-z0-9._-]*$'
  if ! [[ "$OWNER" =~ $plain ]] || [ "$OWNER" = ALL ] || [ "$OWNER" = root ] || [ "$OWNER" = "$OP_USER" ]; then
    fail "no usable owner: pass --owner USER, the plain account name of the person who runs TeamAI"
  fi
}

# Prints the vendor/<triple> dir behind the Codex path $1: the native binary itself (vendor/<triple>/bin/codex)
# or npm's Node wrapper (@openai/codex/bin/codex.js), whose platform package sits beside it in node_modules (or
# inside @openai/codex/vendor). Both chips are looked for: npm may run as an Intel program on an Apple chip.
resolve_codex_vendor() {
  local real triple pkg nm dir
  real="$(readlink -f "$1" 2>/dev/null || true)"
  for triple in aarch64-apple-darwin x86_64-apple-darwin; do
    pkg=codex-darwin-arm64
    if [ "$triple" = x86_64-apple-darwin ]; then pkg=codex-darwin-x64; fi
    case "$real" in
      */"$triple"/bin/codex)
        dir="${real%/bin/codex}"
        if [ -f "$real" ] && [ -x "$real" ]; then echo "$dir"; return 0; fi ;;
      */@openai/codex/bin/codex.js)
        nm="${real%/@openai/codex/bin/codex.js}"
        for dir in "$nm/@openai/$pkg/vendor/$triple" "$nm/@openai/codex/vendor/$triple"; do
          if [ -x "$dir/bin/codex" ]; then echo "$dir"; return 0; fi
        done ;;
    esac
  done
  echo "no Codex native binary for macOS found from $1 (expected the npm install's node_modules/.bin/codex)" >&2
  return 1
}

# The folder of a git that works. /usr/bin/git only offers to install Apple's developer tools until they are there.
git_folder() {
  local dir
  if /usr/bin/xcode-select -p >/dev/null 2>&1 && /usr/bin/git --version </dev/null >/dev/null 2>&1; then
    echo /usr/bin; return 0
  fi
  for dir in /opt/homebrew/bin /usr/local/bin; do
    if [ -x "$dir/git" ] && [ -x "$dir/git-upload-pack" ]; then echo "$dir"; return 0; fi
  done
  return 1
}

# The sudo rules as text. Every environment name is listed literally (no wildcards). macOS lets SSH_AUTH_SOCK
# through sudo by default; the Operator is not told where the owner's SSH agent listens. use_pty, the default only
# from sudo 1.9.14 on (some macOS 15 have 1.9.13), gives the Operator's programs a terminal of their own: in the
# owner's, as at the sign-in, one could type a command that the owner's shell then runs.
sudoers_text() {
  local cmds="/bin/kill"
  if with_claude; then cmds="$OP_HOME/.local/bin/claude, $cmds"; fi
  if with_opencode; then cmds="$cmds, $OP_HOME/.local/bin/opencode"; fi
  if with_codex; then cmds="$cmds, $OP_HOME/.local/bin/codex"; fi
  echo "$OWNER ALL=($OP_USER) NOPASSWD: $cmds"
  echo "$OWNER ALL=($OP_USER) NOPASSWD: $GIT_DIR/git-upload-pack"
  echo "Defaults>$OP_USER env_keep -= \"SSH_AUTH_SOCK\", use_pty"
  if with_opencode; then
    echo "Defaults!$OP_HOME/.local/bin/opencode env_keep += \"OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME\""
  fi
  if with_codex; then
    echo "Defaults!$OP_HOME/.local/bin/codex env_keep += \"HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN\""
  fi
}

if [ "$PRINT_SUDOERS" -eq 1 ]; then
  OWNER="${OWNER:-owner}"
  check_owner
  if [ -n "$CODEX_SRC" ]; then resolve_codex_vendor "$CODEX_SRC" >/dev/null || exit 1; fi
  require_a_tool
  GIT_DIR="$(git_folder || echo /usr/bin)"
  sudoers_text
  exit 0
fi

# From /, not from the folder of the start: a program that begins in it can read what is open there, also when
# the folders above are closed. So every path given to it is a whole one.
as_operator() { (cd / && sudo -u "$OP_USER" -H "$@"); }

folders_of_operator() { as_operator /bin/sh -c 'umask 022; mkdir -p "$@" && chmod 755 "$@"' sh "$@"; }

# copy_for_operator PROGRAM TARGET: root only opens PROGRAM, in the owner's home. The last step is one rename,
# which takes the place of a link instead of following it, and fails on a folder.
copy_for_operator() {
  as_operator /bin/sh -c 'umask 077; rm -f "$1.new" && cat >"$1.new" && chmod 755 "$1.new"' sh "$2" <"$1"
  as_operator "$PYTHON" -I -c 'import os, sys; os.replace(sys.argv[1] + ".new", sys.argv[1])' "$2"
}

# --- the record of what this script made: root's file in root's folder, written before anything is made. The
# user and the group carry the GUIDs in it, so another user or group of the same name is never taken for ours.
USER_GUID="" GROUP_GUID="" MADE_LIB=0 MADE_BASE=0

write_record() {
  (umask 077; printf 'USER_GUID=%s\nGROUP_GUID=%s\nMADE_LIB=%s\nMADE_BASE=%s\n' \
    "$USER_GUID" "$GROUP_GUID" "$MADE_LIB" "$MADE_BASE" >"$RECORD.new")
  mv -f "$RECORD.new" "$RECORD"
}

read_record() { # 1 when there is none; a record that is not whole, or not root's, stops everything
  local line guid='[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}' text
  if [ ! -e "$RECORD" ] && [ ! -L "$RECORD" ]; then return 1; fi
  if [ -L "$RECORD" ] || [ ! -f "$RECORD" ] || [ "$(stat -f '%u %Lp' "$RECORD")" != "0 600" ]; then
    fail "the record $RECORD is not root's own file: nothing was changed"
  fi
  text="$(cat "$RECORD")"
  line="^USER_GUID=($guid)"$'\n'"GROUP_GUID=($guid)"$'\n'"MADE_LIB=([01])"$'\n'"MADE_BASE=([01])\$"
  if ! [[ "$text" =~ $line ]]; then fail "the record $RECORD cannot be read: nothing was changed"; fi
  USER_GUID="${BASH_REMATCH[1]}" GROUP_GUID="${BASH_REMATCH[3]}"
  MADE_LIB="${BASH_REMATCH[5]}" MADE_BASE="${BASH_REMATCH[6]}"
}

# --- users and groups, which macOS keeps in its directory (dscl)
exists() { dscl . -read "/$1/$OP_USER" RecordName >/dev/null 2>&1; } # exists Users|Groups
value() { { dscl . -read "/$1/$OP_USER" "$2" 2>/dev/null || true; } | awk -v key="$2:" '$1 == key { print $2 }'; }

check_ours() { # stops when the user or the group is there but is not the one in the record
  if exists Users && [ "$(value Users GeneratedUID)" != "$USER_GUID" ]; then
    fail "there is a user $OP_USER that this script did not make: nothing was changed"
  fi
  if exists Groups && [ "$(value Groups GeneratedUID)" != "$GROUP_GUID" ]; then
    fail "there is a group $OP_USER that this script did not make: nothing was changed"
  fi
}

# An id that no user and no group has, below 500, where macOS hides a user.
free_id() {
  local users groups used id=350
  users="$(dscl . -list /Users UniqueID)" || fail "the users' ids cannot be listed"
  groups="$(dscl . -list /Groups PrimaryGroupID)" || fail "the groups' ids cannot be listed"
  if [ -z "$users" ] || [ -z "$groups" ]; then fail "the ids in use cannot be listed"; fi
  used=" $(printf '%s\n%s\n' "$users" "$groups" | awk '{ print $NF }' | tr '\n' ' ') "
  while [[ "$used" == *" $id "* ]]; do id=$((id + 1)); done
  if [ "$id" -ge 500 ]; then fail "no free id between 350 and 499"; fi
  echo "$id"
}

# --- uninstall

# Everything that runs as the Operator's user, and what could start it again.
stop_operator() { # stop_operator UID
  launchctl bootout "user/$1" >/dev/null 2>&1 || true
  crontab -u "$OP_USER" -r >/dev/null 2>&1 </dev/null || true
  local tries=0
  while pgrep -U "$1" >/dev/null || pgrep -u "$1" >/dev/null; do
    if [ "$tries" -ge 100 ]; then fail "programs of $OP_USER still run: $(pgrep -U "$1" | tr '\n' ' ')"; fi
    pkill -9 -U "$1" || true
    pkill -9 -u "$1" || true
    tries=$((tries + 1))
    sleep 0.1
  done
}

# Moved first into a folder that only root can enter, so nothing can change under rm. The Operator may have
# locked its files (chflags), which stops root too. Neither chflags -R nor rm follows a link.
remove_folder() {
  if [ ! -e "$1" ] && [ ! -L "$1" ]; then return 0; fi
  local gone
  gone="$(mktemp -d "$(dirname "$1")/.teamai-gone.XXXXXX")"
  chflags -h nouchg,nouappnd "$1"
  mv "$1" "$gone/it"
  chflags -R nouchg,nouappnd "$gone/it"
  rm -rf "$gone"
}

uninstall() {
  if ! read_record; then
    if exists Users || [ -e "$SUDOERS" ]; then
      fail "$OP_USER is here but there is no record $RECORD that this script made it: nothing was changed"
    fi
    echo "The Operator's user is not set up: nothing to remove."
    return 0
  fi
  check_ours
  local folder uid temporary=""
  if [ "$DELETE_WORK" -eq 0 ]; then
    for folder in "$REPOS" "$OP_FILES"; do
      if [ -d "$folder" ] && [ -n "$(ls -A "$folder")" ]; then
        fail "$folder holds the Operators' work: copy what you want to keep, then run this again with --delete-work. Nothing was changed."
      fi
    done
  fi
  rm -f "$SUDOERS"
  uid="$(value Users UniqueID)"
  if [ -n "$uid" ]; then
    # Its folder for temporary files, which macOS makes. Its uid may be given to another user later.
    temporary="$(as_operator /usr/bin/getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
    temporary="$(cd "${temporary:-/}/.." 2>/dev/null && pwd -P || true)"
    stop_operator "$uid"
    if [[ "$temporary" =~ ^/private/var/folders/[^/]+/[^/]+$ ]] && [ "$(stat -f %u "$temporary")" = "$uid" ]; then
      remove_folder "$temporary"
    fi
  fi
  for folder in "$OP_HOME" "$OP_FILES" "$REPOS" "$CX_LIB"; do remove_folder "$folder"; done
  local kind
  for kind in Users Groups; do
    if exists "$kind"; then dscl . -delete "/$kind/$OP_USER" || true; fi
    if exists "$kind"; then
      fail "macOS did not let this program delete $OP_USER from its $kind. Allow your terminal app in System Settings > Privacy & Security > Full Disk Access, then run this again."
    fi
  done
  rm -rf "$BASE"/.codex.* "$BASE"/.teamai-gone.* "$LIB"/.teamai-gone.*
  if [ "$MADE_BASE" -eq 1 ]; then rmdir "$BASE" 2>/dev/null || true; fi
  if [ "$MADE_LIB" -eq 1 ]; then rmdir "$LIB" 2>/dev/null || true; fi
  rm -f "$RECORD"
  echo "The Operator's user, its sudo rule and its folders are removed."
}

# 1. A Mac, root, an owner to grant the rule to.
if [ "$(uname -s)" != Darwin ]; then fail "this script is only for macOS: on Linux use scripts/setup-operator-user.sh"; fi
if [ "$(id -u)" -ne 0 ]; then fail "run this with sudo"; fi
if [ "$UNINSTALL" -eq 1 ]; then uninstall; exit 0; fi
check_owner
if ! id "$OWNER" >/dev/null 2>&1; then fail "there is no user $OWNER: pass --owner USER"; fi
OWNER_HOME="$(dscl -plist /Search -read "/Users/$OWNER" NFSHomeDirectory | plutil -extract 'dsAttrTypeStandard:NFSHomeDirectory.0' raw -o - -)"
[ -d "$OWNER_HOME" ] || fail "$OWNER has no home folder"

# 1b. What it needs, before anything is changed.
OWNER_CLAUDE="$OWNER_HOME/.local/bin/claude"
if [ "$NO_CLAUDE" -eq 0 ] && [ ! -x "$OWNER_CLAUDE" ]; then
  if ! with_codex && ! has_copy claude; then
    fail "no Claude Code at $OWNER_CLAUDE (to set up Codex alone, pass --codex PATH)"
  fi
  echo "note: no Claude Code at $OWNER_CLAUDE: going on without copying it"
  NO_CLAUDE=1
fi
require_a_tool
case "$PYTHON" in
  /*) [ -x "$PYTHON" ] || fail "no Python at $PYTHON" ;;
  *) fail "pass --python PATH, the whole path of a Python 3.11 or later (Apple's own is too old)" ;;
esac
GIT_DIR="$(git_folder)" || fail "git not found: install Apple's command line tools with 'xcode-select --install' and run this again"
if [ -n "$CODEX_SRC" ]; then CX_VENDOR="$(resolve_codex_vendor "$CODEX_SRC")" || exit 1; fi

# 2. The folders around: root's, and nobody else can put a link in them.
root_only() {
  local mode
  if [ -L "$1" ] || [ ! -d "$1" ]; then fail "$1 is not a folder"; fi
  mode="$(stat -f '%u %Lp' "$1")"
  case "$mode" in
    "0 "*[2367]|"0 "*[2367]?) fail "others than root can write in $1: the Operator is not set up there" ;;
    "0 "*) ;;
    *) fail "$1 is not root's: the Operator is not set up there" ;;
  esac
}
for DIR in /private /private/var /private/var/db /private/etc; do root_only "$DIR"; done
if ! read_record; then
  for THERE in "$OP_HOME" "$OP_FILES" "$REPOS" "$CX_LIB" "$SUDOERS"; do
    if [ -e "$THERE" ] || [ -L "$THERE" ]; then fail "$THERE is there but this script did not make it: nothing was changed"; fi
  done
  USER_GUID="$(uuidgen)" GROUP_GUID="$(uuidgen)"
  if [ ! -e "$LIB" ]; then MADE_LIB=1; fi
  if [ ! -e "$BASE" ]; then MADE_BASE=1; fi
  check_ours
  write_record
fi
check_ours
for DIR in "$LIB" "$BASE"; do
  if [ ! -e "$DIR" ] && [ ! -L "$DIR" ]; then mkdir -m 755 "$DIR"; fi
  root_only "$DIR"
done

# 3. The hidden system user, in a group of its own (not staff, the group of everybody's home folders), with no
#    password that fits. Each value is set again on every run, so a run that was cut off is finished by the next.
OP_ID="$(value Users UniqueID)"
[ -n "$OP_ID" ] || OP_ID="$(value Groups PrimaryGroupID)"
[ -n "$OP_ID" ] || OP_ID="$(free_id)"
if ! exists Groups; then dscl . -create "/Groups/$OP_USER" GeneratedUID "$GROUP_GUID"; fi
dscl . -create "/Groups/$OP_USER" PrimaryGroupID "$OP_ID"
dscl . -create "/Groups/$OP_USER" Password '*'
dscl . -create "/Groups/$OP_USER" RealName "TeamAI Operator"
if ! exists Users; then dscl . -create "/Users/$OP_USER" GeneratedUID "$USER_GUID"; fi
dscl . -create "/Users/$OP_USER" Password '*'
dscl . -create "/Users/$OP_USER" IsHidden 1
dscl . -create "/Users/$OP_USER" RealName "TeamAI Operator"
dscl . -create "/Users/$OP_USER" PrimaryGroupID "$OP_ID"
dscl . -create "/Users/$OP_USER" UserShell /bin/bash
dscl . -create "/Users/$OP_USER" NFSHomeDirectory "$OP_HOME"
dscl . -create "/Users/$OP_USER" UniqueID "$OP_ID"
dscacheutil -flushcache
TRIES=0
until [ "$(id -u "$OP_USER" 2>/dev/null)" = "$OP_ID" ] && [ "$(id -g "$OP_USER" 2>/dev/null)" = "$OP_ID" ]; do
  TRIES=$((TRIES + 1))
  if [ "$TRIES" -ge 50 ]; then fail "macOS does not know the new user $OP_USER"; fi
  sleep 0.2
done
for GROUP in $(id -G "$OP_USER"); do
  case "$GROUP" in
    0|20|80) fail "$OP_USER is in the group $GROUP (wheel, staff or admin), which would let it into others' files" ;;
  esac
done

#    Its private home: 700, or 750 with --owner-reads-home, when the owner, in its group, reads the transcripts
#    there. Its logins are files its tools keep at 600. A run without the flag closes the home again.
OP_HOME_MODE=700
if [ "$OWNER_READS_HOME" -eq 1 ]; then OP_HOME_MODE=750; fi
install -d -o "$OP_USER" -g "$OP_USER" -m "$OP_HOME_MODE" "$OP_HOME"
chmod "$OP_HOME_MODE" "$OP_HOME"
if [ "$OWNER_READS_HOME" -eq 1 ]; then
  as_operator /bin/chmod -R g+rX "$OP_HOME/.claude" 2>/dev/null || true  # transcripts written before the flag
  as_operator /bin/chmod g-rwx "$OP_HOME/.claude/.credentials.json" 2>/dev/null || true
  as_operator /bin/chmod g-rwx "$OP_HOME/.codex/auth.json" 2>/dev/null || true
fi

#    It has no keychain of its own, and storing a password would open a dialog on the owner's screen and wait
#    there: so would Claude Code's sign-in. With a link to the system's keychain, which it may read but not write,
#    in the place of its own, macOS refuses at once, and Claude Code then keeps its login in
#    ~/.claude/.credentials.json (600), as on Linux. (`security default-keychain` takes no keychain of root's.)
#    https://code.claude.com/docs/en/authentication#credential-management
as_operator /bin/sh -c 'umask 077; mkdir -p "$1" && { [ -e "$1/login.keychain-db" ] || ln -sfn "$2" "$1/login.keychain-db"; }' \
  sh "$OP_HOME/Library/Keychains" /Library/Keychains/System.keychain

# 4. The Python for the MCP server, tried as the Operator only.
as_operator "$PYTHON" -I -c 'import sys, ensurepip; sys.exit(sys.version_info < (3, 11))' \
  || fail "$OP_USER cannot use $PYTHON: it must be a whole Python 3.11 or later, in folders that every user can open"
if as_operator /bin/test -w "$(readlink -f "$PYTHON")" || as_operator /bin/test -w "$(dirname "$(readlink -f "$PYTHON")")"; then
  fail "$OP_USER can change $PYTHON"
fi

# 5. Copies of the owner's Claude Code and OpenCode (the owner's home should be closed to the Operator).
folders_of_operator "$OP_HOME/.local" "$OP_HOME/.local/bin"
if [ "$NO_CLAUDE" -eq 0 ]; then
  SRC="$(readlink -f "$OWNER_CLAUDE")"
  VERSIONS="$OP_HOME/.local/share/claude/versions"
  folders_of_operator "$OP_HOME/.local/share" "$OP_HOME/.local/share/claude" "$VERSIONS"
  copy_for_operator "$SRC" "$VERSIONS/$(basename "$SRC")"
  as_operator /bin/ln -sfn "$VERSIONS/$(basename "$SRC")" "$OP_HOME/.local/bin/claude"
fi
if [ -n "$OPENCODE_SRC" ]; then
  OC_SRC="$(readlink -f "$OPENCODE_SRC")"
  [ -x "$OC_SRC" ] || fail "no OpenCode at $OPENCODE_SRC"
  copy_for_operator "$OC_SRC" "$OP_HOME/.local/bin/opencode"
fi

# 5b. Codex: the whole platform folder (the native binary finds rg beside itself), root's, in root's own folder,
#     where the Operator only reads and runs it, behind a wrapper script in the Operator's home. Without -p, so
#     no owner, ACL or setuid bit of the source comes along; the modes are then set as numbers.
if [ -n "$CODEX_SRC" ]; then
  rm -rf "$BASE"/.codex.*  # of a run cut off
  NEW="$(mktemp -d "$BASE/.codex.XXXXXX")"
  trap 'rm -rf "$NEW"' EXIT
  cp -R "$CX_VENDOR" "$NEW/codex"
  if [ -n "$(find "$NEW/codex" ! -type f ! -type d)" ]; then fail "$CX_VENDOR holds links, so it is not copied"; fi
  chown -R root:wheel "$NEW/codex"
  chmod -R 755 "$NEW/codex"
  rm -rf "$CX_LIB"
  mv "$NEW/codex" "$CX_LIB"
  rm -rf "$NEW"
  trap - EXIT
  copy_for_operator <(printf '#!/bin/sh\nexec %s "$@"\n' "$CX_LIB/bin/codex") "$OP_HOME/.local/bin/codex"
fi

# 6. A venv for the harness MCP server, which runs from the repo as this user. Made again when its Python finds
#    no pip: half made, or its Python was replaced by another.
if ! as_operator "$OP_HOME/mcp-venv/bin/python" -I -c 'import pip' 2>/dev/null; then
  as_operator "$PYTHON" -I -m venv --clear "$OP_HOME/mcp-venv"
fi
as_operator "$OP_HOME/mcp-venv/bin/python" -I -m pip install --quiet --disable-pip-version-check httpx==0.28.1 websockets==17.3

# 7. The operator files directory (the owner writes, the group reads) and the Operator's own git repos (it
#    writes, the group reads). A new file takes its folder's group on macOS. The owner joins the group.
install -d -o "$OWNER" -g "$OP_USER" -m 2750 "$OP_FILES"
install -d -o "$OP_USER" -g "$OP_USER" -m 2750 "$REPOS"
if ! dseditgroup -o checkmember -m "$OWNER" "$OP_USER" >/dev/null 2>&1; then
  dseditgroup -o edit -a "$OWNER" -t user "$OP_USER"
  dscacheutil -flushcache
fi
if ! as_operator "$GIT_DIR/git" config --global --get user.name >/dev/null; then
  as_operator "$GIT_DIR/git" config --global user.name "TeamAI Operator"
fi
if ! as_operator "$GIT_DIR/git" config --global --get user.email >/dev/null; then
  as_operator "$GIT_DIR/git" config --global user.email harness-operator@localhost
fi

# 8. Close the workflows, the data and the .env, as the owner. Also to the group: on a Mac that is usually
#    staff, which every person's account is in.
as_owner() { (cd / && sudo -u "$OWNER" -H "$@"); }
as_owner /bin/sh -c 'umask 077; mkdir -p "$1/data" && chmod go-rwx "$1/workflows" "$1/data" && if [ -e "$1/.env" ]; then chmod go-rwx "$1/.env"; fi' sh "$REPO"

# 8b. The Operator can read the MCP server's code and none of what is the owner's.
as_operator /bin/test -r "$REPO/backend/app/operator/mcp_server.py" \
  || fail "$OP_USER cannot read $REPO/backend/app/operator/mcp_server.py: TeamAI must be in a folder that every user can open, such as /opt/teamai"
closed() {
  if [ ! -e "$1" ]; then echo "note: $1 does not exist yet (the backend creates it); not checked"; return 0; fi
  if as_operator /bin/test -r "$1" || as_operator /bin/test -w "$1"; then fail "$OP_USER can read or change $1"; fi
  if [ -d "$1" ] && as_operator /bin/test -x "$1"; then fail "$OP_USER can enter $1"; fi
}
closed "$REPO/workflows"
closed "$REPO/data"
if [ -e "$REPO/.env" ]; then closed "$REPO/.env"; fi
closed "$OWNER_HOME/.config/harness/owner_token"
closed "${HARNESS_TICKETS_DIR:-$OWNER_HOME/.local/share/harness/tickets}"
# The owner's session has their keychain open, and a program of the Operator may be in that session: whoever can
# read the file then gets passwords out of it, such as Claude Code's own login.
for FILE in "$OWNER_HOME/Library/Keychains" "$OWNER_HOME/Library/Keychains/login.keychain-db"; do
  if [ -e "$FILE" ] && as_operator /bin/test -r "$FILE"; then
    fail "$OP_USER can read the passwords of $OWNER in $FILE. Close it as $OWNER with: chmod 700 ~/Library ~/Library/Keychains"
  fi
done
if as_operator /bin/test -x "$OWNER_HOME"; then
  echo "note: $OWNER_HOME is open to every user of this Mac, so the Operator can read each file in it that is not private itself. To close it: chmod 700 $OWNER_HOME"
fi

# The owner, as a member of the group, can read the repos, and the home only when asked, never the logins.
as_member() { (cd / && sudo -u "$OWNER" -g "$OP_USER" "$@"); }
if [ "$OWNER_READS_HOME" -eq 1 ]; then
  as_member /bin/test -r "$OP_HOME" || fail "$OWNER cannot read $OP_HOME"
  for LOGIN in "$OP_HOME/.claude/.credentials.json" "$OP_HOME/.codex/auth.json"; do
    if as_member /bin/test -r "$LOGIN"; then fail "$OWNER can read $LOGIN"; fi
  done
elif as_member /bin/test -x "$OP_HOME"; then
  fail "$OWNER can enter $OP_HOME"
fi
if ! as_member /bin/test -x "$REPOS" || ! as_member /bin/test -r "$REPOS"; then fail "$OWNER cannot read $REPOS"; fi

# 9. The sudo rules, checked before they are moved into place (sudo skips names with a dot).
TMP="$(mktemp /private/etc/sudoers.d/.harness-operator.XXXXXX)"
trap 'rm -f "$TMP"' EXIT
sudoers_text >"$TMP"
chown root:wheel "$TMP"
chmod 440 "$TMP"
visudo -cf "$TMP" >/dev/null || fail "the sudo rule is not valid: nothing was put in place"
mv -f "$TMP" "$SUDOERS"
if ! sudo -l -U "$OWNER" 2>/dev/null | grep -F "($OP_USER) NOPASSWD:" >/dev/null; then
  fail "the sudo rule has no effect: does /etc/sudoers still have the line '#includedir /private/etc/sudoers.d'?"
fi

# 10. What is left for the owner.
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
Then restart the backend. Clone one of the operator's repos with:

git clone --upload-pack='sudo -n -u $OP_USER $GIT_DIR/git-upload-pack' \\
  -c remote.origin.uploadpack='sudo -n -u $OP_USER $GIT_DIR/git-upload-pack' \\
  file://$REPOS/<name> ~/<where you keep it>
DONE
