#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Relies on non-interactive mode: with no job control, setsid execs in place so $! is the child's PID (== its process group id).
export HARNESS_DATA_DIR="$ROOT/data"
setsid bash -c "cd '$ROOT/backend' && exec .venv/bin/uvicorn app.main:app --port 7440 --reload" &
BACK=$!
setsid bash -lc "[ -s ~/.nvm/nvm.sh ] && source ~/.nvm/nvm.sh; cd '$ROOT/frontend' && exec npm run dev" &
FRONT=$!
trap 'kill -- -"$BACK" -"$FRONT" 2>/dev/null || true; wait 2>/dev/null || true' EXIT INT TERM HUP
wait -n
