import re
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "setup-operator-user.sh"


def print_sudoers(*extra: str) -> str:
    """Runs the script in print mode: no root, nothing on the system changes."""
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone", *extra],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_sudoers_without_opencode_is_unchanged():
    out = print_sudoers()
    assert "opencode" not in out and "env_keep" not in out
    assert "someone ALL=(harness-operator) NOPASSWD: /var/lib/harness-operator/.local/bin/claude, /usr/bin/kill" in out


def test_setup_sudoers_includes_opencode():
    out = print_sudoers("--opencode", "/usr/bin/true")
    assert "/.local/bin/opencode" in out
    line = next(ln for ln in out.splitlines() if ln.startswith("Defaults!"))
    assert line.startswith("Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += ")
    names = re.search(r'"([^"]*)"', line).group(1).split()
    keys = {p["api_key_env"] for p in yaml.safe_load((REPO / "config" / "models.yaml").read_text())["providers"].values()
            if p.get("api_key_env")}
    assert keys and "OPENAI_API_KEY" in keys
    expected = {"OPENCODE_PASSWORD", "OPENCODE_CONFIG_CONTENT", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "XDG_STATE_HOME", "XDG_CACHE_HOME"} | keys
    assert set(names) == expected
    assert not any("*" in n for n in names)
    assert "NOPASSWD" in out.splitlines()[0] and "opencode" in out.splitlines()[0]
