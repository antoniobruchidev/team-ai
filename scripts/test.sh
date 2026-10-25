#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
WORKERS="${WORKERS:-4}"; [ "$WORKERS" -gt 4 ] && WORKERS=4
CMD=(.venv/bin/python -m pytest -n "$WORKERS" --dist loadfile "$@")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 "${CMD[@]}"
else
  ulimit -v 3145728; exec "${CMD[@]}"
fi
