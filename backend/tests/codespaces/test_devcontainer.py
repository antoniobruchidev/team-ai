import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_devcontainer_shape():
    text = (ROOT / ".devcontainer" / "devcontainer.json").read_text()
    cfg = json.loads(text)
    features = cfg["features"]
    assert features["ghcr.io/devcontainers/features/python:1"]["version"] == "3.13"
    assert features["ghcr.io/devcontainers/features/node:1"]["version"] == "22"
    assert "ghcr.io/devcontainers/features/sshd:1" in features
    assert cfg["forwardPorts"] == [7440, 7441]
    assert (
        cfg["postCreateCommand"]
        == "bash scripts/cloud-setup.sh --force && npm install -g @anthropic-ai/claude-code"
    )
    assert cfg["waitFor"] == "postCreateCommand"
    assert "8000" not in text


def test_vite_allows_codespace_host():
    text = (ROOT / "frontend" / "vite.config.ts").read_text()
    assert "allowedHosts: ['.app.github.dev']" in text
