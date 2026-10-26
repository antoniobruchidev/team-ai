#!/usr/bin/env bash
# Dependency setup for Claude Code cloud sessions. Idempotent; always exits 0.
#
# Two callers, per https://code.claude.com/docs/en/cloud-environments:
#   1. The environment's setup-script field: `bash scripts/cloud-setup.sh --force`.
#      It runs before Claude starts, in an unknown directory, so this script finds the
#      checkout itself; if it cannot, it still installs the toolchain (uv + Python 3.13),
#      which the environment cache keeps.
#   2. The SessionStart hook in .claude/settings.json, which runs inside the session with
#      $CLAUDE_PROJECT_DIR set and finishes whatever is missing. Outside the cloud
#      (CLAUDE_CODE_REMOTE != true) the hook exits at once.
#
# Local machines never need this: they use pyenv 3.13.13 and nvm (see README).
set -uo pipefail

if [ "${1:-}" != "--force" ] && [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

export PATH="/opt/node22/bin:$HOME/.local/bin:$PATH"
VENV_REL="${HARNESS_VENV:-backend/.venv}"
log() { echo "cloud-setup: $*"; }

# --- locate the checkout --------------------------------------------------------------
ROOT=""
if [ -n "${CLAUDE_PROJECT_DIR:-}" ] && [ -f "$CLAUDE_PROJECT_DIR/backend/pyproject.toml" ]; then
  ROOT="$CLAUDE_PROJECT_DIR"
elif top="$(git rev-parse --show-toplevel 2>/dev/null)" && [ -f "$top/backend/pyproject.toml" ]; then
  ROOT="$top"
else
  hit="$(find / -maxdepth 5 -type f -path '*/scripts/cloud-setup.sh' -not -path '*/node_modules/*' 2>/dev/null | head -1)"
  [ -n "$hit" ] && ROOT="$(cd "$(dirname "$hit")/.." && pwd)"
fi
log "pwd=$(pwd) user=$(id -un) root=${ROOT:-<not found>}"

# --- toolchain (cached by the environment snapshot) -----------------------------------
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh || log "uv install failed"
fi
command -v uv >/dev/null 2>&1 && uv python install 3.13 || log "python 3.13 install failed"

if [ -z "$ROOT" ]; then
  log "checkout not found; the SessionStart hook will finish setup inside the session"
  exit 0
fi
cd "$ROOT" || exit 0
mkdir -p data
STAMP=data/.cloud-setup.sha256

# --- backend -------------------------------------------------------------------------
if ! "$VENV_REL/bin/python" -c "import app, pytest" >/dev/null 2>&1 \
   || ! sha256sum --check --status "$STAMP" 2>/dev/null; then
  uv venv "$VENV_REL" --python 3.13 --allow-existing \
    && uv pip install --python "$VENV_REL/bin/python" -e "./backend[dev]" \
    && log "backend installed into $VENV_REL ($("$VENV_REL/bin/python" --version))" \
    || log "backend install failed"
else
  log "backend already installed"
fi

# --- frontend ------------------------------------------------------------------------
if [ "${HARNESS_SKIP_NPM:-}" != "1" ]; then
  if [ ! -d frontend/node_modules ] || ! sha256sum --check --status "$STAMP" 2>/dev/null; then
    (cd frontend && npm ci --no-audit --no-fund) && log "frontend installed (node $(node --version))" || log "npm ci failed"
  else
    log "frontend already installed"
  fi
fi

sha256sum scripts/cloud-setup.sh backend/pyproject.toml frontend/package-lock.json > "$STAMP" 2>/dev/null || rm -f "$STAMP"
log "done"
exit 0
