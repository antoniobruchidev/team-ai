#!/usr/bin/env bash
# Clones one of the operator's own repos (/var/lib/harness/repos) into /media/dev/operator-repos,
# through the git-upload-pack sudo rule (scripts/setup-operator-user.sh), so nothing the operator
# wrote in the repo runs as you. A repo already cloned there is pulled instead.
#
#   scripts/clone-operator-repo.sh [NAME]
set -euo pipefail

# There `sudo -u` would leave the operator's program in your desktop session, where it could act as you.
if [ "$(uname -s)" = Darwin ]; then
  echo "this script is only for Linux: on a Mac use the git clone command that scripts/setup-operator-user-macos.sh prints at its end" >&2
  exit 1
fi

SRC=/var/lib/harness/repos
DEST=/media/dev/operator-repos
OP_USER=harness-operator
UPLOAD_PACK="sudo -n -u $OP_USER git-upload-pack"

# Listing the folder needs the group; sg gives it without a new login.
list() {
  if [ -r "$SRC" ]; then ls -1 "$SRC"; else sg "$OP_USER" -c "ls -1 $SRC"; fi
}

NAME="${1:-}"
if [ -z "$NAME" ]; then
  REPOS="$(list)"
  if [ -z "$REPOS" ]; then
    echo "the operator has no repos yet in $SRC" >&2; exit 1
  fi
  echo "The operator's repos:"
  echo "$REPOS" | sed 's/^/  /'
  read -rp "Repo to clone: " NAME
fi

# A plain name only: no paths, nothing starting with a dot or a dash.
if ! [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
  echo "not a repo name: $NAME" >&2; exit 1
fi

if [ -d "$DEST/$NAME/.git" ]; then
  echo "$DEST/$NAME exists: pulling"
  git -C "$DEST/$NAME" pull
  exit 0
fi

mkdir -p "$DEST"
git clone --upload-pack="$UPLOAD_PACK" -c remote.origin.uploadpack="$UPLOAD_PACK" \
  "file://$SRC/$NAME" "$DEST/$NAME"
echo "Cloned to $DEST/$NAME. Run this again with the same name to pull."
