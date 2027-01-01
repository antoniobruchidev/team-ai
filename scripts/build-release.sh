#!/usr/bin/env bash
# Makes the files that a release of TeamAI carries for scripts/install.sh, from the commit that is
# checked out:
#
#   scripts/build-release.sh X.Y.Z
#
#   dist-release/teamai-frontend-X.Y.Z.tar.gz          the built web pages, with the hand-gesture model
#   dist-release/teamai-frontend-X.Y.Z.tar.gz.sha256   their checksum
#   dist-release/teamai-X.Y.Z.sh                       scripts/install.sh with this commit and that checksum in it:
#                                                      the file that the site serves
#
# Run it on the commit that gets the tag vX.Y.Z, and attach the files to that GitHub release. It
# uploads nothing and changes no version. It needs Node, git, and the network for npm and the model.
set -euo pipefail

die() { printf '%s\n' "$*" >&2; exit 1; }

[ $# -eq 1 ] && [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: scripts/build-release.sh X.Y.Z"
version="$1"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
out="$PWD/dist-release"

# same_version FILE PATTERN: the file must name the version that is being released.
same_version() {
  local found
  found="$(sed -n "s/$2/\\1/p" "$1")"
  [ "$found" = "$version" ] || die "$1 has version ${found:-none}, not $version. Nothing was built."
}

same_version scripts/install.sh '^VERSION="\([^"]*\)"$'
same_version backend/pyproject.toml '^version = "\([^"]*\)"$'
same_version frontend/package.json '^  "version": "\([^"]*\)",\{0,1\}$'
changes="$(git status --porcelain --untracked-files=all)"
[ -z "$changes" ] || die "The checkout has changes. Commit them or remove them first:
$changes"

name="teamai-frontend-$version.tar.gz"
mkdir -p "$out"
installer="teamai-$version.sh"
rm -f -- "$out/$name" "$out/$name.sha256" "$out/$installer"
work="$(mktemp -d "$out/.build.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT

# A copy of the commit alone: nothing that is untracked or ignored here, such as an earlier build or a
# local settings file, can get into the release.
git archive HEAD frontend | tar -x -C "$work"

# `npm run build` first fetches the gesture model and checks it (frontend/scripts/prepare-gesture-model.mjs).
# Nothing temporary goes to /tmp, and memory is capped as for the tests (scripts/test-web.sh).
mkdir "$work/tmp"
export TMPDIR="$work/tmp"
unset NODE_ENV
build=(bash -c 'if [ -s "$HOME/.nvm/nvm.sh" ]; then . "$HOME/.nvm/nvm.sh"; fi
  cd "$1" && npm ci --include=dev && npm run build' _ "$work/frontend")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  build=(systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 -E TMPDIR "${build[@]}")
else
  export NODE_OPTIONS="${NODE_OPTIONS:-} --max-old-space-size=2048"
fi
"${build[@]}" || die "The web pages could not be built. The reason is above."

dist="$work/frontend/dist"
[ -f "$dist/index.html" ] || die "The build made no index.html, so there is nothing to release."
[ -f "$dist/assets/gestures/hand_landmarker.task" ] && [ -d "$dist/assets/gestures/wasm" ] ||
  die "The build holds no hand-gesture model, so it is not released."

# The same commit gives the same bytes: sorted names, fixed owner, rights and times.
tar --sort=name --owner=0 --group=0 --numeric-owner --mode='u+rwX,go+rX,go-w' --format=gnu \
  --mtime="@$(git log -1 --format=%ct)" -C "$dist" -cf - . | gzip -n -9 >"$work/$name"
(cd "$work" && sha256sum "$name" >"$name.sha256")
commit="$(git rev-parse HEAD)"
read -r sum _ <"$work/$name.sha256"
git show HEAD:scripts/install.sh | sed -e "s/^COMMIT=\"\"$/COMMIT=\"$commit\"/" -e "s/^WEB_SHA256=\"\"$/WEB_SHA256=\"$sum\"/" >"$work/$installer"
[ "$(grep -cxF -e "COMMIT=\"$commit\"" -e "WEB_SHA256=\"$sum\"" "$work/$installer")" = 2 ] ||
  die "scripts/install.sh has no place for the commit and the checksum, so there is nothing to release."
chmod 644 "$work/$name" "$work/$name.sha256" "$work/$installer"
mv -- "$work/$name" "$work/$name.sha256" "$work/$installer" "$out/"
printf 'Made %s, its checksum and %s in %s\n' "$name" "$installer" "$out"
