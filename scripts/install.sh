#!/usr/bin/env bash
# Installs or upgrades TeamAI:
#
#   curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash
#
# It checks the computer, installs missing system packages, downloads the release into /opt/teamai and
# makes its Python environment. Then it hands over to `python -m app.installer`, which sets up the rest.
# Run it as your normal user. It first checks that you may use sudo (`sudo -n true`, `sudo -v`). After that,
# every command that needs sudo is shown first and waits for your yes.
#
# Everything is in functions, called on the last line: a download cut short runs nothing.
# Questions use the terminal, because the pipe takes standard input.
set -euo pipefail

VERSION="0.3.90"
SOURCE="https://github.com/antoniobruchidev/team-ai"
COMMAND="curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash"
PACKAGES=(git curl ca-certificates python3 python3-venv bubblewrap passt nftables iproute2 dbus-user-session)
NEEDED_GB=2

say() { printf '%s\n' "$*"; }

die() { printf '\n%s\n' "$*" >&2; exit 1; }

# For a stop in the middle: what happened, then how to go on.
die_resumable() { die "$1
To continue, run the same command again:
  $COMMAND"; }

# must WHAT COMMAND...: WHAT is the sentence for when the command fails, which says itself why.
must() {
  local what="$1"
  shift
  "$@" || die_resumable "$what The reason is above."
}

# stop_if_killed STATUS: for a failure the script would otherwise work around. Ctrl-C can reach only
# the program that runs (sudo gives it a terminal of its own), and it means stop, not "that failed".
stop_if_killed() { [ "$1" -lt 128 ] || die_resumable "Stopped."; }

# --- where things are ---

# The tests run this script on a made-up computer: TEAMAI_TEST_ROOT is its root folder and
# TEAMAI_TEST_TTY its terminal. They count only when that folder holds a file named .teamai-test-root;
# otherwise the script stops, so a variable set by accident changes nothing.
set_places() {
  ROOT=""
  TTY=/dev/tty
  if [ -n "${TEAMAI_TEST_ROOT:-}${TEAMAI_TEST_TTY:-}" ]; then
    if [ -z "${TEAMAI_TEST_ROOT:-}" ] || [ ! -f "$TEAMAI_TEST_ROOT/.teamai-test-root" ]; then
      die "TEAMAI_TEST_ROOT and TEAMAI_TEST_TTY are only for TeamAI's own tests. Unset them and try again."
    fi
    ROOT="$TEAMAI_TEST_ROOT"
    TTY="${TEAMAI_TEST_TTY:-/dev/tty}"
  fi
  OPT="$ROOT/opt/teamai"
  PYTHON="$ROOT/usr/bin/python3" # the system's: the service and the Operator's user need that one
}

# --- the terminal ---

# Descriptor 3 reads answers, 4 writes questions.
open_terminal() {
  { exec 3<"$TTY" 4>>"$TTY"; } 2>/dev/null ||
    die "This installer asks questions, so it needs a terminal. Open one and run the command there."
}

# Two copies would undo each other's work. The lock is on the home folder, so nothing is written, and
# lasts as long as descriptor 9 is open: the next stage and `recover` keep it open. Other programs that
# could go on after this script get 9<&-, so that they never hold it.
allow_one_copy() {
  local status=0
  command -v flock >/dev/null || die "The installer needs the command flock, from the package util-linux. Install it and try again."
  { exec 9<"$HOME"; } 2>/dev/null || die "Your home folder, $HOME, cannot be read."
  flock -n 9 || status=$?
  stop_if_killed "$status"
  case "$status" in
    0) ;;
    1) die "The installer is already running in another terminal." ;;
    *) die "The installer could not make sure that it runs only once, so it stopped." ;;
  esac
}

# Enter, or a terminal that went away, is a no.
ask_yes() {
  local answer
  while :; do
    printf '%s [y/N] ' "$1" >&4
    IFS= read -r answer <&3 || return 1
    case "$answer" in
      [yY] | [yY][eE][sS]) return 0 ;;
      "" | [nN] | [nN][oO]) return 1 ;;
      *) printf 'Please answer y or n.\n' >&4 ;;
    esac
  done
}

# show_command WORD...: the command as one would type it.
show_command() {
  local line
  printf -v line ' %q' "$@"
  printf '   %s\n' "$line" >&4
}

# --- checks: nothing is changed here ---

at_least() { # at_least VERSION MINIMUM
  local status=0
  printf '%s\n%s\n' "$2" "$1" | LC_ALL=C.UTF-8 sort -V -C || status=$?
  stop_if_killed "$status"
  return "$status"
}

check_account() {
  local number
  number="$(id -u)" || die_resumable "Stopped."
  [ "$number" != 0 ] || die "Run this as your normal user, not as root. It asks before each step that needs sudo."
  ACCOUNT="$(id -un)" || die_resumable "Stopped."
  case "${HOME:-}" in
    /*) ;;
    *) die "HOME is not set, so the installer cannot tell where your files are." ;;
  esac
}

# Sets SYSTEM (its name), SYSTEM_ID and AUTOMATIC (yes when this script can install its packages).
read_system() {
  local line value id="" version=""
  SYSTEM="this Linux"
  SYSTEM_ID=""
  AUTOMATIC=no
  [ -r "$ROOT/etc/os-release" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    value="${line#*=}"
    value="${value#[\"\']}"
    value="${value%[\"\']}"
    case "$line" in
      ID=*) id="$value" ;;
      VERSION_ID=*) version="$value" ;;
      PRETTY_NAME=*) SYSTEM="$value" ;;
    esac
  done <"$ROOT/etc/os-release"
  SYSTEM_ID="$id"
  case "$id" in
    ubuntu) if [ -n "$version" ] && at_least "$version" 24.04; then AUTOMATIC=yes; fi ;;
    debian) if [ -n "$version" ] && at_least "$version" 12; then AUTOMATIC=yes; fi ;;
  esac
}

check_python() {
  local version
  if [ ! -x "$PYTHON" ]; then
    [ "$AUTOMATIC" = yes ] ||
      die "TeamAI needs Python 3.11 or newer at /usr/bin/python3, and there is none. Install it and try again."
    return 0 # installed with the other packages
  fi
  version="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" ||
    die "The system's Python, /usr/bin/python3, does not run."
  at_least "$version" 3.11 ||
    die "TeamAI needs Python 3.11 or newer. /usr/bin/python3 on $SYSTEM is $version, so TeamAI cannot run here."
}

check_computer() {
  local system machine
  system="$(uname -s)"
  [ "$system" = Linux ] || die "$system is not supported yet. TeamAI installs on Linux."
  systemctl --user show-environment >/dev/null 2>&1 ||
    die "TeamAI runs in the background through systemd, and your systemd user session does not answer.
Log in to this computer directly or over SSH, not with su. Containers, and WSL without systemd, are not supported."
  machine="$(uname -m)"
  case "$machine" in
    x86_64 | aarch64) ;;
    *) die "TeamAI needs a 64-bit Intel, AMD or ARM processor (x86_64 or aarch64). This one is $machine." ;;
  esac
  read_system
  check_python
}

# Whether something listens on port 7440 (1D10 in hexadecimal; 0A is the listening state).
port_in_use() {
  local table address state
  for table in "$ROOT/proc/net/tcp" "$ROOT/proc/net/tcp6"; do
    [ -r "$table" ] || continue
    while read -r _ address _ state _; do
      if [ "${address##*:}" = 1D10 ] && [ "$state" = 0A ]; then return 0; fi
    done <"$table"
  done
  return 1
}

# is_our_unit FILE: whether an installer of ours wrote it, this release's or an earlier one's: only that runs
# from here. backend/app/installer/service.py asks the same before it writes one.
is_our_unit() {
  local line folder=no program=no
  [ -f "$1" ] && [ -r "$1" ] || return 1
  if is_torn_unit "$1"; then return 0; fi
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "WorkingDirectory=$OPT/app/backend") folder=yes ;;
      "ExecStart=$OPT/app/backend/.venv/bin/python "*) program=yes ;;
    esac
  done <"$1"
  [ "$folder$program" = yesyes ]
}

# is_torn_unit FILE: whether it is only the beginning of our unit, or empty. Earlier builds of this installer did
# not write it in one step, so a power cut could leave that. Without our record nothing says that it is ours.
is_torn_unit() {
  local part text="" rest="" backend="$OPT/app/backend" whole
  [ ! -L "$1" ] || return 1
  [ -f "$HOME/.config/harness/.teamai-installer.json" ] || [ -e "$OPT/upgrade.json" ] || return 1
  whole="[Unit]
Description=TeamAI
After=network-online.target

[Service]
WorkingDirectory=$backend
Environment=HARNESS_DATA_DIR=%h/.local/share/teamai
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$backend/.venv/bin/python "
  { # the file may have zeros where its text was to be, and bash holds none
    IFS= read -r -d '' text || true
    while IFS= read -r -d '' part || [ -n "$part" ]; do rest+="$part"; done
  } <"$1"
  [ -z "$rest" ] && [[ "$whole" == "$text"* ]]
}

# Our service is teamai.service in the person's own folder. When it is there, it goes before the others, and
# what the person added to it stays. Without it, one of that name from anywhere that systemd looks is another's.
refuse_other_unit() {
  local own="$HOME/.config/systemd/user" shown folders folder place
  if is_our_unit "$own/teamai.service"; then return 0; fi
  shown="$(systemctl --user show -p UnitPath --value 2>/dev/null)" || shown=""
  [ -n "$shown" ] || die "Your systemd user session does not say where it looks for services. Nothing was changed."
  read -ra folders <<<"$shown"
  for folder in "$own" "${folders[@]}"; do
    place="$folder/teamai.service"
    if [ -e "$place" ] || [ -L "$place" ]; then
      die "This computer already has a systemd service named teamai, which this installer did not set up:
  $place
It belongs to a TeamAI set up another way, or to another program. The installer leaves it alone. Nothing was changed.
If nothing needs that file any more, remove it and run this command again."
    fi
  done
  for folder in "$own" "${folders[@]}"; do
    for place in "$folder/teamai.service.d"/*.conf; do
      if [ -e "$place" ] || [ -L "$place" ]; then
        die "This file changes a systemd service named teamai, and there is no such service now:
  $place
It may be your own change to an earlier TeamAI. TeamAI's new service would follow it too, so the installer stops
here and leaves it alone. Nothing was changed.
If you do not need that file, remove it and run this command again. To keep it, move it to another folder, run this
command again, and put it back when TeamAI is installed. Then run: systemctl --user daemon-reload"
      fi
    done
  done
}

# A TeamAI that this installer did not set up is never adopted or changed. Ours leaves a record.
refuse_other_teamai() {
  local config="$HOME/.config/harness" left="Nothing was changed." name
  if [ -d "$OPT" ] && [ ! -O "$OPT" ] && [ "$(stat -c %u "$OPT")" != 0 ]; then
    die "/opt/teamai belongs to another user of this computer. $left"
  fi
  refuse_other_unit
  if [ -f "$config/.teamai-installer.json" ]; then return 0; fi
  # An upgrade that stopped while it put the backup back may have left no record for a moment.
  if [ -e "$OPT/upgrade.json" ]; then return 0; fi
  if [ -e "$config" ] || [ -L "$config" ]; then
    die "$config exists, but this installer did not make it: it belongs to a TeamAI set up by hand.
The installer leaves that TeamAI and its keys alone. $left"
  fi
  if port_in_use; then
    die "Port 7440, which TeamAI uses, is taken by another program or another TeamAI. $left"
  fi
  while IFS=: read -r name _; do
    if [ "$name" = harness-operator ]; then
      die "The user harness-operator exists, so another TeamAI was set up on this computer. $left"
    fi
  done <"$ROOT/etc/passwd"
}

# --- the Python environment ---

# imports MODULE ENVIRONMENT FOLDER: whether that Python can load the program in FOLDER. Loading
# app.main makes a data folder, so it gets a home and data folder that are thrown away. A crash means
# an environment that does not work; any other signal means that the person stopped it.
imports() {
  local scratch status=0
  [ -x "$2/bin/python" ] || return 1
  scratch="$(mktemp -d)" ||
    die_resumable "A temporary folder could not be made in ${TMPDIR:-/tmp}. If that disk is full, make some space."
  (cd "$3/backend" && HOME="$scratch" HARNESS_DATA_DIR="$scratch/data" PYTHONDONTWRITEBYTECODE=1 \
    "$2/bin/python" -c "import $1") >/dev/null 2>"$scratch/errors" 9<&- || status=$?
  IMPORT_ERRORS="$(<"$scratch/errors")"
  rm -rf -- "$scratch"
  case "$status" in
    132 | 134 | 135 | 136 | 139) ;; # illegal instruction, abort, bus error, arithmetic, segmentation fault
    *) stop_if_killed "$status" ;;
  esac
  [ "$status" = 0 ]
}

# Made beside the one in place, and swapped in only once it works.
make_environment() {
  local folder="$1" env="$1/backend/.venv"
  say "Making TeamAI's Python environment, which holds the libraries it needs. This takes a few minutes."
  must "What is left of an earlier environment in $folder/backend could not be deleted." rm -rf -- "$env.new" "$env.old"
  "$PYTHON" -m venv "$env.new" 9<&- || die_resumable "Python could not make an environment."
  "$env.new/bin/python" -m pip install --isolated --no-input --disable-pip-version-check --quiet \
    --require-hashes -r "$folder/backend/requirements.lock" 9<&- ||
    die_resumable "The Python libraries could not be installed. Check the internet connection."
  imports app.main "$env.new" "$folder" ||
    die_resumable "The new Python environment does not run TeamAI: $IMPORT_ERRORS"
  if [ -e "$env" ]; then must "The old Python environment could not be moved away." mv -T -- "$env" "$env.old"; fi
  must "The new Python environment could not be put in its place." mv -T -- "$env.new" "$env"
  must "The old Python environment, $env.old, could not be deleted." rm -rf -- "$env.old"
}

# --- an earlier run ---

# An upgrade cut off while it switched versions is put right before anything else.
finish_interrupted_upgrade() {
  local folder found=""
  [ -e "$OPT/upgrade.json" ] || return 0
  say "An earlier upgrade stopped half way. Putting TeamAI back in order first."
  for folder in "$OPT/app" "$OPT/app.previous" "$OPT/app.next"; do
    if imports app.installer "$folder/backend/.venv" "$folder"; then found="$folder"; break; fi
  done
  if [ -z "$found" ]; then # a system upgrade replaced Python meanwhile
    for folder in "$OPT/app" "$OPT/app.previous" "$OPT/app.next"; do
      if [ -f "$folder/backend/requirements.lock" ]; then found="$folder"; break; fi
    done
    [ -n "$found" ] || die "No usable copy of TeamAI is left in /opt/teamai to finish that upgrade with."
    make_environment "$found"
  fi
  (cd "$found/backend" && exec "$found/backend/.venv/bin/python" -m app.installer recover <"$TTY") ||
    die_resumable "The earlier upgrade could not be put right."
  [ ! -e "$OPT/upgrade.json" ] || die_resumable "The earlier upgrade could not be put right."
}

# Sets PLAN: fresh, upgrade, rebuild (only the environment) or ready.
compare_versions() {
  local line installed=""
  PLAN=fresh
  if [ ! -e "$OPT/app" ]; then return 0; fi
  if [ -r "$OPT/app/scripts/install.sh" ]; then
    while IFS= read -r line; do
      if [[ "$line" =~ ^VERSION=\"([0-9]+\.[0-9]+\.[0-9]+)\"$ ]]; then installed="${BASH_REMATCH[1]}"; break; fi
    done <"$OPT/app/scripts/install.sh"
  fi
  [ -n "$installed" ] || die "/opt/teamai/app exists, but it is not a TeamAI this installer knows. Nothing was changed."
  if [ "$installed" = "$VERSION" ]; then
    if imports app.main "$OPT/app/backend/.venv" "$OPT/app"; then PLAN=ready; else PLAN=rebuild; fi
  elif at_least "$installed" "$VERSION"; then
    die "TeamAI $installed is installed, which is newer than the $VERSION this command installs. Nothing was changed."
  elif ask_yes "TeamAI $installed is installed. Upgrade it to $VERSION?"; then
    PLAN=upgrade
  else
    say "TeamAI $installed stays as it is."
    exit 0
  fi
}

check_space() {
  local place="$ROOT/opt" free
  [ -d "$place" ] || place="$ROOT/"
  free="$(LC_ALL=C.UTF-8 df -k --output=avail "$place")" || die "The free disk space could not be read."
  free="${free##*[!0-9]}"
  [ "${free:-0}" -ge $((NEEDED_GB * 1024 * 1024)) ] ||
    die "TeamAI needs $NEEDED_GB GB free on the disk that holds /opt. Make some space and try again."
}

# --- steps that change the computer ---

check_sudo() {
  local install="apt-get install -y sudo && " group=sudo status=0 fix
  if [ "$AUTOMATIC" != yes ]; then install=""; group=wheel; fi
  if ! command -v sudo >/dev/null; then
    die_resumable "This computer has no sudo, which the installer needs for a few steps. Install it and allow your account:
  su - -c '${install}usermod -aG $group $ACCOUNT'
It asks for the root password. Then restart the computer."
  fi
  say "Some steps need administrator rights. Checking that you have them; sudo may ask for your password."
  # The first is enough for an account that needs no password: there `sudo -v` can still ask for one.
  sudo -n true 2>/dev/null 9<&- || status=$?
  stop_if_killed "$status"
  if [ "$status" = 0 ]; then return 0; fi
  status=0
  sudo -v 9<&- || status=$?
  stop_if_killed "$status"
  if [ "$status" = 0 ]; then return 0; fi
  if [ "$SYSTEM_ID" = ubuntu ]; then # root has no password there
    fix="your account is not an administrator of this computer. Someone who is can allow it with:
  sudo usermod -aG $group $ACCOUNT"
  else
    fix="allow your account with this command, which asks for the root password:
  su - -c 'usermod -aG $group $ACCOUNT'"
  fi
  die_resumable "Your account may not use sudo, or the password was wrong.
If it was not the password, $fix
Then restart the computer."
}

# The sandbox starts through the user's own D-Bus, which some systems do not have, such as Debian's cloud
# images. Its package starts it only at the next login, so this does it now. It needs no sudo.
start_user_bus() {
  local bus status=0
  bus="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bus"
  if [ -S "$bus" ]; then return 0; fi
  systemctl --user daemon-reload >/dev/null 2>&1 9<&- || status=$?
  stop_if_killed "$status"
  systemctl --user start dbus.socket >/dev/null 2>&1 9<&- || status=$?
  stop_if_killed "$status"
  [ -S "$bus" ]
}

find_missing_packages() {
  local package state status
  MISSING=()
  for package in "${PACKAGES[@]}"; do
    status=0
    state="$(LC_ALL=C.UTF-8 dpkg-query -W -f='${Status}' "$package" 2>/dev/null)" || status=$?
    stop_if_killed "$status"
    # The user's D-Bus can come from another package (dbus-broker): a running bus means dbus-user-session
    # need not be installed. Whether a bus is then started is start_user_bus's job, named where it is called.
    if [ "$package" = dbus-user-session ] && [ -S "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bus" ]; then continue; fi
    case "$state" in
      *" ok installed") ;;
      *) MISSING+=("$package") ;;
    esac
  done
}

install_packages() {
  local update install status=0
  find_missing_packages
  if [ ${#MISSING[@]} -eq 0 ]; then say "The system packages TeamAI needs are already installed."; return 0; fi
  update=(sudo apt-get update)
  # A new computer is often busy updating itself: wait up to 5 minutes for it.
  install=(sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -oDPkg::Lock::Timeout=300 "${MISSING[@]}")
  printf '\nTeamAI needs some system packages, to download it and to run code in a sandbox. The commands:\n' >&4
  show_command "${update[@]}"
  show_command "${install[@]}"
  ask_yes "Run them?" || die_resumable "TeamAI cannot be installed without those packages."
  "${update[@]}" 9<&- || status=$?
  stop_if_killed "$status"
  if [ "$status" != 0 ]; then say "The package lists could not all be refreshed. Trying with the ones here."; fi
  "${install[@]}" 9<&- || die_resumable "The packages could not be installed."
  start_user_bus || true  # dbus-user-session, if it was just installed, starts no bus until a login without this
  find_missing_packages
  [ ${#MISSING[@]} -eq 0 ] || die_resumable "These packages are still missing: ${MISSING[*]}."
}

tell_without_bus() {
  start_user_bus || say "Your account's D-Bus, which the sandbox needs, does not start. The install goes on without it.
Restart the computer afterwards, and run: teamai status"
}

has_command() { command -v "$1" >/dev/null || [ -x "$ROOT/usr/sbin/$1" ] || [ -x "$ROOT/sbin/$1" ]; }

start_bus_and_find_missing() {
  local status=0
  MISSING=()
  has_command git || MISSING+=("git")
  has_command curl || MISSING+=("curl")
  "$PYTHON" -c 'import ensurepip, venv' >/dev/null 2>&1 || status=$?
  stop_if_killed "$status"
  if [ "$status" != 0 ]; then MISSING+=("venv and pip for /usr/bin/python3 (python3-venv)"); fi
  has_command bwrap || MISSING+=("bwrap (bubblewrap)")
  has_command pasta || MISSING+=("pasta (passt)")
  has_command nft || MISSING+=("nft (nftables)")
  has_command ip || MISSING+=("ip (iproute2 or iproute)")
  start_user_bus || MISSING+=("a D-Bus for your account (dbus-user-session, dbus-broker or dbus)")
}

wait_for_requirements() {
  start_bus_and_find_missing
  while [ ${#MISSING[@]} -gt 0 ]; do
    printf '\nOn %s you install the system packages yourself. TeamAI still needs:\n' "$SYSTEM" >&4
    printf '   %s\n' "${MISSING[@]}" >&4
    printf 'Install them in another terminal, then press Enter here (Ctrl-C stops). ' >&4
    IFS= read -r _ <&3 || die_resumable "TeamAI cannot be installed without them."
    start_bus_and_find_missing
  done
}

prepare_folder() {
  local make=(sudo install -d -o "$ACCOUNT" -m 755 "$OPT") mode=""
  if [ -d "$OPT" ] && [ -O "$OPT" ]; then mode="$(stat -c %a "$OPT")" || die_resumable "Stopped."; fi
  if [ "$mode" = 755 ]; then return 0; fi
  printf '\nThe program goes in /opt/teamai, a folder of yours that the Operator can read. The command:\n' >&4
  show_command "${make[@]}"
  ask_yes "Run it?" || die_resumable "TeamAI cannot be installed without that folder."
  "${make[@]}" 9<&- || die_resumable "The folder /opt/teamai could not be made."
}

fetch() { # fetch URL FILE. A minute with almost nothing coming in is a failure, here and for git.
  curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 30 --speed-limit 1000 --speed-time 60 --retry 3 --progress-bar -o "$2" "$1" 9<&- ||
    die_resumable "The download failed: $1"
}

# Everything goes in app.next, so a download that stopped half way is never used.
download() {
  local next="$OPT/app.next" name="teamai-frontend-$VERSION.tar.gz" files sum=""
  say "Downloading TeamAI $VERSION."
  must "What is left of an earlier download, $next, could not be deleted." rm -rf -- "$next"
  GIT_TERMINAL_PROMPT=0 git -c advice.detachedHead=false -c init.defaultBranch=main \
    -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 clone --depth 1 --branch "v$VERSION" "$SOURCE.git" "$next" 9<&- ||
    die_resumable "TeamAI could not be downloaded. Check the internet connection."

  say "Downloading its web pages, already built, and comparing them with their published checksum."
  files="$next/.download"
  must "The folder $files could not be made." mkdir -- "$files"
  fetch "$SOURCE/releases/download/v$VERSION/$name" "$files/$name"
  fetch "$SOURCE/releases/download/v$VERSION/$name.sha256" "$files/$name.sha256"
  read -r sum _ <"$files/$name.sha256" || true
  [[ "$sum" =~ ^[0-9a-f]{64}$ ]] || die_resumable "The published checksum could not be read, so the download is not used."
  (cd "$files" && printf '%s  %s\n' "$sum" "$name" | sha256sum -c --status -) ||
    die_resumable "The downloaded web pages do not match their published checksum, so they are not used."
  must "The folder for the web pages could not be made." mkdir -p -- "$next/frontend/dist"
  tar -xzf "$files/$name" -C "$next/frontend/dist" || die_resumable "The web pages could not be unpacked."
  [ -f "$next/frontend/dist/index.html" ] || die_resumable "The downloaded web pages are not complete."
  must "The downloaded files, $files, could not be deleted." rm -rf -- "$files"
}

# --- the end of this stage ---

hand_over() { # hand_over FOLDER: descriptor 9, the lock, stays open on purpose
  local backend="$OPT/$1/backend"
  must "TeamAI's folder could not be opened." cd "$backend"
  trap - INT
  exec "$backend/.venv/bin/python" -m app.installer install <"$TTY" 3<&- 4>&-
}

main() {
  # The script itself arrives on standard input: no command it runs may read from there.
  exec </dev/null
  # Settings of the person's shell that would change what Python and git do here.
  unset PYTHONPATH PYTHONHOME GIT_DIR GIT_WORK_TREE CDPATH TEAMAI_BUS_STARTED
  set_places
  cd /
  umask 022 # the Operator's user must be able to read the program

  trap 'die_resumable "Stopped."' INT
  check_account
  open_terminal
  allow_one_copy
  say "This installs TeamAI $VERSION. First, a look at this computer."
  check_computer
  refuse_other_teamai
  finish_interrupted_upgrade
  compare_versions
  if [ "$PLAN" = ready ]; then
    # TeamAI already runs. If its sandbox was off only because the bus was missing, start the bus. TeamAI finds
    # its sandbox after a restart: that is for the next stage, which asks first when an Operator or a run is at
    # work. When the bus is still missing, the sandbox check says what to do.
    if [ ! -S "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bus" ] && start_user_bus; then
      say "Your account's D-Bus was not running and is now. TeamAI has to restart once to find its sandbox."
      export TEAMAI_BUS_STARTED=yes
    fi
    hand_over app
  fi

  check_space
  check_sudo
  if [ "$AUTOMATIC" = yes ]; then install_packages; tell_without_bus; else wait_for_requirements; fi
  check_python
  if [ "$PLAN" = rebuild ]; then
    say "TeamAI $VERSION is here, but its Python environment no longer works, so it is made again."
    make_environment "$OPT/app"
    hand_over app
  fi
  prepare_folder
  download
  make_environment "$OPT/app.next"
  if [ "$PLAN" = upgrade ]; then hand_over app.next; fi # the switch comes later, with a way back
  must "The downloaded TeamAI could not be put in its place." mv -T -- "$OPT/app.next" "$OPT/app"
  hand_over app
}

main "$@"
