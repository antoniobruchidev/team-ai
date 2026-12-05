#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# Nothing temporary goes to /tmp (a small partition): see scripts/test.sh.
if [ -z "${HARNESS_TEST_TMP:-}" ]; then
  if [ -d /media/storage ] && [ -w /media/storage ]; then HARNESS_TEST_TMP=/media/storage/team-ai-tests
  else HARNESS_TEST_TMP="$(pwd)/.test-tmp"; fi
fi
mkdir -p "$HARNESS_TEST_TMP/web"
export HARNESS_TEST_TMP TMPDIR="$HARNESS_TEST_TMP/web"
CMD=(bash -lc '[ -s ~/.nvm/nvm.sh ] && source ~/.nvm/nvm.sh; cd frontend && npx vitest run --maxWorkers=4 "$@"' _ "$@")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 -E TMPDIR -E HARNESS_TEST_TMP "${CMD[@]}"
else
  # ulimit -v breaks Node's WebAssembly reservations (vitest dies with
  # "Cannot allocate Wasm memory"), so cap each V8 heap instead:
  # main process + 4 workers at 600 MB stays within 3 GB.
  export NODE_OPTIONS="${NODE_OPTIONS:-} --max-old-space-size=600"; exec "${CMD[@]}"
fi
