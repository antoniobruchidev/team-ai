#!/usr/bin/env bash
# Prints the sign-in URL for the dev UI (Vite on 7441 proxies /login to the backend).
set -euo pipefail
cd "$(dirname "$0")/../backend"
# Usage: login.sh [port] [--remote] [--base URL]
port=7441
if [[ "${1:-}" =~ ^[0-9]+$ ]]; then port=$1; shift; fi
exec .venv/bin/python -m app.tokens url --port "$port" "$@"
