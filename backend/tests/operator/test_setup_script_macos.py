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
RUN = "/private/var/lib/harness/bin/run-as-operator"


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

def test_the_rule_names_only_the_way_into_the_operators_session_and_kill(tmp_path):
    """Nothing of the Operator's own is in it: started from the owner's desktop session, it could act as the owner."""
    assert print_sudoers(root=tmp_path).splitlines() == [
        f"someone ALL=(root) NOPASSWD: {RUN}",
        "someone ALL=(harness-operator) NOPASSWD: /bin/kill",
        # macOS keeps SSH_AUTH_SOCK through sudo: the Operator is not told where the owner's SSH agent is.
        'Defaults>harness-operator env_keep -= "SSH_AUTH_SOCK", use_pty',
        f'Defaults!{RUN} env_keep -= "SSH_AUTH_SOCK"',
    ]


@pytest.mark.parametrize("arch", ["arm64", "x86_64"])
def test_the_rule_with_codex_alone(tmp_path, arch):
    lines = print_sudoers("--no-claude", "--codex", str(fake_codex(tmp_path, arch)), root=tmp_path / "root").splitlines()
    kept = '"HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN"'
    # Through both sudos: into the launcher, and from it to Codex.
    assert f"Defaults!{RUN} env_keep += {kept}" in lines
    assert f"Defaults!{HOME}/.local/bin/codex env_keep += {kept}" in lines
    assert lines[:2] == [f"someone ALL=(root) NOPASSWD: {RUN}", "someone ALL=(harness-operator) NOPASSWD: /bin/kill"]
    assert "*" not in "".join(lines) and "SETENV" not in "".join(lines)


def test_the_kept_variables_are_those_of_the_linux_script():
    def kept(script: Path) -> list[str]:
        return re.findall(r'"((?:HARNESS|OPENCODE)_\w+ [A-Z_ ]+)\\?"', script.read_text())
    assert sorted(kept(SCRIPT)) == sorted(kept(REPO / "scripts/setup-operator-user.sh")) and len(kept(SCRIPT)) == 2


@pytest.mark.parametrize("name", ["codex", "opencode"])
def test_a_run_without_the_option_keeps_the_variables_while_the_copy_exists(tmp_path, name):
    copy = tmp_path / HOME.lstrip("/") / ".local/bin" / name
    copy.parent.mkdir(parents=True)
    copy.write_text("")
    out = print_sudoers(root=tmp_path)
    assert f"Defaults!{HOME}/.local/bin/{name} env_keep" in out and str(tmp_path) not in out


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


def codex_check(tmp_path: Path, says: str, listed: str | None) -> subprocess.CompletedProcess:
    codex = tmp_path / "vendor" / "bin" / "codex"
    codex.parent.mkdir(parents=True)
    codex.write_text(f"#!/bin/sh\n{says}\n")
    codex.chmod(0o755)
    if listed is not None:
        (tmp_path / "checked").write_text(listed)
    return subprocess.run(["bash", "-c", f'set -euo pipefail\nCODEX_CHECKED="{tmp_path}/checked"\nas_owner() {{ "$@"; }}\n'
                           + 'fail() { echo "$*" >&2; exit 9; }\n' + block("check_codex_version() {", "\n}\n") + "\n}\n"
                           + f'check_codex_version "{tmp_path}/vendor"; echo went on'], capture_output=True, text=True, timeout=20)


LISTED = "# 0.169.0 is only named here\n\n0.169.1 51542779838\n"


def test_a_codex_that_was_checked_on_a_mac_is_taken(tmp_path):
    r = codex_check(tmp_path, "echo codex-cli 0.169.1", LISTED)
    assert r.returncode == 0 and r.stdout == "went on\n", r.stderr


@pytest.mark.parametrize("says, named", [("echo codex-cli 0.169.0", "Codex 0.169.0 was not"), ("echo codex-cli 0.169.10", "Codex 0.169.10 was not"),
                                         ("echo codex-cli 0.169", "Codex 0.169 was not"), ("echo codex-cli '#'", "Codex # was not"),
                                         ("echo codex-cli 51542779838", "was not"), ("exit 1", "does not say its version")])
def test_another_codex_is_refused_with_what_to_do(tmp_path, says, named):
    r = codex_check(tmp_path, says, LISTED)
    assert r.returncode == 9 and named in r.stderr and "npm install -g @openai/codex@0.169.1" in r.stderr
    assert "nothing was changed" in r.stderr.lower()


@pytest.mark.parametrize("listed", [None, "", "# nothing\n"])
def test_without_the_list_no_codex_is_taken(tmp_path, listed):
    r = codex_check(tmp_path, "echo codex-cli 0.169.1", listed)
    assert r.returncode == 9 and "checked" in r.stderr


def test_the_version_is_asked_before_anything_is_made():
    text = "\n".join(code())
    assert text.index('check_codex_version "$CX_VENDOR"') < text.index("write_record\nfi")
    assert text.index("as_owner() {") < text.index('check_codex_version "$CX_VENDOR"')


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
    assert len(used) == 3 and all(re.match(r'\s*(told="\$\()?as_operator "\$PYTHON" -I ', line) for line in used), used


def test_no_pipeline_ends_in_grep_q():
    assert not [line for line in code() if "|" in line and "grep -q" in line]


def test_the_rule_is_checked_before_it_is_put_in_place():
    text = block("put_rule() {", "\n}\n")
    assert text.index('visudo -cf "$tmp"') < text.index('mv -f "$tmp" "$SUDOERS"')
    whole = SCRIPT.read_text()
    assert whole.index("sudoers_text | put_rule") < whole.index('sudo -l -U "$OWNER"')


def test_the_operator_gets_a_terminal_of_its_own_before_any_of_its_programs_runs():
    """An uninstall removes the rule, and what is left of the home may have been changed by the Operator."""
    steps = [line.strip() for line in code()]
    steps = steps[steps.index('if [ "$UNINSTALL" -eq 1 ]; then uninstall; exit 0; fi'):]
    first = next(i for i, line in enumerate(steps) if line.startswith("as_operator ") or line.startswith("if as_operator "))
    assert any("pty_text | put_rule" in line for line in steps[:first])
    assert 'profile_text | put_program "$PROFILE" 644' in steps[:first]
    # The three that do not run under the profile are macOS's own programs, two of them setuid: a sandbox stops those.
    assert re.findall(r"in_its_session (\S+)", "\n".join(code())) == [
        "/usr/bin/sandbox-exec", "/usr/bin/getconf", "/usr/bin/crontab", "/usr/bin/at"]


def test_the_operators_programs_are_never_started_from_the_persons_session():
    launcher = block("launcher_text() {", "\n}\n").splitlines()
    starts = [line for line in code() if re.search(r'sudo\b.*-u "?\$OP_USER', line)]
    assert len(starts) == 3 and all("asuser" in line or line in launcher for line in starts), starts


def test_the_folders_are_checked_before_the_record_is_written_and_before_an_uninstall():
    text = SCRIPT.read_text()
    main = text[text.index("# 2. The folders around"):]
    assert main.index("check_folders") < main.index("write_record")
    text = block("uninstall() {", "\n}\n")
    assert text.index("check_folders") < text.index('rm -f "$SUDOERS"')


# --- the way into the Operator's session ---

def launcher(tmp_path: Path, *args: str, uid: str = "351", euid: str = "0") -> tuple[subprocess.CompletedProcess, list[str]]:
    """The launcher that the setup writes, with a launchctl that says it is in the session of `uid`."""
    made, log = tmp_path / "run-as-operator", tmp_path / "log"
    script = tmp_path / "write.sh"
    script.write_text(f"OP_USER=harness-operator OP_HOME={HOME} OP_ID=351 GIT_DIR=/usr/bin RUN={made} PROFILE=/p/operator.sb\n"
                      + block("launcher_text() {", "\n}\n") + "\n}\nlauncher_text\n")
    text = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=True).stdout
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "launchctl").write_text(
        f'#!/bin/bash\nif [ "$1" = manageruid ]; then echo {uid}; exit; fi\n'
        f'printf "%s\\n" launchctl "$@" - >>{log}\nif [ "$1" = asuser ]; then shift 2; exec "$@"; fi\n')
    (fake / "sudo").write_text(f'#!/bin/bash\nprintf "%s\\n" sudo "$@" - >>{log}\n')
    for f in fake.iterdir():
        f.chmod(0o755)
    assert "/bin/launchctl" in text and "/usr/bin/sudo" in text and "$EUID" in text
    made.write_text(text.replace("/bin/launchctl", str(fake / "launchctl")).replace("/usr/bin/sudo", str(fake / "sudo"))
                    .replace("$EUID", euid))
    made.chmod(0o755)
    r = subprocess.run(["bash", "-p", str(made), *args], capture_output=True, text=True, timeout=10)
    return r, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("name, program", [("claude", f"{HOME}/.local/bin/claude"), ("codex", f"{HOME}/.local/bin/codex"),
                                           ("opencode", f"{HOME}/.local/bin/opencode"), ("git-upload-pack", "/usr/bin/git-upload-pack")])
def test_the_launcher_goes_into_the_operators_session_and_then_becomes_it(tmp_path, name, program):
    odd = ["--flag", "a b", "", "$(id)", "-u", "root", "*"]
    r, log = launcher(tmp_path, name, *odd)
    assert r.returncode == 0, r.stderr
    question = log.index("sudo"), log.index("-", log.index("sudo"))
    assert log[question[0]:question[1]][:6] == ["sudo", "-n", "-u", "harness-operator", "--", "/bin/sh"]
    del log[question[0]:question[1] + 1]
    assert log == ["launchctl", "asuser", "351", str(tmp_path / "run-as-operator"), "--inside", name, *odd, "-",
                   "sudo", "-n", "-H", "-u", "harness-operator", "--", "/usr/bin/env", "SHELL=/bin/bash", "/usr/bin/sandbox-exec", "-f", "/p/operator.sb", program, *odd, "-"]


def test_only_codex_leaves_the_operators_profile_and_only_into_its_own_sandbox():
    script = 'CX_LIB=/private/var/lib/harness/codex\n' + block("profile_text() {", "\n}\n") + "\n}\nprofile_text"
    lines = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.splitlines()
    assert lines[:4] == ["(version 1)", "(allow default)", '(deny mach-lookup (global-name "com.apple.UNCUserNotification") (xpc-service-name-prefix ""))',
                         '(deny mach-lookup (global-name-prefix "com.apple.audio.") (global-name-prefix "com.apple.server.bluetooth")'
                         ' (global-name-prefix "com.apple.bluetooth"))']
    assert "(deny job-creation)" in lines and '(deny network-outbound (literal "/private/var/run/cupsd"))' in lines
    free = [line for line in lines if "no-sandbox" in line]
    assert len(free) == 2 and all("(subpath" not in line and "regex" not in line for line in free)
    assert free[0].endswith('(literal "/bin/ps") (literal "/usr/bin/top"))')
    assert free[1].endswith('(require-all (literal "/usr/bin/sandbox-exec") (process-path "/private/var/lib/harness/codex/bin/codex")))')
    # The last rule that fits decides.
    assert lines.index('(deny process-exec* (literal "/usr/bin/sandbox-exec"))') < lines.index(free[1])


@pytest.mark.parametrize("args", [[], ["sh"], ["/bin/sh"], ["../claude"], ["--inside"], ["--inside", "sh"], ["-u", "root"], ["claude "],
                                  ["--inside", "--inside", "claude"]])
def test_the_launcher_starts_nothing_else(tmp_path, args):
    r, log = launcher(tmp_path, *args)
    assert r.returncode == 2 and log == []


@pytest.mark.parametrize("uid", ["501", "0", ""])
def test_the_launcher_starts_nothing_when_it_is_not_in_the_operators_session(tmp_path, uid):
    for args in (["claude"], ["--inside", "claude"]):
        r, log = launcher(tmp_path, *args, uid=uid)
        assert r.returncode == 1 and "session" in r.stderr and "sudo" not in log


def test_the_launcher_is_only_for_root(tmp_path):
    r, log = launcher(tmp_path, "claude", euid="501")
    assert r.returncode == 1 and log == []


# --- the helpers ---

HELPERS = block("in_its_session() {", "# --- the record")


def helper(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    script = tmp_path / "helper.sh"
    script.write_text(f'set -euo pipefail\n{HELPERS}\nlaunchctl() {{ shift 7; if [ "$1" = /usr/bin/sandbox-exec ]; then shift 3; fi; "$@"; }}\n{command}\n')
    start = tmp_path / "start"
    start.mkdir(exist_ok=True)
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, cwd=start,
                          env={"PATH": "/usr/bin:/bin", "OP_USER": "x", "OP_ID": "351", "PYTHON": sys.executable, "PROFILE": "/p"})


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


STAT = "-f '%u %Lp'" if sys.platform == "darwin" else "-c '%u %a'"


def leftovers(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    """`command` after the functions that remove; here root is who runs the test, and chflags is only noted."""
    body = block("remove_folder() {", "\n}\n") + "\n}\n" + block("remove_leftovers() {", "\n}\n") + "\n}\n"
    return subprocess.run(["bash", "-c", 'set -euo pipefail\nchflags() { echo "$*" >>"$SAID"; }\n'
                           f'stat() {{ command stat {STAT} "$3" | sed "s/^$(id -u) /0 /"; }}\n' + body + command],
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "SAID": str(tmp_path / "said")})


@pytest.mark.parametrize("at", ["mv", "rm"])
def test_what_a_killed_uninstall_left_is_removed_by_the_next(tmp_path, at):
    parent = tmp_path / "folders/ab"
    (parent / "theirs").mkdir(parents=True)
    (parent / "theirs/f").write_text("x")
    parent.chmod(0o755)
    r = leftovers(tmp_path, f"{at}() {{ kill -9 $$; }}\nremove_folder {parent}/theirs")
    assert r.returncode == -9 and len(list(parent.glob(".teamai-gone.*"))) == 1
    r = leftovers(tmp_path, f"remove_leftovers {parent}")
    assert r.returncode == 0, r.stderr
    assert not list(parent.glob(".teamai-gone.*"))
    assert "-R nouchg,nouappnd" in (tmp_path / "said").read_text().splitlines()[-1]  # else a locked file stops rm


def test_only_what_the_script_itself_left_is_removed(tmp_path):
    parent, victim = tmp_path / "ab", tmp_path / "victim"
    for folder in (parent / ".teamai-gone.open00", parent / ".teamai-gone.longername", parent / "other", victim):
        folder.mkdir(parents=True)
        (folder / "f").write_text("x")
    for closed in (parent / ".teamai-gone.longername", parent / "other", victim):
        closed.chmod(0o700)
    (parent / ".teamai-gone.link00").symlink_to(victim)
    (parent / ".teamai-gone.file00").write_text("x")
    parent.chmod(0o755)
    before = sorted(p.name for p in parent.iterdir())
    assert leftovers(tmp_path, f"remove_leftovers {parent}; remove_leftovers {tmp_path}/none").returncode == 0
    assert sorted(p.name for p in parent.iterdir()) == before and (victim / "f").exists()
    assert (parent / ".teamai-gone.open00/f").exists()
    (parent / ".teamai-gone.abcdef").mkdir(mode=0o700)
    parent.chmod(0o777)  # others could put something else in its place
    assert leftovers(tmp_path, f"remove_leftovers {parent}").returncode == 0
    assert (parent / ".teamai-gone.abcdef").exists()


def test_an_uninstall_looks_for_leftovers_where_it_removes_folders():
    text = block("uninstall() {", "\n}\n")
    line = next(line for line in text.splitlines() if "remove_leftovers" in line)
    assert all(where in line for where in ('"$BASE"', '"$LIB"', "/private/var/folders/*"))
    assert text.index("remove_leftovers") < text.index('rm -f "$RECORD"')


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


# --- what the Operator can open ---

@pytest.mark.parametrize("answer, code", [("yes", 0), ("no", 1)])
def test_an_answer_is_taken(tmp_path, answer, code):
    r = helper(tmp_path, f'fail() {{ echo "$*" >&2; exit 9; }}\nas_operator() {{ echo {answer}; }}\n'
                         'if can as_operator -r /x; then exit 0; else exit 1; fi')
    assert r.returncode == code, r.stderr


@pytest.mark.parametrize("says", ["return 1", "return 137", "kill -9 $BASHPID", "echo no; return 1", "true", "echo; echo no", "echo nothing"])
def test_no_answer_is_not_taken_for_a_no(tmp_path, says):
    """The Operator can kill the program that asks for it."""
    r = helper(tmp_path, f'fail() {{ echo "$*" >&2; exit 9; }}\nas_operator() {{ ( {says.replace("return", "exit")} ); }}\n'
                         'if can as_operator -r /x; then exit 0; else exit 1; fi')
    assert r.returncode == 9 and "/x" in r.stderr


def test_the_question_is_about_the_file(tmp_path):
    (tmp_path / "f").write_text("")
    for path, code in ((tmp_path / "f", 0), (tmp_path / "gone", 1)):
        r = helper(tmp_path, f'fail() {{ echo "$*" >&2; exit 9; }}\nif can as_operator -r {path}; then exit 0; else exit 1; fi')
        assert r.returncode == code, r.stderr


def test_nothing_is_taken_as_closed_from_a_bare_exit_status():
    assert not [line for line in code() if re.search(r"as_(operator|member) /bin/test\b", line)]


ENV = block("close_owners_files() {", "\n}\n") + "\n}\n"


def close_files(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'set -eu; umask 022\nfail() {{ echo "$*" >&2; exit 9; }}\nas_owner() {{ "$@"; }}\n{ENV}\nclose_owners_files "$1"',
                           "sh", str(repo)], capture_output=True, text=True)


def test_no_env_file_is_made_where_a_dead_link_leads(tmp_path):
    (tmp_path / "workflows").mkdir()
    (tmp_path / ".env").symlink_to(tmp_path / "elsewhere")
    r = close_files(tmp_path)
    assert r.returncode == 9 and "leads to nothing" in r.stderr and not (tmp_path / "elsewhere").exists()


@pytest.mark.parametrize("before", [None, "KEY=1\n"])
def test_the_env_file_is_there_and_closed(tmp_path, before):
    """One that is made later, by an editor, would be open to every user of the computer."""
    (tmp_path / "workflows").mkdir()
    if before is not None:
        (tmp_path / ".env").write_text(before)
        (tmp_path / ".env").chmod(0o644)
    r = close_files(tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / ".env").read_text() == (before or "") and (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700
    assert 'closed "$REPO/.env"\n' in SCRIPT.read_text() and "if [ -e \"$REPO/.env\" ]" not in SCRIPT.read_text()


# --- folders that only root may change ---

def root_only(tmp_path: Path, mode: str = "0 755", acl: str = "") -> subprocess.CompletedProcess:
    folder = tmp_path / "folder"
    folder.mkdir()
    return subprocess.run(["bash", "-c", 'set -eu\nfail() { echo "$*" >&2; exit 9; }\nstat() { echo "$MODE"; }\n'
                           'ls() { echo "drwxr-xr-x+ 3 root wheel 96 folder"; [ -z "$ACL" ] || echo "$ACL"; }\n'
                           + block("acl_opens() {", "\n}\n") + "\n}\n" + block("root_only() {", "\n}\n") + '\n}\nroot_only "$1"', "sh", str(folder)],
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "MODE": mode, "ACL": acl})


@pytest.mark.parametrize("mode, acl, fine", [
    ("0 755", "", True), ("0 700", "", True), ("0 1755", "", True), ("501 755", "", False), ("0 775", "", False), ("0 757", "", False),
    ("0 755", " 0: group:everyone deny delete", True), ("0 755", " 0: user:x allow list,search,readattr", True),
    ("0 755", " 0: user:harness-operator allow add_file", False), ("0 755", " 0: group:everyone inherited allow list,delete_child", False),
    ("0 755", " 0: group:everyone deny delete\n 1: user:x allow writesecurity", False),
])
def test_a_folder_that_others_can_change_is_refused_also_by_its_acl(tmp_path, mode, acl, fine):
    r = root_only(tmp_path, mode, acl)
    assert (r.returncode == 0) is fine, r.stderr


def test_the_folder_of_cron_is_the_systems_user_daemons_and_no_other_is():
    assert [line.split("#")[0].strip() for line in code() if re.match(r"\s*root_only \S+ \d", line)] == ["root_only /private/var/at 1"]


# --- the given Python ---

def python_check(tmp_path: Path, python: Path, writable: str) -> subprocess.CompletedProcess:
    """`writable`: the one path that the Operator is said to be able to write."""
    body = (block("way_to() {", "\n}\n") + "\n}\n" + block("check_python() {", "\n}\n") + "\n}\n")
    return subprocess.run(["bash", "-c", 'set -euo pipefail\nfail() { echo "$*" >&2; exit 9; }\nOP_USER=op\n'
                           'as_operator() { "$@"; }\ncan_change() { [ "$1" = "$WRITABLE" ]; }\nopen_below() { case "$WRITABLE" in "$1"/*) echo "$WRITABLE" ;; esac; }\n'
                           + body + '\nPYTHON="$1"\ncheck_python', "sh", str(python)],
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "WRITABLE": writable})


def test_every_part_of_the_given_python_must_be_closed_to_the_operator(tmp_path):
    python = tmp_path / "given" / "python3"
    python.parent.mkdir()
    step = tmp_path / "between" / "link"
    step.parent.mkdir()
    step.symlink_to(sys.executable)
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "folder").symlink_to(step.parent)  # a link on the way, whose own folder is on no other way
    python.symlink_to("../linked/folder/link")
    r = python_check(tmp_path, python, "/nothing")
    assert r.returncode == 0, r.stderr
    real, base = Path(sys.executable).resolve(), Path(sys.base_prefix)
    stdlib = Path(os.__file__).parent
    for part in (python.parent, tmp_path / "linked", tmp_path, step.parent, real, real.parent, Path("/"), base, stdlib, stdlib / "os.py", stdlib.parent):
        r = python_check(tmp_path, python, str(part))
        assert r.returncode == 9 and str(part) in r.stderr, part


@pytest.mark.parametrize("owner, writable, acl, answer", [
    ("root", "no", "", 1), ("harness-operator", "no", "", 0), ("root", "yes", "", 0),
    # `test -w` says no to a folder where one may only add files, and to a file whose rights one may change.
    ("root", "no", " 0: user:harness-operator allow add_file", 0), ("root", "no", " 0: group:everyone allow writesecurity", 0),
    ("root", "no", " 0: group:everyone deny delete", 1),
])
def test_what_counts_as_changeable(tmp_path, owner, writable, acl, answer):
    r = helper(tmp_path, 'fail() { echo "$*" >&2; exit 9; }\nstat() { echo "$OWNER_"; }\nls() { echo x; [ -z "$ACL" ] || echo "$ACL"; }\n'
               'as_operator() { echo "$WRITABLE"; }\n' + block("acl_opens() {", "\n}\n") + "\n}\n" + block("can_change() {", "\n}\n")
               + f"\n}}\nOP_USER=harness-operator OWNER_={owner} WRITABLE={writable} ACL='{acl}'\nif can_change /x; then exit 0; else exit 1; fi")
    assert r.returncode == answer, r.stderr


@pytest.mark.parametrize("fails", ["stat", "ls"])
def test_a_look_that_fails_is_not_taken_for_closed(tmp_path, fails):
    r = helper(tmp_path, 'fail() { echo "$*" >&2; exit 9; }\nstat() { echo root; }\nls() { echo x; }\nas_operator() { echo no; }\n'
               + f"{fails}() {{ return 1; }}\n" + block("acl_opens() {", "\n}\n") + "\n}\n" + block("can_change() {", "\n}\n")
               + "\n}\nOP_USER=harness-operator\nif can_change /x; then exit 0; else exit 1; fi")
    assert r.returncode == 9 and "/x" in r.stderr


@pytest.mark.parametrize("find, code, found", [
    ("return 1", 9, ""),                                                     # it could not look
    ('case "$*" in *-acl*) return 1 ;; esac', 9, ""),
    ('case "$*" in *-acl*) printf "/a\\n/b\\n" ;; esac', 0, "/b\n"),            # the one that its list opens
    ('case "$*" in *-acl*) ;; *) printf "/a\\n/b\\n" ;; esac', 0, "/a\n"),
    ("true", 0, "")])
def test_what_is_open_below_a_folder(tmp_path, find, code, found):
    r = helper(tmp_path, 'fail() { echo "$*" >&2; exit 9; }\nid() { echo "350 12"; }\nacl_opens() { [ "$1" = /b ]; }\n'
               + f"find() {{ {find}; }}\n" + block("open_below() {", "\n}\n") + '\n}\nOP_USER=op\nopen="$(open_below /x)" || exit $?\n[ -z "$open" ] || echo "$open"')
    assert (r.returncode, r.stdout) == (code, found), r.stderr


def test_a_test_that_itself_fails_is_no_answer(tmp_path):
    """The shell's `[` ends with 2 then, which is neither yes nor no."""
    r = helper(tmp_path, 'fail() { echo "$*" >&2; exit 9; }\nas_operator() { "$@" 2>/dev/null; }\nif can as_operator -Q /x; then exit 0; else exit 1; fi')
    assert r.returncode == 9, (r.returncode, r.stderr)


def test_a_question_does_not_read_what_the_script_is_reading(tmp_path):
    r = helper(tmp_path, 'fail() { exit 9; }\nas_operator() { cat >/dev/null; echo no; }\n'
                         'printf "a\\nb\\nc\\n" | while read -r x; do can as_operator -w "$x" || echo "$x"; done')
    assert r.stdout == "a\nb\nc\n"


# --- disk images in the Operator's folders ---

def test_mounts_in_its_folders_or_made_by_it_are_found(tmp_path):
    lines = ["/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)",
             f"/dev/disk5s1 on {HOME}/m (hfs, local, nodev, nosuid)",
             f"/dev/disk6s1 on {HOME}/a on b (x) (hfs, local)",
             f"/dev/disk7s1 on {HOME}-other/m (hfs, local)",
             "/dev/disk8s1 on /Volumes/Theirs (apfs, local, nobrowse, mounted by harness-operator)",
             "/dev/disk9s1 on /Volumes/Mine (apfs, local, mounted by someone)",
             "/dev/disk9s2 on /Volumes/x mounted by harness-operator) (apfs, local, mounted by someone)"]
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\nOP_USER=harness-operator OP_HOME={HOME} OP_FILES=/b/o REPOS=/b/r CX_LIB=/b/c\n"
                        'mount() { printf "%s\\n" "$LINES_"; }\n' + block("mounts_of_operator() {", "\n}\n") + "\n}\nmounts_of_operator"],
                       capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "LINES_": "\n".join(lines)})
    assert r.stdout.splitlines() == [f"{HOME}/m", f"{HOME}/a on b (x)", "/Volumes/Theirs"], r.stderr


def test_an_uninstall_unmounts_before_it_removes():
    text = block("uninstall() {", "\n}\n")
    assert text.index("stop_operator") < text.index("unmount_operator") < text.index("remove_folder")


# --- the ways to start a program of the Operator that do not pass the launcher ---

def other_starts(tmp_path: Path, command: str) -> subprocess.CompletedProcess:
    names = f"CRON_TABS={tmp_path}/tabs CRON_DENY={tmp_path}/cron.deny AT_DENY={tmp_path}/at.deny OP_USER=harness-operator"
    body = block("remove_table() {", "\n}\n") + "\n}\n" + block("close_other_starts() {", "\n}\n") + "\n}\n" + block("open_other_starts() {", "\n}\n") + "\n}\n"
    return subprocess.run(["bash", "-c", f"set -euo pipefail\n{names}\nchown() {{ :; }}\nsleep() {{ :; }}\ncrontab() {{ echo crontab $* >>{tmp_path}/said; }}\n"
                           + 'fail() { echo "$*" >&2; exit 9; }\n' + body + command], capture_output=True, text=True)


@pytest.mark.parametrize("at", [None, "", "someone\n", "someone\nharness-operator\n"])
@pytest.mark.parametrize("cron", [None, "", "someone", "someone\n"])
def test_cron_and_at_are_closed_to_the_operator_and_given_back(tmp_path, cron, at):
    """A job of cron is in no session of ours: from there it could take pictures of the screen."""
    before = {"cron.deny": cron, "at.deny": at}
    for name, text in before.items():
        if text is not None:
            (tmp_path / name).write_text(text)
    for _ in range(2):
        r = other_starts(tmp_path, "close_other_starts")
        assert r.returncode == 0 and "crontab -u harness-operator -r" in (tmp_path / "said").read_text(), r.stderr
        for name, text in before.items():
            if text is None:  # only root may use it then: a list of ours would open it to all
                assert not (tmp_path / name).exists()
                continue
            lines = (tmp_path / name).read_text().splitlines()
            assert lines.count("harness-operator") == 1
            assert [x for x in lines if x != "harness-operator"] == [x for x in (text or "").splitlines() if x != "harness-operator"]
    assert other_starts(tmp_path, "open_other_starts").returncode == 0
    for name, text in before.items():  # as it was: not there, empty, or with the others
        assert (tmp_path / name).exists() == (text is not None), name
        if text is not None:
            assert (tmp_path / name).read_text().splitlines() == [x for x in text.splitlines() if x != "harness-operator"]


def test_a_list_that_does_not_name_it_is_not_touched_at_uninstall(tmp_path):
    (tmp_path / "cron.deny").write_text("someone\n\n")
    assert other_starts(tmp_path, "open_other_starts").returncode == 0
    assert (tmp_path / "cron.deny").read_text() == "someone\n\n"


def test_setup_asks_both_cron_and_at_whether_the_operator_is_out():
    text = SCRIPT.read_text()
    after = text[text.index("\nclose_other_starts\n"):text.index("#    Its private home")]
    assert "/usr/bin/crontab /dev/null" in after and "/usr/bin/at -l" in after and after.count("fail ") == 2


def test_a_leftover_that_another_removes_meanwhile_is_no_error(tmp_path):
    gone = tmp_path / ".teamai-gone.abcdef"
    gone.mkdir(mode=0o700)
    script = ('set -euo pipefail\nfail() { echo "$*" >&2; exit 9; }\nstat() { case "$3" in *gone*) echo 0 700 ;; *) echo 0 755 ;; esac; }\n'
              f'chflags() {{ rmdir "{gone}"; echo "No such file" >&2; return 1; }}\n'
              + block("remove_leftovers() {", "\n}\n") + f'\n}}\nremove_leftovers "{tmp_path}"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0 and not gone.exists(), r.stderr


def ssh(tmp_path: Path, shell: str = "/usr/bin/false", settings_ok: bool = True, denied: str = "denyusers harness-operator") -> subprocess.CompletedProcess:
    fake = tmp_path / "sshd"
    fake.write_text(f'#!/bin/sh\ncase "$1" in -t) exit {0 if settings_ok else 1} ;; -T) printf "port 22\\n{denied}\\n" ;; esac\n')
    fake.chmod(0o755)
    (tmp_path / "ssh").mkdir()
    body = (block("close_ssh() {", "\n}\n") + "\n}\n").replace("/usr/sbin/sshd", str(fake)).replace("/private/var/root", str(tmp_path))
    return subprocess.run(["bash", "-c", f"set -euo pipefail\nOP_USER=harness-operator SSHD_DENY={tmp_path}/ssh/ours.conf\n"
                           + f"value() {{ echo {shell}; }}\nssh-keygen() {{ :; }}\n" + 'fail() { echo "$*" >&2; exit 9; }\n'
                           + body + "close_ssh"], capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize("denied, noted", [("denyusers harness-operator", False), ("denyusers someone harness-operator", False),
                                           ("DenyUsers someone\\ndenyusers harness-operator", False), ("denyusers harness-operator2", True),
                                           ("allowusers harness-operator", True), ("", True)])
def test_sshd_itself_is_asked_whether_it_refuses_the_operator(tmp_path, denied, noted):
    r = ssh(tmp_path, denied=denied)
    assert r.returncode == 0 and ("does not read" in r.stdout) == noted, r.stderr
    assert (tmp_path / "ssh" / "ours.conf").read_text().splitlines()[-1] == "DenyUsers harness-operator"
    assert not list(tmp_path.glob(".teamai-ssh.*"))


def test_a_file_of_ours_does_not_stay_in_settings_that_sshd_refuses(tmp_path):
    r = ssh(tmp_path, settings_ok=False)
    assert r.returncode == 0 and "nothing was added" in r.stdout and not (tmp_path / "ssh" / "ours.conf").exists()


def test_setup_stops_when_the_operator_still_has_a_shell_for_a_login(tmp_path):
    r = ssh(tmp_path, shell="/bin/bash")
    assert r.returncode == 9 and "Remote Login off" in r.stderr


def test_a_table_of_cron_goes_while_crontab_still_takes_it():
    """crontab -u refuses a user who is on the list, also to root: the table would stay, and run."""
    text = block("close_other_starts() {", "\n}\n")
    assert text.index('crontab -u "$OP_USER" -r') < text.index('echo "$OP_USER" >>"$list"') < text.index("remove_table")
    text = block("uninstall() {", "\n}\n")
    assert text.index("stop_operator") < text.index("remove_table # one") < text.index("dscl . -delete") < text.index('rm -f "$SSHD_DENY"')


def test_a_table_that_came_back_before_the_list_is_removed(tmp_path):
    (tmp_path / "tabs").mkdir()
    (tmp_path / "tabs" / "harness-operator").write_text("* * * * * x\n")
    assert other_starts(tmp_path, "close_other_starts").returncode == 0
    assert not (tmp_path / "tabs" / "harness-operator").exists()


def test_a_list_that_is_a_link_is_not_written(tmp_path):
    (tmp_path / "victim").write_text("x\n")
    (tmp_path / "cron.deny").symlink_to(tmp_path / "victim")
    assert other_starts(tmp_path, "close_other_starts").returncode == 9
    assert (tmp_path / "victim").read_text() == "x\n"


def test_the_other_starts_are_closed_before_the_operator_runs_and_opened_after_it_is_gone():
    text = SCRIPT.read_text()
    main = text[text.index("# 3. The hidden system user"):]
    assert main.index("\nclose_other_starts") < main.index('install -d -o "$OP_USER"')
    un = block("uninstall() {", "\n}\n")
    assert un.index("stop_operator") < un.index('"/$kind/$OP_USER"') < un.index("open_other_starts")
