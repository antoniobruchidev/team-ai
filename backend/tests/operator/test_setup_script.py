import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "setup-operator-user.sh"


def print_sudoers(*extra: str, root: Path | None = None) -> str:
    """Runs the script in print mode: no root, nothing on the system changes. With `root`, the
    script looks for installed copies under it instead of on the machine."""
    env = None if root is None else {**os.environ, "SETUP_OPERATOR_TEST_ROOT": str(root)}
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone", *extra],
                       capture_output=True, text=True, timeout=30, env=env)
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
    assert "*" not in line
    assert "NOPASSWD" in out.splitlines()[0] and "opencode" in out.splitlines()[0]


def test_env_keep_has_no_provider_keys():
    # OpenCode gets only its proxy token (in its config), so no provider key name is kept through sudo.
    out = print_sudoers("--opencode", "/usr/bin/true")
    line = next(ln for ln in out.splitlines() if ln.startswith("Defaults!"))
    assert line == ('Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += '
                    '"OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME"')
    keys = {p["api_key_env"] for p in yaml.safe_load((REPO / "config" / "models.yaml").read_text())["providers"].values()
            if p.get("api_key_env")}
    assert keys and "OPENAI_API_KEY" in keys
    names = set(re.search(r'"([^"]*)"', line).group(1).split())
    assert not (names & keys)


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


def _block(start: str, end: str) -> str:
    text = SCRIPT.read_text()
    i = text.index(start)
    return text[i:text.index(end, i)]


def run_codex_step(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess, list[list[str]], Path]:
    """Step 3c alone, not as root: shims log each install/chown/cp/mv and drop the ownership
    (-o/-g, chown) a non-root run cannot set. Returns the run, the logged calls and $OP_HOME."""
    shims, log, home, tmp = tmp_path / "shims", tmp_path / "calls.log", tmp_path / "home", tmp_path / "t"
    for d in (shims, home / ".local" / "bin", tmp):
        d.mkdir(parents=True, exist_ok=True)
    for name in ("install", "chown", "cp", "mv"):
        real = shutil.which(name, path="/usr/bin:/bin")
        shim = shims / name
        shim.write_text(f"""#!/bin/bash
printf '%s\\0' {name} "$@" >> "$SHIM_LOG"; printf '\\n' >> "$SHIM_LOG"
[ "{name}" = cp ] && [ -n "${{SHIM_FAIL_CP:-}}" ] && exit 1
[ "{name}" = chown ] && exit 0
args=(); skip=0
for a in "$@"; do
  if [ $skip = 1 ]; then skip=0; continue; fi
  if [ "{name}" = install ] && {{ [ "$a" = -o ] || [ "$a" = -g ]; }}; then skip=1; continue; fi
  args+=("$a")
done
exec {real} "${{args[@]}}"
""")
        shim.chmod(0o755)
    src = tmp_path / "prefix/node_modules/.bin/codex"
    if not src.is_symlink():
        src = fake_codex_npm(tmp_path)
    script = tmp_path / "step3c.sh"
    script.write_text("set -euo pipefail\n" + _block("resolve_codex_vendor() {", "\n# The sudo rules")
                      + "\n" + _block("# 3c.", "# 4."))
    run = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, timeout=30,
        env={"PATH": f"{shims}:/usr/bin:/bin", "SHIM_LOG": str(log), "TMPDIR": str(tmp),
             "OP_HOME": str(home), "OP_USER": "harness-operator",
             "CODEX_SRC": str(src), **env})
    calls = [line.split("\0")[:-1] for line in log.read_text().splitlines()] if log.exists() else []
    return run, calls, home


def test_codex_copy_is_root_owned_and_staged_outside_the_operators_home(tmp_path):
    run, calls, home = run_codex_step(tmp_path)
    assert run.returncode == 0, run.stderr
    lib = home / ".local" / "lib" / "codex"
    for call in calls:
        name, args = call[0], call[1:]
        if name == "cp":  # root copies only into its own staging dir
            assert not args[-1].startswith(str(home)), call
        if name in ("chown", "install") and any(str(lib) in a for a in args) or name == "chown":
            assert "harness-operator" not in " ".join(args), call
    assert any(c[0] == "chown" and c[1:3] == ["-R", "root:root"] for c in calls)
    # The source's own modes may be group-writable (umask 002); the copy is not.
    assert all(p.stat().st_mode & 0o022 == 0 for p in [lib, *lib.rglob("*")])
    assert any(c[0] == "mv" and c[-1] == str(lib) for c in calls)
    assert (lib / "bin" / "codex").is_file() and lib.stat().st_mode & 0o777 == 0o755
    assert f"exec {lib}/bin/codex" in (home / ".local" / "bin" / "codex").read_text()
    assert list((tmp_path / "t").iterdir()) == []  # the staging dir is gone
    run, _, _ = run_codex_step(tmp_path)  # a re-run replaces the copy
    assert run.returncode == 0, run.stderr
    assert (lib / "bin" / "codex").is_file() and not (lib / "codex").exists()


def test_a_failed_codex_copy_leaves_no_staging_dir(tmp_path):
    run, _, home = run_codex_step(tmp_path, SHIM_FAIL_CP="1")
    assert run.returncode != 0
    assert list((tmp_path / "t").iterdir()) == []
    assert not (home / ".local" / "lib" / "codex").exists()


def test_print_sudoers_with_podman_grants_the_wrapper_as_the_containers_user_only(tmp_path):
    lines = print_sudoers("--podman").splitlines()
    assert "someone ALL=(harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman" in lines
    assert not any("(harness-operator)" in l and "teamai-podman" in l for l in lines)
    assert "podman" not in print_sudoers(root=tmp_path)  # an empty root: no wrapper installed


def test_rerun_without_podman_keeps_its_rule_while_the_wrapper_exists(tmp_path):
    installed = tmp_path / "usr/local/libexec/teamai-podman"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "someone ALL=(harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman" in r.stdout.splitlines()


def test_podman_wrapper_sets_the_runtime_dir_and_execs_podman():
    text = (REPO / "scripts" / "teamai-podman").read_text()
    assert "XDG_RUNTIME_DIR=/run/user/$(id -u)" in text
    assert "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus" in text
    assert 'exec /usr/bin/podman --events-backend=file "$@"' in text
    assert "cgroupfs" not in text.replace("systemd cgroup manager", "")


def next_subid_start(tmp_path: Path, subuid: str = "", subgid: str = "") -> str:
    """The script's next_subid_start against fake /etc/subuid and /etc/subgid under a test root."""
    (tmp_path / "etc").mkdir(exist_ok=True)
    (tmp_path / "etc/subuid").write_text(subuid)
    (tmp_path / "etc/subgid").write_text(subgid)
    script = tmp_path / "subid.sh"
    script.write_text("set -euo pipefail\n" + _block("next_subid_start() {", "\n# Prints the vendor") + "\nnext_subid_start\n")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_subid_range_starts_above_an_existing_owner_range(tmp_path):
    assert next_subid_start(tmp_path, "someone:100000:65536\n", "someone:100000:65536\n") == "165536"


def test_subid_range_is_never_inside_a_gap_and_considers_both_files(tmp_path):
    uid = "a:100000:65536\nb:300000:65536\n"
    assert next_subid_start(tmp_path, uid, "a:100000:65536\n") == "365536"
    assert next_subid_start(tmp_path, "a:100000:65536\n", uid) == "365536"


def test_subid_range_with_no_files_starts_at_100000(tmp_path):
    assert next_subid_start(tmp_path) == "100000"


def test_podman_step_makes_the_containers_user_with_its_own_range_and_linger():
    text = SCRIPT.read_text()
    assert "CT_USER=harness-containers" in text
    assert "CT_HOME=/var/lib/harness-containers" in text
    # its own subuid/subgid range (never the operator's), lingering, home 700
    for needle in ('usermod --add-subuids "$SUB_START-$SUB_END" "$CT_USER"',
                   'usermod --add-subgids "$SUB_START-$SUB_END" "$CT_USER"',
                   'loginctl enable-linger "$CT_USER"',
                   'install -d -o "$CT_USER" -g "$CT_USER" -m 700 "$CT_HOME"'):
        assert needle in text


def test_podman_step_adds_a_range_only_when_the_containers_user_has_none():
    text = _block("# 3d.", "# 3c.")
    assert 'grep -q "^$CT_USER:" /etc/subuid' in text and 'grep -q "^$CT_USER:" /etc/subgid' in text
    assert "$OP_USER" not in text
    assert "100000-165535" not in text


OP_CHECK = r'''  if sudo -l -U "$OP_USER" 2>/dev/null | grep -E "\\(([^):]*,)? *($CT_USER|ALL) *(,[^):]*)?( *:[^)]*)?\\)" >/dev/null; then'''
OWNER_CHECK = r'''  if ! sudo -l -U "$OWNER" 2>/dev/null | grep -E "\\($CT_USER( *:[^)]*)?\\).*$PODMAN_WRAPPER" >/dev/null; then'''


def test_the_installed_sudo_rules_are_read_back_after_they_are_moved_into_place():
    text = SCRIPT.read_text()
    moved = text.index('mv "$TMP" "$SUDOERS"')
    for line in (OP_CHECK, OWNER_CHECK):
        assert text.count(line) == 1, line
        assert text.index(line) > moved, line
    assert "sudo -n -u \"$CT_USER\" true" not in text


def run_readback(tmp_path, operator_listing: str, owner_listing: str):
    """The read-back snippet of the script against a stub `sudo -l -U <user>` printing the given listings."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "sudo").write_text('#!/bin/bash\nif [ "$3" = opuser ]; then cat "$OPL"; else cat "$OWL"; fi\n')
    (stub / "sudo").chmod(0o755)
    (tmp_path / "op.txt").write_text(operator_listing)
    (tmp_path / "ow.txt").write_text(owner_listing)
    snippet = _block("# The installed rules, read back", "# 10.")
    script = tmp_path / "rb.sh"
    script.write_text('set -euo pipefail\nwith_podman() { return 0; }\nOP_USER=opuser OWNER=someone CT_USER=harness-containers\n'
                      'PODMAN_WRAPPER=/usr/local/libexec/teamai-podman\n' + snippet)
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                          env={"PATH": f"{stub}:/usr/bin:/bin", "OPL": str(tmp_path / "op.txt"), "OWL": str(tmp_path / "ow.txt")})


WRAPPER_RULE = "    (harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman\n"
OP_FINE = "    (harness-operator) NOPASSWD: /usr/bin/kill\n"


def test_readback_passes_when_only_the_owner_can_reach_the_containers_user(tmp_path):
    r = run_readback(tmp_path, OP_FINE, WRAPPER_RULE)
    assert r.returncode == 0, r.stderr
    for rule in ("    (root) /usr/bin/true\n", "    (harness-operator, root : harness-operator) NOPASSWD: /usr/bin/kill\n",
                 "    (harness-containers-x) /usr/bin/true\n", "    (ALLOWED) /usr/bin/true\n"):
        r = run_readback(tmp_path, OP_FINE + rule, WRAPPER_RULE)
        assert r.returncode == 0, (rule, r.stderr)


def test_readback_fails_on_any_operator_rule_that_runs_as_the_containers_user(tmp_path):
    for rule in ("    (harness-containers) ALL\n", "    (harness-containers : harness-containers) NOPASSWD: ALL\n", WRAPPER_RULE,
                 "    (ALL) ALL\n", "    (ALL : ALL) ALL\n", "    (root, harness-containers) ALL\n", "    (harness-containers, root : ALL) ALL\n"):
        r = run_readback(tmp_path, OP_FINE + rule, WRAPPER_RULE)
        assert r.returncode != 0 and "opuser has a sudo rule" in r.stderr, rule


def test_readback_fails_when_the_owner_lacks_the_wrapper_rule_as_the_containers_user(tmp_path):
    for listing in ("", "    (harness-operator) NOPASSWD: /usr/local/libexec/teamai-podman\n",
                    "    (harness-containers) NOPASSWD: /usr/bin/true\n"):
        r = run_readback(tmp_path, OP_FINE, listing)
        assert r.returncode != 0 and "someone has no sudo rule" in r.stderr, listing


def test_readback_catches_an_operator_rule_early_in_a_long_listing(tmp_path):
    # grep -q would exit at the first match; the listing's writer then dies of SIGPIPE and, under pipefail,
    # the pipeline fails, so the check would pass. Reading the whole listing keeps it failing.
    filler = "    (harness-operator) NOPASSWD: /usr/bin/kill\n" * 50000
    r = run_readback(tmp_path, "    (harness-containers) ALL\n" + filler, WRAPPER_RULE)
    assert r.returncode != 0 and "opuser has a sudo rule" in r.stderr, r.stderr
    r = run_readback(tmp_path, OP_FINE, WRAPPER_RULE + filler)
    assert r.returncode == 0, r.stderr


def test_no_pipeline_in_the_script_ends_in_grep_q():
    assert not [line for line in SCRIPT.read_text().splitlines() if "|" in line and "grep -q" in line]


def test_the_podman_step_prints_how_to_remove_containers_left_under_the_operator():
    text = SCRIPT.read_text()
    hint = 'sudo -u $OP_USER podman rm -f --filter label=teamai.install'
    done = text.index("# 10. What is left for the owner.")
    assert hint in text[done:] and 'if [ "$WITH_PODMAN" -eq 1 ]' in text[done:text.index("cat <<DONE")]


def test_the_operators_home_is_closed_to_the_owner_unless_the_flag_is_given():
    text = SCRIPT.read_text()
    assert "OWNER_READS_HOME=0" in text and "--owner-reads-home) OWNER_READS_HOME=1" in text
    assert 'OP_HOME_MODE=700\nif [ "$OWNER_READS_HOME" -eq 1 ]; then OP_HOME_MODE=750; fi' in text
    assert 'chmod "$OP_HOME_MODE" "$OP_HOME"' in text  # a run without the flag closes it again
    # the Operator's Claude login stays closed either way
    assert 'chmod g-rwx "$OP_HOME/.claude/.credentials.json"' in text
    # the closed-home check still runs when the flag is absent
    assert 'elif sudo -u "$OWNER" -g "$OP_USER" test -x "$OP_HOME"; then' in text


def test_the_flag_is_accepted_and_changes_no_sudo_rule():
    assert print_sudoers("--owner-reads-home") == print_sudoers()


def test_codex_only_rule_has_no_claude(tmp_path):
    out = print_sudoers("--no-claude", "--codex", str(fake_codex_npm(tmp_path)), root=tmp_path / "root")
    first = out.splitlines()[0]
    assert ".local/bin/claude" not in first
    assert first.endswith("NOPASSWD: /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex")


def test_no_claude_and_no_codex_is_refused(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--no-claude"], capture_output=True, text=True,
                       timeout=30, env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 2 and "--codex" in r.stderr


def installed_copy(root: Path, name: str) -> None:
    copy = root / "var/lib/harness-operator/.local/bin" / name
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text("")


def test_no_claude_keeps_the_rule_of_an_earlier_copy(tmp_path):
    installed_copy(tmp_path, "claude")
    out = print_sudoers("--no-claude", root=tmp_path)
    assert out.splitlines()[0].endswith("NOPASSWD: /var/lib/harness-operator/.local/bin/claude, /usr/bin/kill")


def run_tool_check(tmp_path: Path, *, owner_has_claude: bool = False, copies: tuple[str, ...] = (),
                   no_claude: int = 0, codex_src: str = "") -> subprocess.CompletedProcess:
    """Step 1b alone: which tools this run has, decided before anything is changed."""
    owner_home = tmp_path / "owner"
    (owner_home / ".local/bin").mkdir(parents=True, exist_ok=True)
    if owner_has_claude:
        (owner_home / ".local/bin/claude").write_text("")
        (owner_home / ".local/bin/claude").chmod(0o755)
    for name in copies:
        installed_copy(tmp_path / "root", name)
    script = tmp_path / "step1b.sh"
    script.write_text("set -euo pipefail\n" + _block("has_claude_copy() {", "\n# Podman's rule")
                      + "\n" + _block("# 1b.", "# 2.") + 'echo "NO_CLAUDE=$NO_CLAUDE"\n')
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path / "root"),
                               "OP_HOME": "/var/lib/harness-operator", "OWNER_HOME": str(owner_home),
                               "NO_CLAUDE": str(no_claude), "CODEX_SRC": codex_src})


def test_an_owner_with_claude_code_gets_it_copied_as_before(tmp_path):
    r = run_tool_check(tmp_path, owner_has_claude=True)
    assert r.returncode == 0 and r.stdout == "NO_CLAUDE=0\n" and r.stderr == ""


@pytest.mark.parametrize("have", [{"codex_src": "/x/codex"}, {"copies": ("codex",)}, {"copies": ("claude",)}])
def test_without_claude_code_the_run_goes_on_and_says_so_in_one_line(tmp_path, have):
    r = run_tool_check(tmp_path, **have)
    assert r.returncode == 0, r.stderr
    note, state = r.stdout.splitlines()
    assert "no Claude Code at" in note and state == "NO_CLAUDE=1"


def test_without_either_tool_the_run_is_refused(tmp_path):
    r = run_tool_check(tmp_path)
    assert r.returncode == 1 and "no Claude Code at" in r.stderr and "--codex" in r.stderr
    r = run_tool_check(tmp_path, owner_has_claude=True, no_claude=1)
    assert r.returncode == 2 and "--codex" in r.stderr


def test_the_tools_are_checked_before_anything_is_changed():
    text = SCRIPT.read_text()
    assert text.index("# 1b.") < text.index('useradd --system --home-dir "$OP_HOME"')


@pytest.mark.parametrize("no_claude", [0, 1])
def test_claude_code_is_copied_only_when_wanted(tmp_path, no_claude):
    # Step 3 with `install`, `ln` and `chown` replaced by functions that only log.
    (tmp_path / "claude").write_text("")
    (tmp_path / "claude").chmod(0o755)
    script = tmp_path / "step3.sh"
    script.write_text('set -euo pipefail\n'
                      'install() { echo "install $*"; }\nln() { echo "ln $*"; }\nchown() { echo "chown $*"; }\n'
                      + _block("# 3. A copy", "# 3b."))
    (tmp_path / ".local/bin").mkdir(parents=True)
    (tmp_path / ".local/bin/claude").symlink_to(tmp_path / "claude")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "OP_HOME": "/op", "OP_USER": "harness-operator",
                            "OWNER_HOME": str(tmp_path), "NO_CLAUDE": str(no_claude)})
    assert r.returncode == 0, r.stderr
    assert "/op/.local/bin" in r.stdout  # OpenCode and Codex are copied there too
    assert ("claude" in r.stdout) is (no_claude == 0)


def run_closing_text(tmp_path: Path, claude: bool, codex: bool) -> str:
    script = tmp_path / "step10.sh"
    script.write_text(f"set -euo pipefail\nwith_claude() {{ {str(claude).lower()}; }}\n"
                      f"with_codex() {{ {str(codex).lower()}; }}\n" + SCRIPT.read_text()[SCRIPT.read_text().index("# 10."):])
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "WITH_PODMAN": "0", "REPO": "/repo", "OP_USER": "op",
                            "OP_HOME": "/op", "OP_FILES": "/files", "REPOS": "/repos", "OWNER": "someone"})
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.mark.parametrize("claude,codex", [(True, True), (True, False), (False, True)])
def test_the_closing_text_has_sign_in_lines_only_for_what_is_installed(tmp_path, claude, codex):
    out = run_closing_text(tmp_path, claude, codex)
    assert ("sudo -iu op /op/.local/bin/claude\nthen /login\n\n" in out) is claude
    assert ("sudo -iu op /op/.local/bin/codex login --device-auth\n\n" in out) is codex
    assert "HARNESS_OPERATOR_REPOS=/repos\n\n" in out and "\n\nThen restart the backend.\n" in out


def test_codex_login_stays_closed_when_the_home_is_open():
    text = SCRIPT.read_text()
    step2 = _block("# 2.", "# 3. A copy")
    for login in ("$OP_HOME/.claude/.credentials.json", "$OP_HOME/.codex/auth.json"):
        assert f'chmod g-rwx "{login}"' in step2
    checks = _block("# 8.", "# 9.")
    assert 'for LOGIN in "$OP_HOME/.claude/.credentials.json" "$OP_HOME/.codex/auth.json"; do' in checks
    assert 'if sudo -u "$OWNER" -g "$OP_USER" test -r "$LOGIN"; then' in checks
    assert text.index('test -r "$LOGIN"') < text.index("# 9.")
