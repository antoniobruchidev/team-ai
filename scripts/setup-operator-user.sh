#!/usr/bin/env bash
# Creates the harness-operator OS user the backend runs the operator as (Stage 2b), and the one
# sudo rule that lets the owner start it and kill it. Idempotent: run it again after a Claude
# Code update to copy the new binary.
#
#   sudo scripts/setup-operator-user.sh [--owner USER] [--repo PATH]
set -euo pipefail

OP_USER=harness-operator
OP_HOME=/var/lib/harness-operator
OP_FILES=/var/lib/harness/operator
SUDOERS=/etc/sudoers.d/harness-operator
OWNER="${SUDO_USER:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --owner) OWNER="$2"; shift 2 ;;
    --repo) REPO="$(cd "$2" && pwd)"; shift 2 ;;
    *) echo "usage: sudo $0 [--owner USER] [--repo PATH]" >&2; exit 2 ;;
  esac
done

# 1. Root only, and an owner to grant the rule to.
if [ "$(id -u)" -ne 0 ]; then
  echo "run this with sudo" >&2; exit 1
fi
if [ -z "$OWNER" ] || ! id "$OWNER" >/dev/null 2>&1; then
  echo "no owner: pass --owner USER" >&2; exit 1
fi
OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6)"

# 2. The system user, with a private home (its Claude Code login lives there).
if ! id "$OP_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$OP_HOME" --create-home --shell /bin/bash "$OP_USER"
fi
install -d -o "$OP_USER" -g "$OP_USER" -m 750 "$OP_HOME"

# 3. A copy of the owner's current Claude Code binary (the owner's home is closed to it).
SRC="$(readlink -f "$OWNER_HOME/.local/bin/claude")"
[ -x "$SRC" ] || { echo "no Claude Code at $OWNER_HOME/.local/bin/claude" >&2; exit 1; }
VERSIONS="$OP_HOME/.local/share/claude/versions"
install -d -o "$OP_USER" -g "$OP_USER" -m 755 "$OP_HOME/.local" "$OP_HOME/.local/bin" \
  "$OP_HOME/.local/share" "$OP_HOME/.local/share/claude" "$VERSIONS"
install -o "$OP_USER" -g "$OP_USER" -m 755 "$SRC" "$VERSIONS/$(basename "$SRC")"
ln -sfn "$VERSIONS/$(basename "$SRC")" "$OP_HOME/.local/bin/claude"
chown -h "$OP_USER:$OP_USER" "$OP_HOME/.local/bin/claude"

# 4. A venv for the harness MCP server, which runs from the repo as this user.
# Ubuntu ships venv without ensurepip unless python3.X-venv is installed.
if ! /usr/bin/python3 -c 'import ensurepip' 2>/dev/null; then
  PYV="$(/usr/bin/python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
  echo "python3 cannot create a venv with pip: run 'apt install python${PYV}-venv' and re-run this script" >&2
  exit 1
fi
# Checked by pip, not python: a venv left half-made by a failed run has python but no pip.
if [ ! -x "$OP_HOME/mcp-venv/bin/pip" ]; then
  sudo -u "$OP_USER" -H /usr/bin/python3 -m venv --clear "$OP_HOME/mcp-venv"
fi
# httpx for the API; websockets for the channel (mcp_server.py imports it when it connects).
sudo -u "$OP_USER" -H "$OP_HOME/mcp-venv/bin/pip" install --quiet httpx==0.28.1 websockets==17.3

# 5. The operator files directory: the owner writes, the group reads, new files keep the group.
install -d -o "$OWNER" -g "$OP_USER" -m 2750 "$OP_FILES"

# 6. Close the workflows, the data and the .env to other users (data/ is made here, closed,
#    when the backend has not run yet, so it is never created open).
chmod o-rwx "$REPO/workflows"
if [ -d "$REPO/data" ]; then
  chmod o-rwx "$REPO/data"
else
  install -d -o "$OWNER" -g "$(id -gn "$OWNER")" -m 750 "$REPO/data"
fi
if [ -e "$REPO/.env" ]; then chmod o-rw "$REPO/.env"; fi

# 7. The operator can read the MCP server's code and cannot read the workflows or the owner token.
if ! sudo -u "$OP_USER" test -r "$REPO/backend/app/operator/mcp_server.py"; then
  echo "$OP_USER cannot read $REPO/backend/app/operator/mcp_server.py" >&2; exit 1
fi
if sudo -u "$OP_USER" test -r "$REPO/workflows"; then
  echo "$OP_USER can still read $REPO/workflows" >&2; exit 1
fi
OWNER_TOKEN="$OWNER_HOME/.config/harness/owner_token"
if [ -e "$OWNER_TOKEN" ]; then
  if sudo -u "$OP_USER" test -r "$OWNER_TOKEN"; then
    echo "$OP_USER can read $OWNER_TOKEN" >&2; exit 1
  fi
else
  echo "note: $OWNER_TOKEN does not exist yet (the backend creates it); not checked"
fi
TICKETS="${HARNESS_TICKETS_DIR:-$OWNER_HOME/.local/share/harness/tickets}"
if [ -e "$TICKETS" ]; then
  if sudo -u "$OP_USER" test -r "$TICKETS"; then
    echo "$OP_USER can read $TICKETS" >&2; exit 1
  fi
else
  echo "note: $TICKETS does not exist yet (the backend creates it); not checked"
fi

# 8. The one sudo rule, validated before it is moved into place (sudo skips dot files, so the
#    temporary one is never read).
TMP="$(mktemp /etc/sudoers.d/.harness-operator.XXXXXX)"
trap 'rm -f "$TMP"' EXIT
echo "$OWNER ALL=($OP_USER) NOPASSWD: $OP_HOME/.local/bin/claude, /usr/bin/kill" > "$TMP"
chmod 440 "$TMP"
visudo -cf "$TMP" >/dev/null
mv "$TMP" "$SUDOERS"
chown root:root "$SUDOERS"

# 9. What is left for the owner.
cat <<DONE
Done. Add to $REPO/.env:

HARNESS_OPERATOR_OS_USER=$OP_USER
HARNESS_OPERATOR_DIR=$OP_FILES
HARNESS_OPERATOR_PYTHON=$OP_HOME/mcp-venv/bin/python

Log the operator in to Claude Code once:

sudo -iu $OP_USER $OP_HOME/.local/bin/claude
then /login

Then restart the backend.
DONE
