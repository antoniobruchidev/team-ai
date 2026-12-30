#!/bin/bash
# The Mac's counterpart of setup-operator-user.sh: creates the hidden harness-operator user that the backend
# always runs the Operator as (Start is refused without it), and the sudo rule that lets the owner start it, in a
# session of its own outside the owner's desktop, and kill it. Idempotent: run it again after a Claude Code update to copy the new binary. For macOS 15 and later.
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
# - Nothing of the Operator's own starts in the session of the person who runs this: see launcher_text.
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
BIN=$BASE/bin
RUN=$BIN/run-as-operator
PROFILE=$BIN/operator.sb
CRON_TABS=/private/var/at/tabs
CRON_DENY=/private/var/at/cron.deny
AT_DENY=/private/var/at/at.deny
SSHD_DENY=/private/etc/ssh/sshd_config.d/010-teamai-operator.conf
SUDOERS=/private/etc/sudoers.d/harness-operator
RECORD=/private/var/db/teamai-operator.record
OWNER="${SUDO_USER:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
CODEX_CHECKED="$REPO/scripts/macos/codex-checked.txt" # beside this script, whatever --repo says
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

# Only a Codex that was checked on Macs (see profile_text: it may leave the profile). The person's own program says its
# version, as the person. Start asks again, so another one put in its place meanwhile does not run either.
check_codex_version() { # check_codex_version VENDOR-FOLDER
  local checked found newest
  checked="$(awk 'NF && $1 !~ /^#/ { print $1 }' "$CODEX_CHECKED" 2>/dev/null || true)"
  [ -n "$checked" ] || fail "the list of the Codex versions that were checked on a Mac, $CODEX_CHECKED, is missing or empty: get TeamAI again. Nothing was changed."
  newest="${checked##*$'\n'}"
  found="$(as_owner "$1/bin/codex" --version </dev/null 2>/dev/null | awk '$1 == "codex-cli" { print $2 }' || true)"
  [ -n "$found" ] || fail "$1/bin/codex does not say its version. Install one that was checked on a Mac: npm install -g @openai/codex@$newest. Nothing was changed."
  if ! grep -F -x -e "$found" >/dev/null <<<"$checked"; then
    fail "Codex $found was not checked on a Mac, so it is not set up. Install one that was, and run this again: npm install -g @openai/codex@$newest. Nothing was changed."
  fi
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

# The way into the Operator's session: root's program, which nobody else can change, and the only one that the
# owner may run as root. A program started from the owner's desktop session (Aqua) is in that session, whatever
# its user: it reads the clipboard and the screen, and what it opens there, or gives to launchd, runs as the owner.
# So each program of the Operator starts in the Mach namespace and the audit session of its own user, which only
# root can enter (launchctl asuser). It starts four programs and nothing else, as the Operator, and passes the
# arguments on without reading them. When it is not in that session it starts nothing.
launcher_text() {
  cat <<LAUNCHER
#!/bin/bash -p
# Written by TeamAI's scripts/setup-operator-user-macos.sh: starts a program of the Operator in the Operator's own
# session, outside the desktop of the person who uses this Mac.
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
if [ "\$EUID" -ne 0 ]; then echo "run this with sudo" >&2; exit 1; fi
INSIDE=0
if [ "\${1-}" = --inside ]; then INSIDE=1; shift; fi
case "\${1-}" in
  claude|codex|opencode) PROGRAM="$OP_HOME/.local/bin/\$1" ;;
  git-upload-pack) PROGRAM="$GIT_DIR/git-upload-pack" ;;
  *) echo "usage: sudo $RUN claude|codex|opencode|git-upload-pack [ARGUMENT...]" >&2; exit 2 ;;
esac
if [ "\$INSIDE" -eq 0 ]; then exec /bin/launchctl asuser $OP_ID "$RUN" --inside "\$@"; fi
if [ "\$(/bin/launchctl manageruid 2>/dev/null)" != $OP_ID ]; then
  echo "macOS did not open the session of $OP_USER, so nothing was started" >&2; exit 1
fi
shift
# A folder that is closed to the Operator, such as the home where a terminal starts, stops its programs.
/usr/bin/sudo -n -u $OP_USER -- /bin/sh -c 'pwd -P && [ -r . ] && [ -x . ]' >/dev/null 2>&1 </dev/null || cd "$OP_HOME"
exec /usr/bin/sudo -n -H -u $OP_USER -- /usr/bin/env SHELL=/bin/bash /usr/bin/sandbox-exec -f "$PROFILE" "\$PROGRAM" "\$@"
LAUNCHER
}

# What a session of its own leaves open: macOS shows an alert for every program of the Mac, with any text, a field
# to type in, and the answer for the program that asked. So each program of the Operator runs under this profile of
# macOS, and so does all that it starts. It reaches no alert service, and has launchd start nothing for it, no job
# and no XPC service out of an app of its own: that would run outside the profile.
# macOS allows no sandbox in a sandbox, and Codex makes one for each command. So Codex's own binary, which is
# root's, may start sandbox-exec outside this profile: Codex's sandbox lets a program reach only the services that it
# names, and the alerts are not among them. No other program may, and Codex loads no library but macOS's, or one of
# the Operator would do it in its name. Sound, Bluetooth and printers reach the person too, and are the system's, not
# the session's: the profile closes them. ps and top are setuid programs, which macOS otherwise stops in every sandbox.
profile_text() {
  cat <<PROFILE
(version 1)
(allow default)
(deny mach-lookup (global-name "com.apple.UNCUserNotification") (xpc-service-name-prefix ""))
(deny mach-lookup (global-name-prefix "com.apple.audio.") (global-name-prefix "com.apple.server.bluetooth") (global-name-prefix "com.apple.bluetooth"))
(deny network-outbound (literal "/private/var/run/cupsd"))
(deny job-creation)
(allow process-exec* (with no-sandbox) (literal "/bin/ps") (literal "/usr/bin/top"))
(deny process-exec* (literal "/usr/bin/sandbox-exec"))
(allow process-exec* (with no-sandbox) (require-all (literal "/usr/bin/sandbox-exec") (process-path "$CX_LIB/bin/codex")))
(deny file-map-executable (require-all (process-path "$CX_LIB/bin/codex") (require-not (require-any
  (subpath "$CX_LIB") (subpath "/usr/lib") (subpath "/System/Library") (subpath "/System/Cryptexes")
  (subpath "/System/Volumes/Preboot/Cryptexes") (subpath "/Library/Apple") (subpath "/usr/libexec/rosetta") (subpath "/private/var/db/oah")))))
PROFILE
}

# macOS lets SSH_AUTH_SOCK through sudo by default; the Operator is not told where the owner's SSH agent listens.
# use_pty, the default only from sudo 1.9.14 on (some macOS 15 have 1.9.13), gives the Operator's programs a
# terminal of their own: in the owner's, as at the sign-in, one could type a command that the owner's shell runs.
pty_text() { echo "Defaults>$OP_USER env_keep -= \"SSH_AUTH_SOCK\", use_pty"; }

# The sudo rules as text. No program of the Operator's own is in them, and no wildcard: every environment name is
# listed literally, once for the way into the launcher and once for the way from it to the program.
sudoers_text() {
  local codex="HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN"
  local opencode="OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME"
  echo "$OWNER ALL=(root) NOPASSWD: $RUN"
  echo "$OWNER ALL=($OP_USER) NOPASSWD: /bin/kill"
  pty_text
  echo "Defaults!$RUN env_keep -= \"SSH_AUTH_SOCK\""
  if with_opencode; then
    echo "Defaults!$RUN env_keep += \"$opencode\""
    echo "Defaults!$OP_HOME/.local/bin/opencode env_keep += \"$opencode\""
  fi
  if with_codex; then
    echo "Defaults!$RUN env_keep += \"$codex\""
    echo "Defaults!$OP_HOME/.local/bin/codex env_keep += \"$codex\""
  fi
}

# put_program FILE MODE: root's file in $BIN is stdin's, in one step.
put_program() {
  cat >"$BIN/.new"
  chown root:wheel "$BIN/.new"
  chmod "$2" "$BIN/.new"
  mv -f "$BIN/.new" "$1"
}

# Puts the rule that it reads in place, after visudo found it valid (sudo skips names with a dot).
put_rule() {
  local tmp
  tmp="$(mktemp /private/etc/sudoers.d/.harness-operator.XXXXXX)"
  cat >"$tmp"
  chown root:wheel "$tmp"
  chmod 440 "$tmp"
  if ! visudo -cf "$tmp" >/dev/null; then rm -f "$tmp"; fail "the sudo rule is not valid: nothing was put in place"; fi
  mv -f "$tmp" "$SUDOERS"
}

if [ "$PRINT_SUDOERS" -eq 1 ]; then
  OWNER="${OWNER:-owner}"
  check_owner
  if [ -n "$CODEX_SRC" ]; then resolve_codex_vendor "$CODEX_SRC" >/dev/null || exit 1; fi
  require_a_tool
  sudoers_text
  exit 0
fi

as_owner() { (cd / && sudo -u "$OWNER" -H "$@"); }

# In the Operator's own session, and from /, not from the folder of the start: a program that begins in it can read
# what is open there, also when the folders above are closed. So every path given to it is a whole one.
in_its_session() { (cd / && launchctl asuser "$OP_ID" sudo -n -u "$OP_USER" -H "$@"); }
# And under its profile, as the launcher does it: what is in its home may be its own work.
as_operator() { in_its_session /usr/bin/sandbox-exec -f "$PROFILE" "$@"; }

# can AS -r|-w|-x PATH: whether a user may do that. The program says it in a word. An exit status alone is no
# answer: sudo's own failures have it too, and the Operator can kill what runs as its user.
can() {
  local answer=""
  answer="$("$1" /bin/sh -c '[ "$1" "$2" ]; case $? in 0) echo yes ;; 1) echo no ;; *) exit 1 ;; esac' sh "$2" "$3" </dev/null)" || answer=""
  case "$answer" in
    yes) return 0 ;;
    no) return 1 ;;
    *) fail "cannot tell whether $3 is open to others: run this again" ;;
  esac
}

folders_of_operator() { as_operator /bin/sh -c 'umask 022; mkdir -p "$@" && chmod 755 "$@"' sh "$@"; }

# copy_for_operator PROGRAM TARGET: root only opens PROGRAM, in the owner's home. The last step is one rename,
# which takes the place of a link instead of following it, and fails on a folder.
copy_for_operator() {
  as_operator /bin/sh -c 'umask 077; rm -f "$1.new" && cat >"$1.new" && chmod 755 "$1.new"' sh "$2" <"$1"
  as_operator "$PYTHON" -I -c 'import os, sys; os.replace(sys.argv[1] + ".new", sys.argv[1])' "$2"
}

# --- the folders around: root's, and nobody else can put a link in them or change them, also not by an ACL
acl_opens() { # whether the access list of $1 lets anybody change it, in whatever way
  local list
  list="$(ls -lde "$1")" || fail "cannot read the access list of $1: run this again"
  grep -E '^ *[0-9]+: .* allow .*(write|append|delete|add_|chown)' >/dev/null <<<"$list"
}

root_only() { # root_only FOLDER [OWNER]: OWNER is the uid that macOS itself gives FOLDER, when that is not root's
  local mode owner="${2:-0}"
  if [ -L "$1" ] || [ ! -d "$1" ]; then fail "$1 is not a folder"; fi
  mode="$(stat -f '%u %Lp' "$1")"
  case "$mode" in
    "$owner "*[2367]|"$owner "*[2367]?) fail "others than root can write in $1: the Operator is not set up there" ;;
    "$owner "*) ;;
    *) fail "$1 is not root's: the Operator is not set up there" ;;
  esac
  if acl_opens "$1"; then
    fail "the access list of $1 lets others than root change it (ls -lde $1): the Operator is not set up there"
  fi
}

check_folders() {
  local dir
  for dir in /private /private/var /private/var/db /private/etc /private/etc/sudoers.d; do root_only "$dir"; done
  root_only /private/var/at 1 # of the system's user daemon
  for dir in /private/etc/ssh "${SSHD_DENY%/*}"; do if [ -e "$dir" ] || [ -L "$dir" ]; then root_only "$dir"; fi; done
  for dir in "$LIB" "$BASE" "$BIN"; do
    if [ -e "$dir" ] || [ -L "$dir" ]; then root_only "$dir"; fi
  done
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

# --- the other ways to start something as the Operator
# A job of cron or at, and a login over ssh with a key that the Operator puts in its own home, do not pass the
# launcher. The job is in the system's session, from where a program can take pictures of the screen; the login has
# a session of its own, but not the profile, so it could show alerts. The lists and the line for sshd name only our
# user, so for everybody else nothing changes.
remove_table() { # of cron, for a user who is on the list
  if [ ! -e "$CRON_TABS/$OP_USER" ]; then return 0; fi
  rm -f "$CRON_TABS/$OP_USER" && sleep 1.1 && touch "$CRON_TABS" \
    || fail "macOS did not let this program remove $CRON_TABS/$OP_USER. Allow your terminal app in System Settings > Privacy & Security > Full Disk Access, then run this again."
}

close_other_starts() {
  local list
  # Before the lists: crontab refuses the table of a user who is on them, also to root. cron looks at the time of
  # its folder, in seconds: a table that goes within the second in which cron read it would still run. So the folder
  # changes once more, a second later.
  if crontab -u "$OP_USER" -r >/dev/null 2>&1 </dev/null; then
    sleep 1.1
    crontab -u "$OP_USER" /dev/null >/dev/null 2>&1 </dev/null || true
    crontab -u "$OP_USER" -r >/dev/null 2>&1 </dev/null || true
  fi
  for list in "$CRON_DENY" "$AT_DENY"; do
    if [ -L "$list" ] || { [ -e "$list" ] && [ ! -f "$list" ]; }; then fail "$list is not a file: the Operator is not set up"; fi
    # Without a list only root may use cron or at: one of ours would open it to everybody else.
    if [ ! -e "$list" ]; then continue; fi
    if grep -F -x "$OP_USER" "$list" >/dev/null; then continue; fi
    if [ -s "$list" ] && [ -n "$(tail -c 1 "$list")" ]; then echo >>"$list"; fi # its last line has no end
    echo "$OP_USER" >>"$list" \
      || fail "macOS did not let this program write $list. Allow your terminal app in System Settings > Privacy & Security > Full Disk Access, then run this again."
  done
  remove_table # one that was put back before the lists
}

# A login over ssh is closed twice. The user's shell is /usr/bin/false, which sshd starts for each login, command and
# file transfer, whatever its settings are and also when Remote Login is turned on later; the launcher does not need
# it. And sshd is told to refuse the user, which its settings may leave unread: so sshd itself is asked.
close_ssh() {
  local key answer
  if [ "$(value Users UserShell)" != /usr/bin/false ]; then
    fail "macOS did not close the login of $OP_USER: over SSH it could start programs outside its profile. Not set up. Turn Remote Login off in System Settings > General > Sharing, then run this again."
  fi
  if [ ! -d "${SSHD_DENY%/*}" ]; then return 0; fi
  printf '%s\n' "# TeamAI: its Operator does not sign in to this Mac (scripts/setup-operator-user-macos.sh)" "DenyUsers $OP_USER" >"$SSHD_DENY"
  # With a key made for the question: before Remote Login was ever on, there is none.
  key="$(mktemp -d /private/var/root/.teamai-ssh.XXXXXX)"
  ssh-keygen -q -t ed25519 -N "" -f "$key/key" </dev/null
  if ! /usr/sbin/sshd -t -h "$key/key" >/dev/null 2>&1 </dev/null; then
    rm -f "$SSHD_DENY"
    echo "note: sshd finds a fault in its settings (sudo sshd -t), so nothing was added to them. A login of $OP_USER starts nothing: its shell is /usr/bin/false."
  else
    answer="$(/usr/sbin/sshd -T -h "$key/key" -C "user=$OP_USER,host=localhost,addr=127.0.0.1" 2>/dev/null </dev/null || true)"
    if ! printf '%s\n' "$answer" | awk -v user="$OP_USER" 'tolower($1) == "denyusers" { for (i = 2; i <= NF; i++) if ($i == user) found = 1 } END { exit !found }'; then
      echo "note: sshd does not read $SSHD_DENY. A login of $OP_USER starts nothing all the same: its shell is /usr/bin/false. To refuse it at once, add this line to /etc/ssh/sshd_config: DenyUsers $OP_USER"
    fi
  fi
  rm -rf "$key"
}

open_other_starts() { # the lists are again as they were found
  local list rest
  for list in "$CRON_DENY" "$AT_DENY"; do
    if [ -L "$list" ] || [ ! -f "$list" ]; then continue; fi
    if ! grep -F -x "$OP_USER" "$list" >/dev/null; then continue; fi
    rest="$(grep -v -F -x "$OP_USER" "$list" || true)"
    if [ -n "$rest" ]; then printf '%s\n' "$rest" >"$list"; else : >"$list"; fi
  done
}

# --- the given Python

# Every folder that macOS goes through to PATH, and PATH itself, one per line: also the folders that hold a link on
# the way, whose owner decides where the link leads.
way_to() {
  local rest="$1" at="" part target links=0
  echo /
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    case "$rest" in */*) rest="${rest#*/}" ;; *) rest="" ;; esac
    case "$part" in
      ''|.) continue ;;
      ..) at="${at%/*}"; continue ;;
    esac
    if [ -L "$at/$part" ]; then
      links=$((links + 1))
      if [ "$links" -gt 40 ]; then return 1; fi
      target="$(readlink "$at/$part")"
      case "$target" in /*) at="" ;; esac
      rest="$target/$rest"
      continue
    fi
    at="$at/$part"
    [ -e "$at" ] || return 1
    printf '%s\n' "$at"
  done
}

# Whether the Operator can change PATH: write it, or do some of that by an access list (test -w means all of it),
# or give itself the right to because it is the Operator's own.
can_change() {
  local owner
  owner="$(stat -f %Su "$1")" || fail "cannot tell whose $1 is: run this again"
  if [ "$owner" = "$OP_USER" ] || acl_opens "$1"; then return 0; fi
  can as_operator -w "$1"
}

# One thing that the Operator can change in the folder $1, by owner, group or mode. An ACL is asked about one by one.
# A look that fails is no answer.
open_below() {
  local groups=() ids id path found
  ids="$(id -G "$OP_USER")" || fail "cannot tell which groups $OP_USER is in: run this again"
  for id in $ids; do groups+=(-o -group "$id" -perm -0020); done
  found="$(find "$1" ! -type l \( -user "$OP_USER" -o -perm -0002 "${groups[@]}" \) -print)" || fail "cannot look through $1: run this again"
  if [ -n "$found" ]; then printf '%s\n' "${found%%$'\n'*}"; return 0; fi
  found="$(find "$1" ! -type l -acl -print)" || fail "cannot look through $1: run this again"
  while IFS= read -r path; do
    if [ -n "$path" ] && acl_opens "$path"; then printf '%s\n' "$path"; return 0; fi
  done <<<"$found"
}

# The Operator's tools run on it for the owner, and this script runs it too. So nothing of it may be changeable by
# the Operator: each folder on the way of each link to it, the program, and its standard library.
check_python() {
  local path part way told open
  way="$(way_to "$PYTHON")" || fail "no Python at $PYTHON"
  while IFS= read -r path; do
    if can_change "$path"; then fail "$OP_USER can change $path, which $PYTHON is in"; fi
  done <<<"$way"
  told="$(as_operator "$PYTHON" -I -c 'import sys, ensurepip, os, sysconfig
if sys.version_info < (3, 11): sys.exit(1)
paths = [sys.base_prefix, sysconfig.get_config_var("LIBDIR") or sys.base_prefix] + [sysconfig.get_path(n, vars={"base": sys.base_prefix, "installed_base": sys.base_prefix, "platbase": sys.base_exec_prefix, "installed_platbase": sys.base_exec_prefix}) for n in ("stdlib", "platstdlib")]
print("\n".join(os.path.realpath(p) for p in dict.fromkeys(paths) if os.path.isdir(p)))')" \
    || fail "$OP_USER cannot use $PYTHON: it must be a whole Python 3.11 or later, in folders that every user can open"
  while IFS= read -r part; do
    way="$(way_to "$part")" || fail "$PYTHON is not whole: no $part"
    while IFS= read -r path; do
      if can_change "$path"; then fail "$OP_USER can change $path, which $PYTHON uses"; fi
    done <<<"$way"
    if [ -e "$part/os.py" ] || [ -e "$part/lib-dynload" ]; then # the standard library: all of it
      open="$(open_below "$part")" || exit 1 # it has said why
      if [ -n "$open" ]; then fail "$OP_USER can change $open, which $PYTHON uses"; fi
      continue
    fi
    for path in "$part"/*; do # beside it: its shared library
      if [ -e "$path" ] && can_change "$path"; then fail "$OP_USER can change $path, which $PYTHON uses"; fi
    done
  done <<<"$told"
}

# --- uninstall

# Everything that runs as the Operator's user, and what could start it again.
stop_operator() { # stop_operator UID
  launchctl bootout "user/$1" >/dev/null 2>&1 || true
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

# What an uninstall that was killed in remove_folder left in FOLDER: only a real folder of root's that nobody else can
# enter, as mktemp made it, and only where nobody but root could have put something else in its place.
remove_leftovers() { # remove_leftovers FOLDER...
  local folder gone owner mode tries
  for folder in "$@"; do
    if [ -L "$folder" ] || [ ! -d "$folder" ]; then continue; fi
    read -r owner mode <<<"$(stat -f '%u %Lp' "$folder")"
    if [ "$owner" != 0 ] || [ $((8#$mode & 8#22)) -ne 0 ]; then continue; fi
    for gone in "$folder"/.teamai-gone.??????; do
      if [ -L "$gone" ] || [ ! -d "$gone" ] || [ "$(stat -f '%u %Lp' "$gone")" != "0 700" ]; then continue; fi
      # What the killed one started may still be removing it: a file that goes meanwhile is no error.
      for tries in 1 2 3 4 5; do
        chflags -R nouchg,nouappnd "$gone" 2>/dev/null || true
        rm -rf "$gone" 2>/dev/null || true
        if [ ! -e "$gone" ]; then break; fi
        if [ "$tries" -eq 5 ]; then fail "$gone, left by an uninstall that was cut off, cannot be removed: run this again"; fi
        sleep 1
      done
    done
  done
}

# Disk images and other volumes in the Operator's folders, or that it mounted elsewhere: one path per line.
mounts_of_operator() {
  local line path
  mount | while IFS= read -r line; do
    path="${line#* on }"
    path="${path% (*}"
    case "$path/" in
      "$OP_HOME"/*|"$OP_FILES"/*|"$REPOS"/*|"$CX_LIB"/*) printf '%s\n' "$path"; continue ;;
    esac
    case "${line##* (}" in # what macOS says of the volume: "apfs, local, mounted by NAME)"
      *", mounted by $OP_USER)"|*", mounted by $OP_USER,"*) printf '%s\n' "$path" ;;
    esac
  done
}

unmount_operator() { # a volume in a folder stops rm, or would be emptied by it
  local path tries=0
  while [ -n "$(mounts_of_operator)" ]; do
    if [ "$tries" -ge 20 ]; then fail "a disk of $OP_USER is still mounted: $(mounts_of_operator | head -1). Eject it, then run this again."; fi
    mounts_of_operator | while IFS= read -r path; do
      # The path as the kernel has it, with no link in it that would lead to another volume.
      if [ "$(cd "$path" 2>/dev/null && pwd -P)" = "$path" ]; then
        hdiutil detach -force "$path" >/dev/null 2>&1 || umount -f "$path" >/dev/null 2>&1 || true
      fi
    done
    tries=$((tries + 1))
    if [ "$tries" -gt 1 ]; then sleep 0.5; fi
  done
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
  check_folders
  local folder uid temporary=""
  if [ "$DELETE_WORK" -eq 0 ]; then
    for folder in "$REPOS" "$OP_FILES"; do
      if [ -d "$folder" ] && [ -n "$(ls -A "$folder")" ]; then
        fail "$folder holds the Operators' work: copy what you want to keep, then run this again with --delete-work. Nothing was changed."
      fi
    done
  fi
  uid="$(value Users UniqueID)"
  rm -f "$SUDOERS"
  if [ -n "$uid" ]; then
    # Its folder for temporary files, which macOS makes. Its uid may be given to another user later.
    OP_ID="$uid"
    temporary="$(in_its_session /usr/bin/getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
    temporary="$(cd "${temporary:-/}/.." 2>/dev/null && pwd -P || true)"
    remove_table
    stop_operator "$uid"
    remove_table # one that it put back meanwhile
    find /private/var/at/jobs -type f -user "$uid" -delete 2>/dev/null || true
    unmount_operator
    if [[ "$temporary" =~ ^/private/var/folders/[^/]+/[^/]+$ ]] && [ "$(stat -f %u "$temporary")" = "$uid" ]; then
      remove_folder "$temporary"
    fi
  fi
  for folder in "$OP_HOME" "$OP_FILES" "$REPOS" "$CX_LIB" "$BIN"; do remove_folder "$folder"; done
  local kind
  for kind in Users Groups; do
    if exists "$kind"; then dscl . -delete "/$kind/$OP_USER" || true; fi
    if exists "$kind"; then
      fail "macOS did not let this program delete $OP_USER from its $kind. Allow your terminal app in System Settings > Privacy & Security > Full Disk Access, then run this again."
    fi
  done
  open_other_starts
  rm -f "$SSHD_DENY"
  rm -rf "$BASE"/.codex.*
  remove_leftovers "$BASE" "$LIB" /private/var/folders/*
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
if [ -n "$CODEX_SRC" ]; then CX_VENDOR="$(resolve_codex_vendor "$CODEX_SRC")" || exit 1; check_codex_version "$CX_VENDOR"; fi

# 2. The folders around: root's, and nobody else can put a link in them.
check_folders
if ! read_record; then
  for THERE in "$OP_HOME" "$OP_FILES" "$REPOS" "$CX_LIB" "$BIN" "$SUDOERS"; do
    if [ -e "$THERE" ] || [ -L "$THERE" ]; then fail "$THERE is there but this script did not make it: nothing was changed"; fi
  done
  USER_GUID="$(uuidgen)" GROUP_GUID="$(uuidgen)"
  if [ ! -e "$LIB" ]; then MADE_LIB=1; fi
  if [ ! -e "$BASE" ]; then MADE_BASE=1; fi
  check_ours
  write_record
fi
check_ours
for DIR in "$LIB" "$BASE" "$BIN"; do
  if [ ! -e "$DIR" ] && [ ! -L "$DIR" ]; then mkdir -m 755 "$DIR"; fi
done
check_folders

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
dscl . -create "/Users/$OP_USER" UserShell /usr/bin/false # what sshd would start: see close_ssh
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

#    Its own session, and its own terminal, before anything runs as it: what is left of its home after an
#    uninstall may have been changed by it. The whole rule follows at the end.
if [ "$(launchctl asuser "$OP_ID" launchctl manageruid 2>/dev/null)" != "$OP_ID" ]; then
  fail "macOS does not open a session of its own for $OP_USER, so its programs could act as $OWNER: not set up"
fi
if [ ! -e "$SUDOERS" ]; then pty_text | put_rule; fi
profile_text | put_program "$PROFILE" 644

close_other_starts
close_ssh
# Asked with a table, an empty one: without any list macOS refuses only that, and answers -l as if all was allowed.
if ! (in_its_session /usr/bin/crontab /dev/null </dev/null 2>&1 || true) | grep -F "not allowed" >/dev/null; then
  crontab -u "$OP_USER" -r >/dev/null 2>&1 </dev/null || true
  fail "macOS still lets $OP_USER make jobs for cron, which would run outside its session: is it in /private/var/at/cron.allow?"
fi
if ! (in_its_session /usr/bin/at -l </dev/null 2>&1 || true) | grep -F "permission" >/dev/null; then
  fail "macOS still lets $OP_USER make jobs for at, which would run outside its session: is it in /private/var/at/at.allow?"
fi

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

# 4. The Python for the MCP server, tried as the Operator only, and closed to it.
check_python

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

# 5c. The way into the Operator's session.
launcher_text | put_program "$RUN" 755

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
#    The .env is made, empty, when it is not there: one that an editor makes later is open to every user. It is not
#    made through a link that leads to nothing: that would put a file in a place that nobody has looked at.
close_owners_files() {
  if as_owner /bin/test -L "$1/.env" && ! as_owner /bin/test -e "$1/.env"; then
    fail "$1/.env is a link that leads to nothing: remove it, or make the file that it leads to, and run this again"
  fi
  as_owner /bin/sh -c 'umask 077; set -C; mkdir -p "$1/data" && { [ -e "$1/.env" ] || : >"$1/.env"; } && chmod go-rwx "$1/workflows" "$1/data" "$1/.env"' sh "$1"
}
close_owners_files "$REPO"

# 8b. The Operator can read the MCP server's code and none of what is the owner's.
can as_operator -r "$REPO/backend/app/operator/mcp_server.py" \
  || fail "$OP_USER cannot read $REPO/backend/app/operator/mcp_server.py: TeamAI must be in a folder that every user can open, such as /opt/teamai"
closed() {
  if [ -L "$1" ] && [ ! -e "$1" ]; then fail "$1 is a link that leads to nothing: what is put there later would not be checked"; fi
  if [ ! -e "$1" ]; then echo "note: $1 does not exist yet (the backend creates it); not checked"; return 0; fi
  if can as_operator -r "$1" || can_change "$1"; then fail "$OP_USER can read or change $1"; fi
  if [ -d "$1" ] && can as_operator -x "$1"; then fail "$OP_USER can enter $1"; fi
}
closed "$REPO/workflows"
closed "$REPO/data"
closed "$REPO/.env"
closed "$OWNER_HOME/.config/harness/owner_token"
closed "${HARNESS_TICKETS_DIR:-$OWNER_HOME/.local/share/harness/tickets}"
# The owner's session has their keychain open, and a program of the Operator may be in that session: whoever can
# read the file then gets passwords out of it, such as Claude Code's own login.
for FILE in "$OWNER_HOME/Library/Keychains" "$OWNER_HOME/Library/Keychains/login.keychain-db"; do
  if [ -e "$FILE" ] && can as_operator -r "$FILE"; then
    fail "$OP_USER can read the passwords of $OWNER in $FILE. Close it as $OWNER with: chmod 700 ~/Library ~/Library/Keychains"
  fi
done
if can as_operator -x "$OWNER_HOME"; then
  echo "note: $OWNER_HOME is open to every user of this Mac, so the Operator can read each file in it that is not private itself. To close it: chmod 700 $OWNER_HOME"
fi

# The owner, as a member of the group, can read the repos, and the home only when asked, never the logins.
as_member() { (cd / && sudo -u "$OWNER" -g "$OP_USER" "$@"); }
if [ "$OWNER_READS_HOME" -eq 1 ]; then
  can as_member -r "$OP_HOME" || fail "$OWNER cannot read $OP_HOME"
  for LOGIN in "$OP_HOME/.claude/.credentials.json" "$OP_HOME/.codex/auth.json"; do
    if can as_member -r "$LOGIN"; then fail "$OWNER can read $LOGIN"; fi
  done
elif can as_member -x "$OP_HOME"; then
  fail "$OWNER can enter $OP_HOME"
fi
if ! can as_member -x "$REPOS" || ! can as_member -r "$REPOS"; then fail "$OWNER cannot read $REPOS"; fi

# 9. The sudo rules.
sudoers_text | put_rule
if ! sudo -l -U "$OWNER" 2>/dev/null | grep -F "(root) NOPASSWD: $RUN" >/dev/null; then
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

sudo $RUN claude
then /login

DONE
fi
if with_codex; then
  cat <<DONE
To use Codex, sign the operator in once, by device code:

sudo $RUN codex login --device-auth

DONE
fi
cat <<DONE
Then restart the backend. Clone one of the operator's repos with:

git clone --upload-pack='sudo -n $RUN git-upload-pack' \\
  -c remote.origin.uploadpack='sudo -n $RUN git-upload-pack' \\
  file://$REPOS/<name> ~/<where you keep it>
DONE
