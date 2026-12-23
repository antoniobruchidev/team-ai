"""scripts/setup-operator-user-macos.sh, as far as it can be tried without a Mac: its options, the sudo rule,
its record and the helpers. scripts/macos/test-operator.sh runs the whole of it on real Macs."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "setup-operator-user-macos.sh"
HOME = "/private/var/lib/harness-operator"


def run(*args: str, root: Path | None = None) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin"} | ({} if root is None else {"SETUP_OPERATOR_TEST_ROOT": str(root)})
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=30, env=env)


def print_sudoers(*extra: str, root: Path) -> str:
    r = run("--print-sudoers", "--owner", "someone", *extra, root=root)
    assert r.returncode == 0, r.stderr
    return r.stdout


def block(start: str, end: str) -> str:
    text = SCRIPT.read_text()
    i = text.index(start)
    return text[i:text.index(end, i)]


def code() -> list[str]:
    return [line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]


def fake_codex(tmp_path: Path, arch: str = "arm64") -> Path:
    triple, pkg = {"arm64": ("aarch64-apple-darwin", "codex-darwin-arm64"),
                   "x86_64": ("x86_64-apple-darwin", "codex-darwin-x64")}[arch]
    nm = tmp_path / "prefix/node_modules"
    (nm / "@openai/codex/bin").mkdir(parents=True)
    (nm / "@openai/codex/bin/codex.js").write_text("")
    native = nm / "@openai" / pkg / "vendor" / triple / "bin/codex"
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o755)
    (nm / ".bin").mkdir()
    (nm / ".bin/codex").symlink_to("../@openai/codex/bin/codex.js")
    return nm / ".bin/codex"


# --- the sudo rule ---

def test_the_rule_names_only_the_operators_programs_kill_and_upload_pack(tmp_path):
    lines = print_sudoers(root=tmp_path).splitlines()
    assert lines[0] == f"someone ALL=(harness-operator) NOPASSWD: {HOME}/.local/bin/claude, /bin/kill"
    assert re.fullmatch(r"someone ALL=\(harness-operator\) NOPASSWD: /\S+/git-upload-pack", lines[1])
    # macOS keeps SSH_AUTH_SOCK through sudo: the Operator is not told where the owner's SSH agent is.
    assert lines[2:] == ['Defaults>harness-operator env_keep -= "SSH_AUTH_SOCK", use_pty']


@pytest.mark.parametrize("arch", ["arm64", "x86_64"])
def test_the_rule_with_codex_alone(tmp_path, arch):
    out = print_sudoers("--no-claude", "--codex", str(fake_codex(tmp_path, arch)), root=tmp_path / "root")
    assert out.splitlines()[0].endswith(f"NOPASSWD: /bin/kill, {HOME}/.local/bin/codex")
    assert (f'Defaults!{HOME}/.local/bin/codex env_keep += "HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG '
            'HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN"') in out.splitlines()
    assert "claude" not in out and "*" not in out


def test_the_kept_variables_are_those_of_the_linux_script():
    def kept(script: Path) -> list[str]:
        return re.findall(r'env_keep \+= \\"([A-Z_ ]+)\\"', script.read_text())
    assert kept(SCRIPT) == kept(REPO / "scripts/setup-operator-user.sh") != []


@pytest.mark.parametrize("name", ["codex", "opencode", "claude"])
def test_a_run_without_the_option_keeps_the_rule_while_the_copy_exists(tmp_path, name):
    copy = tmp_path / HOME.lstrip("/") / ".local/bin" / name
    copy.parent.mkdir(parents=True)
    copy.write_text("")
    out = print_sudoers(*(["--no-claude"] if name != "opencode" else []), root=tmp_path)
    assert f"{HOME}/.local/bin/{name}" in out.splitlines()[0] and str(tmp_path) not in out


@pytest.mark.parametrize("option", ["--owner-reads-home", "--from-installer"])
def test_options_that_change_no_rule(tmp_path, option):
    assert print_sudoers(option, root=tmp_path) == print_sudoers(root=tmp_path)


@pytest.mark.parametrize("name", ["ALL", "a b", "x,root", "%admin", "#501", "+net", "a\nb ALL=(ALL) ALL", "-x", "harness-operator", "root"])
def test_an_owner_that_is_not_a_plain_name_never_reaches_the_rule(tmp_path, name):
    r = run("--print-sudoers", "--owner", name, root=tmp_path)
    assert r.returncode == 1 and r.stdout == "" and "--owner" in r.stderr


# --- options ---

def test_podman_is_refused_with_a_clear_sentence():
    r = run("--podman")
    assert r.returncode == 2 and "not available on a Mac" in r.stderr


@pytest.mark.parametrize("flag", ["--owner", "--repo", "--opencode", "--codex", "--python"])
def test_a_flag_without_its_value_prints_the_usage(flag):
    r = run("--print-sudoers", flag)
    assert r.returncode == 2 and "usage:" in r.stderr and "unbound" not in r.stderr


def test_no_claude_and_no_codex_is_refused(tmp_path):
    r = run("--print-sudoers", "--no-claude", root=tmp_path)
    assert r.returncode == 2 and "--codex" in r.stderr


def test_a_codex_path_that_is_not_codex_is_refused_by_name(tmp_path):
    r = run("--print-sudoers", "--codex", "/usr/bin/true", root=tmp_path)
    assert r.returncode == 1 and "/usr/bin/true" in r.stderr


@pytest.mark.skipif(sys.platform == "darwin", reason="says what happens elsewhere")
@pytest.mark.parametrize("args", [[], ["--uninstall"], ["--uninstall", "--delete-work"]])
def test_it_changes_nothing_on_another_system(args):
    r = run(*args)
    assert r.returncode == 1 and "only for macOS" in r.stderr


# --- what macOS has, and what root may run ---

def test_it_uses_nothing_that_macos_lacks():
    text = "\n".join(code())
    for missing in (r"stat -c", r"mv -T", r"\bgetent\b", r"\buseradd\b", r"\busermod\b", r"/proc\b", r"\bmapfile\b",
                    r"\breadarray\b", r"declare -A", r"\$\{\w+(,,|\^\^)", r"\bsed -i\b", r"\bBASHPID\b", r"chmod \S+ --"):
        assert not re.search(missing, text), missing


def test_root_finds_no_program_in_a_folder_of_the_person():
    # macOS sets no secure_path, so root would get the person's own PATH, with Homebrew's folder first.
    assert SCRIPT.read_text().startswith("#!/bin/bash\n")
    lines = [line for line in code() if line.strip()]
    assert lines[1:3] == ["export PATH=/usr/bin:/bin:/usr/sbin:/sbin", "umask 022"]


def test_root_never_runs_the_given_python():
    used = [line for line in code() if '"$PYTHON" -' in line]
    assert len(used) == 3 and all(line.strip().startswith('as_operator "$PYTHON" -I ') for line in used), used


def test_no_pipeline_ends_in_grep_q():
    assert not [line for line in code() if "|" in line and "grep -q" in line]


def test_the_rule_is_checked_before_it_is_put_in_place():
    text = SCRIPT.read_text()
    assert text.index('visudo -cf "$TMP"') < text.index('mv -f "$TMP" "$SUDOERS"') < text.index('sudo -l -U "$OWNER"')


# --- the helpers ---

HELPERS = block("as_operator() {", "# --- the record")


def helper(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    script = tmp_path / "helper.sh"
    script.write_text(f'set -euo pipefail\n{HELPERS}\nsudo() {{ shift 3; "$@"; }}\n{command}\n')
    start = tmp_path / "start"
    start.mkdir(exist_ok=True)
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, cwd=start,
                          env={"PATH": "/usr/bin:/bin", "OP_USER": "x", "PYTHON": sys.executable})


def test_the_operators_programs_start_outside_the_persons_folder(tmp_path):
    assert helper(tmp_path, "as_operator pwd").stdout == "/\n"


@pytest.mark.parametrize("there", ["nothing", "an old copy", "a link to a folder", "a link to a file", "a folder"])
def test_a_program_takes_the_place_of_what_has_its_name(tmp_path, there):
    (tmp_path / "new").write_text("new")
    elsewhere, target = tmp_path / "elsewhere", tmp_path / "there"
    elsewhere.mkdir()
    (elsewhere / "file").write_text("precious")
    if there == "an old copy":
        target.write_text("old")
    elif there == "a folder":
        target.mkdir()
    elif there != "nothing":
        target.symlink_to(elsewhere if there == "a link to a folder" else elsewhere / "file")
    r = helper(tmp_path, f"copy_for_operator {tmp_path}/new {target}")
    assert [p.name for p in elsewhere.iterdir()] == ["file"] and (elsewhere / "file").read_text() == "precious"
    if there == "a folder":
        assert r.returncode != 0 and list(target.iterdir()) == []
    else:
        assert r.returncode == 0, r.stderr
        assert not target.is_symlink() and target.read_text() == "new" and target.stat().st_mode & 0o777 == 0o755


# --- the record, by which an uninstall knows what this setup made ---

RECORD = block("# --- the record", "# --- users and groups")


def record(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    script = tmp_path / "record.sh"
    script.write_text(f'set -euo pipefail\nfail() {{ echo "$*" >&2; exit 1; }}\nRECORD={tmp_path}/record\n{RECORD}\n'
                      f'stat() {{ echo "${{FAKE_STAT:-0 600}}"; }}\n{command}\n')
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})


GUID = "0A1B2C3D-0000-4000-8000-0123456789AB"


def test_a_record_is_read_as_it_was_written(tmp_path):
    r = record(tmp_path, f'USER_GUID={GUID} GROUP_GUID={GUID} MADE_LIB=1 MADE_BASE=0\nwrite_record\n'
                         'USER_GUID= GROUP_GUID= MADE_LIB=0 MADE_BASE=1\nread_record\n'
                         'echo "$USER_GUID $GROUP_GUID $MADE_LIB $MADE_BASE"')
    assert r.stdout == f"{GUID} {GUID} 1 0\n", r.stderr
    assert (tmp_path / "record").stat().st_mode & 0o777 == 0o600


def test_there_may_be_no_record(tmp_path):
    assert record(tmp_path, "read_record || echo none").stdout == "none\n"


@pytest.mark.parametrize("text", ["", "USER_GUID=x\n", f"USER_GUID={GUID}\n", "USER_GUID=$(touch planted)\n"])
def test_a_record_that_is_not_whole_is_refused(tmp_path, text):
    (tmp_path / "record").write_text(text)
    r = record(tmp_path, "read_record && echo read")
    assert r.returncode == 1 and r.stdout == "" and "record" in r.stderr
    assert not (tmp_path / "planted").exists()


def test_a_record_of_somebody_else_or_a_link_is_refused(tmp_path):
    good = f"USER_GUID={GUID}\nGROUP_GUID={GUID}\nMADE_LIB=0\nMADE_BASE=0\n"
    (tmp_path / "record").write_text(good)
    r = record(tmp_path, "FAKE_STAT='501 600'; read_record")
    assert r.returncode == 1
    (tmp_path / "record").rename(tmp_path / "real")
    (tmp_path / "record").symlink_to(tmp_path / "real")
    assert record(tmp_path, "read_record").returncode == 1


# --- the free id ---

def free_id(tmp_path: Path, dscl: str) -> subprocess.CompletedProcess:
    script = tmp_path / "id.sh"
    script.write_text(f'set -euo pipefail\nfail() {{ echo "$*" >&2; exit 1; }}\ndscl() {{\n{dscl}\n}}\n'
                      + block("free_id() {", "\n}\n") + "\n}\nfree_id\n")
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})


def test_the_id_is_free_as_a_user_and_as_a_group(tmp_path):
    # As with Nix, whose build users begin at 351.
    r = free_id(tmp_path, 'if [ "$3" = /Users ]; then printf "_a 350\\n_b   351\\nme 501\\n"; else printf "_g 352\\n_h 3530\\n"; fi')
    assert r.stdout == "353\n", r.stderr


@pytest.mark.parametrize("dscl", ["return 1", 'if [ "$3" = /Groups ]; then return 1; fi; echo "_a 350"', "true"])
def test_no_id_is_taken_when_the_used_ones_are_not_known(tmp_path, dscl):
    r = free_id(tmp_path, dscl)
    assert r.returncode != 0 and r.stdout == ""


# --- uninstall ---

def test_uninstall_reads_the_record_and_compares_the_users_before_it_deletes_anything():
    text = block("uninstall() {", "\n}\n")
    first = min(text.index(word) for word in ('rm -f "$SUDOERS"', "remove_folder", "dscl . -delete"))
    assert text.index("read_record") < first and text.index("check_ours") < first and text.index("DELETE_WORK") < first
    # Nobody can start a program as the Operator any more before its folders go.
    assert text.index('rm -f "$SUDOERS"') < text.index("stop_operator") < text.index("remove_folder")


def test_a_folder_is_removed_without_following_what_is_in_it(tmp_path):
    outside, folder = tmp_path / "outside", tmp_path / "base/folder"
    outside.mkdir()
    (outside / "keep").write_text("x")
    folder.mkdir(parents=True)
    (folder / "link").symlink_to(outside)
    (folder / "sub").mkdir()
    script = tmp_path / "remove.sh"
    script.write_text('set -euo pipefail\nfail() { echo "$*" >&2; exit 1; }\nchflags() { :; }\n'
                      + block("remove_folder() {", "\n}\n") + f"\n}}\nremove_folder {folder}\nremove_folder {folder}\n")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    assert list((tmp_path / "base").iterdir()) == [] and (outside / "keep").exists()


@pytest.mark.parametrize("there", ["nothing", "a dead link", "a keychain"])
def test_the_operator_gets_a_keychain_that_refuses_at_once(tmp_path, there):
    """Without one, storing a password opens a dialog on the owner's screen and waits, and so would a sign-in."""
    folder, system = tmp_path / "home/Library/Keychains", tmp_path / "System.keychain"
    system.write_text("system")
    folder.mkdir(parents=True)
    if there == "a dead link":
        (folder / "login.keychain-db").symlink_to(tmp_path / "gone")
    elif there == "a keychain":
        (folder / "login.keychain-db").write_text("own")
    step = "as_operator /bin/sh -c 'umask 077; mkdir" + block("as_operator /bin/sh -c 'umask 077; mkdir", "\n\n").split("mkdir", 1)[1]
    r = helper(tmp_path, f"OP_HOME={tmp_path}/home\n" + step.replace("/Library/Keychains/System.keychain", str(system)))
    assert r.returncode == 0, r.stderr
    assert (folder / "login.keychain-db").read_text() == ("own" if there == "a keychain" else "system")
