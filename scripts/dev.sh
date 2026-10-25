#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
(cd "$ROOT/backend" && exec .venv/bin/uvicorn app.main:app --port 7440 --reload) &
BACK=$!
(cd "$ROOT/frontend" && exec bash -lc 'source ~/.nvm/nvm.sh && npm run dev') &
FRONT=$!
trap 'kill $BACK $FRONT 2>/dev/null || true' EXIT INT TERM
wait -n
