#!/bin/bash
# Paste this whole file into the cloud environment's "Setup script" field
# (or load it with "Choose file"). It must not depend on the working directory:
# the dashboard runs it somewhere other than the checkout. It installs the
# toolchain (cached by the environment snapshot), then finds the checkout and
# runs scripts/cloud-setup.sh if it can; otherwise the SessionStart hook in
# .claude/settings.json finishes the install inside the session. Always exits 0.
export PATH="$HOME/.local/bin:/opt/node22/bin:$PATH"
command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh || true
uv python install 3.13 || true
f="$(find / -maxdepth 6 -type f -path '*/scripts/cloud-setup.sh' -not -path '*/node_modules/*' 2>/dev/null | head -1)"
if [ -n "$f" ]; then
  echo "setup-field: running $f"
  bash "$f" --force || true
else
  echo "setup-field: checkout not found at setup time (pwd=$(pwd)); the SessionStart hook will install dependencies in the session"
fi
true
