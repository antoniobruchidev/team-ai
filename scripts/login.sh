#!/usr/bin/env bash
# Prints the sign-in URL for the dev UI (Vite on 7441 proxies /login to the backend).
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec .venv/bin/python -m app.tokens url --port "${1:-7441}"
