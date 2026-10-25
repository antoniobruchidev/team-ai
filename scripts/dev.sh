#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
setsid bash -c "cd '$ROOT/backend' && exec .venv/bin/uvicorn app.main:app --port 7440 --reload" &
BACK=$!
setsid bash -lc "source ~/.nvm/nvm.sh && cd '$ROOT/frontend' && exec npm run dev" &
FRONT=$!
trap 'kill -- -"$BACK" -"$FRONT" 2>/dev/null || true; wait 2>/dev/null || true' EXIT INT TERM
wait -n
