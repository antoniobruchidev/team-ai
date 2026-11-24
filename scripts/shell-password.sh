#!/usr/bin/env bash
# Sets the shell password remote devices unlock the Operator's shell handoffs with.
# Usage: shell-password.sh          asks twice, hidden
#        shell-password.sh --clear  removes it: remote devices are then refused
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec .venv/bin/python -m app.shell.password "$@"
