#!/usr/bin/env bash
# Environment setup for a Claude Code cloud session (runs as root on Ubuntu 24.04).
# Paste `bash scripts/cloud-setup.sh` into the environment's setup script field.
# Local machines do not need this: they use pyenv 3.13.13 and nvm (see README).
set -euo pipefail
# The dashboard runs the pasted script from a temp path, so $0 is useless: the
# session's working directory is the checkout, and git knows its root.
ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$ROOT"
test -f backend/pyproject.toml || { echo "run from the team-ai checkout (no backend/pyproject.toml in $ROOT)" >&2; exit 1; }

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
uv python install 3.13
uv venv backend/.venv --python 3.13 --allow-existing
uv pip install --python backend/.venv/bin/python -e "./backend[dev]"

cd frontend
if command -v npm >/dev/null 2>&1; then
  npm ci
else
  echo "npm not found; Node 22 is expected at /opt/node22/bin" >&2
  exit 1
fi
cd "$ROOT"

mkdir -p data
echo "cloud setup done: $(backend/.venv/bin/python --version), node $(node --version)"
