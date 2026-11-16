import platform
import re
import shutil
import subprocess
from pathlib import Path

import pytest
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


def test_rerun_without_opencode_keeps_its_rule_when_it_is_installed(tmp_path):
    # As a re-run after a Claude Code update finds it: OpenCode copied by an earlier --opencode run.
    installed = tmp_path / "var/lib/harness-operator/.local/bin/opencode"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/opencode" in r.stdout
    assert "Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += " in r.stdout
    assert str(tmp_path) not in r.stdout  # the test root only finds the file; the rules name the real paths


@pytest.mark.parametrize("flag", ["--owner", "--repo", "--opencode"])
def test_a_flag_without_its_value_prints_the_usage(flag):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", flag], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert "usage:" in r.stderr and "unbound variable" not in r.stderr


def fake_codex_npm(tmp_path: Path) -> Path:
    """An npm layout like `npm i @openai/codex`: .bin/codex -> the Node wrapper, platform package beside it."""
    triple, pkg = (("aarch64-unknown-linux-musl", "codex-linux-arm64") if platform.machine() in ("aarch64", "arm64")
                   else ("x86_64-unknown-linux-musl", "codex-linux-x64"))
    nm = tmp_path / "prefix/node_modules"
    (nm / "@openai/codex/bin").mkdir(parents=True)
    (nm / "@openai/codex/bin/codex.js").write_text("")
    native = nm / "@openai" / pkg / "vendor" / triple / "bin" / "codex"
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o755)
    (nm / ".bin").mkdir()
    (nm / ".bin/codex").symlink_to("../@openai/codex/bin/codex.js")
    return nm / ".bin/codex"


def test_print_sudoers_with_codex_lists_it(tmp_path):
    out = print_sudoers("--codex", str(fake_codex_npm(tmp_path)))
    first = out.splitlines()[0]
    assert first.endswith("/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex")
    keep = [ln for ln in out.splitlines() if ln.startswith("Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += ")]
    assert keep == ['Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += '
                    '"HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN"']


def test_print_sudoers_with_the_native_binary_path(tmp_path):
    npm_bin = fake_codex_npm(tmp_path)
    native = next(npm_bin.parents[1].glob("@openai/codex-linux-*/vendor/*/bin/codex"))
    assert "/.local/bin/codex" in print_sudoers("--codex", str(native))


def test_codex_path_that_is_not_codex_fails_naming_it(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex", "/usr/bin/true"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert "/usr/bin/true" in r.stderr


def test_codex_wrapper_without_its_platform_package_fails(tmp_path):
    npm_bin = fake_codex_npm(tmp_path)
    shutil.rmtree(next(npm_bin.parents[1].glob("@openai/codex-linux-*")))
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex", str(npm_bin)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and str(npm_bin) in r.stderr


def test_rerun_without_codex_keeps_the_rule_while_the_copy_exists(tmp_path):
    installed = tmp_path / "var/lib/harness-operator/.local/bin/codex"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex" in r.stdout
    assert "Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += " in r.stdout
    assert "opencode" not in r.stdout
    assert str(tmp_path) not in r.stdout


def test_codex_missing_value_prints_usage():
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert "usage:" in r.stderr and "--codex PATH" in r.stderr and "unbound variable" not in r.stderr
