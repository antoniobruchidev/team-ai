#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CMD=(bash -lc '[ -s ~/.nvm/nvm.sh ] && source ~/.nvm/nvm.sh; cd frontend && npx vitest run --maxWorkers=4 "$@"' _ "$@")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 "${CMD[@]}"
else
  ulimit -v 3145728; exec "${CMD[@]}"
fi
