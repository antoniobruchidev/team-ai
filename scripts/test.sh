#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
WORKERS="${WORKERS:-4}"; [ "$WORKERS" -gt 4 ] && WORKERS=4
# Tests never write to /tmp (a small partition: full runs filled it). Everything temporary goes under
# HARNESS_TEST_TMP, emptied at the start of each run, so one run's files are all that is ever kept.
# Do not start two runs at once: the second empties the first's folder.
if [ -z "${HARNESS_TEST_TMP:-}" ]; then
  if [ -d /media/storage ] && [ -w /media/storage ]; then HARNESS_TEST_TMP=/media/storage/team-ai-tests
  else HARNESS_TEST_TMP="$(cd .. && pwd)/.test-tmp"; fi
fi
rm -rf "$HARNESS_TEST_TMP/tmp" "$HARNESS_TEST_TMP/pytest"
mkdir -p "$HARNESS_TEST_TMP/tmp"
export HARNESS_TEST_TMP TMPDIR="$HARNESS_TEST_TMP/tmp"
CMD=(.venv/bin/python -m pytest -n "$WORKERS" --dist loadfile --basetemp "$HARNESS_TEST_TMP/pytest" "$@")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 -E TMPDIR -E HARNESS_TEST_TMP "${CMD[@]}"
else
  [ "$(uname)" = Darwin ] || ulimit -v 3145728  # macOS has no such limit
  exec "${CMD[@]}"
fi
