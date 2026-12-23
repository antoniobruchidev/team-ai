"""The setup script a host's root runs once: generated text, checked without running it as root."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from app.deployer.remote.teamai_deploy import HELPER_VERSION
from app.deployer.setup import DISTRO_CHECK, HELPER_DELIMITER, setup_script

HELPER = Path(__file__).resolve().parents[2] / "app" / "deployer" / "remote" / "teamai_deploy.py"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExample0 teamai-server"
LINE = f'restrict,command="/usr/local/lib/teamai/teamai-deploy" {KEY}'


def _remote() -> str:
    return setup_script(KEY)


def _local() -> str:
    return setup_script(KEY, local_owner="alice")


def _outside_helper(script: str) -> str:
    """The script without the embedded deploy command, whose docstring names files too."""
    start = script.index(f"<<'{HELPER_DELIMITER}'\n")
    end = script.index(f"\n{HELPER_DELIMITER}\n", start)
    return script[:start] + script[end:]


def test_script_parses():
    for script in (_remote(), _local()):
        proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        assert proc.returncode == 0, proc.stderr
        assert script.startswith("#!/usr/bin/env bash\n")
        assert "set -euo pipefail" in script
        assert script.rstrip().endswith(f'echo "teamai setup: done (helper {HELPER_VERSION})"')


def test_authorized_keys_line_is_restricted():
    script = _outside_helper(_remote())
    assert script.count(LINE) == 1
    # The key goes to a root-owned file sshd reads for team-ai; package code runs as team-ai
    # and must not be able to rewrite it.
    assert "/etc/ssh/teamai/authorized_keys" in script
    assert ".ssh" not in script.replace("/etc/ssh", "")
    assert "~team-ai" not in script
    writes = [ln for ln in script.splitlines() if "authorized_keys" in ln and ">" in ln]
    assert writes and all("/etc/ssh/teamai/authorized_keys" in ln for ln in writes)


def test_sshd_dropin_is_checked_before_reload():
    script = _remote()
    lines = script.splitlines()
    dropin = re.search(
        r"^cat > /etc/ssh/sshd_config\.d/teamai\.conf <<'EOF'\n(.*?)^EOF$", script, re.DOTALL | re.MULTILINE
    )
    assert dropin
    assert dropin.group(1) == (
        "Match User team-ai\n    AuthorizedKeysFile /etc/ssh/teamai/authorized_keys\nMatch all\n"
    )
    assert "/etc/ssh/sshd_config.d/teamai.conf" in script
    include_check = next(i for i, ln in enumerate(lines) if "Include" in ln and "grep" in ln)
    assert r"/etc/ssh/sshd_config\.d/\*\.conf" in lines[include_check]
    check = next(i for i, ln in enumerate(lines) if "sshd -t" in ln)
    reload = next(i for i, ln in enumerate(lines) if ln == (
        "if systemctl is-active --quiet ssh; then systemctl reload ssh; "
        "elif systemctl is-active --quiet sshd; then systemctl reload sshd; fi"))
    exists = next(i for i, ln in enumerate(lines) if "[ ! -f /etc/ssh/sshd_config.d/teamai.conf ]" in ln)
    assert include_check < check < reload < exists
    assert "|| true" not in lines[reload]  # a failed reload of an active sshd stops the script


def test_helper_is_embedded_verbatim():
    text = HELPER.read_text()
    for script in (_remote(), _local()):
        m = re.search(
            rf"<<'{HELPER_DELIMITER}'\n(.*?)^{HELPER_DELIMITER}$", script, re.DOTALL | re.MULTILINE
        )
        assert m, "the helper heredoc uses a quoted delimiter"
        assert m.group(1) == text
        assert "/usr/local/lib/teamai/teamai-deploy" in script
        assert "install -o root -g root -m 0755" in script


def test_the_script_carries_helper_version_3():
    # 3: folderinfo and folderget; a server set up before them reports setup_old until re-run.
    assert HELPER_VERSION == 3
    for script in (_remote(), _local()):
        assert "HELPER_VERSION = 3  # 3: folderinfo and folderget send a listed folder" in script
        assert script.rstrip().endswith('echo "teamai setup: done (helper 3)"')


def _run_distro_check(tmp_path: Path, content: str) -> subprocess.CompletedProcess[str]:
    os_release = tmp_path / "os-release"
    os_release.write_text(content)
    block = DISTRO_CHECK.replace("/etc/os-release", str(os_release))
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + block + '\necho "ok $ID $VERSION_ID"'],
        text=True,
        capture_output=True,
    )


def test_unknown_distro_message(tmp_path):
    assert DISTRO_CHECK in _remote() and DISTRO_CHECK in _local()
    proc = _run_distro_check(tmp_path, 'ID=fedora\nVERSION_ID="41"\n')
    assert proc.returncode != 0
    assert "teamai setup: fedora is not supported yet (Debian and Ubuntu are)" in proc.stderr
    ok = _run_distro_check(tmp_path, 'ID=ubuntu\nVERSION_ID="24.04"\n')
    assert ok.returncode == 0 and ok.stdout.strip() == "ok ubuntu 24.04"


def test_local_form_has_sudoers_rule_and_no_key():
    script = _outside_helper(_local())
    assert "ssh-ed25519" not in script
    assert "authorized_keys" not in script
    assert "sshd" not in script
    assert "alice ALL=(team-ai) NOPASSWD: /usr/local/lib/teamai/teamai-deploy" in script
    assert "/etc/sudoers.d/teamai-deploy" in script
    lines = script.splitlines()
    visudo = next(i for i, ln in enumerate(lines) if "visudo -cf" in ln)
    move = next(i for i, ln in enumerate(lines) if "/etc/sudoers.d/teamai-deploy" in ln and "mv" in ln)
    assert visudo < move
    assert "0440" in script
    assert "sudoers" not in _outside_helper(_remote())


@pytest.mark.parametrize(
    "key",
    [
        "ssh-rsa AAAAB3NzaC1yc2E teamai",
        "ssh-ed25519 AAAA teamai\nrm -rf /",
        'ssh-ed25519 AAAA" teamai',
        "ssh-ed25519 AAAA Team_AI",
        "ssh-ed25519 AAAA",
        "",
        KEY + "\n",
    ],
)
def test_bad_key_rejected(key):
    with pytest.raises(ValueError):
        setup_script(key)


@pytest.mark.parametrize("user", ["", "Alice", "1alice", "alice;id", "a" * 33, "al ice", "../x", "alice\n"])
def test_bad_key_or_user_rejected(user):
    with pytest.raises(ValueError):
        setup_script(KEY, local_owner=user)
    with pytest.raises(ValueError):
        setup_script("not a key", local_owner="alice")


def _apparmor_block(script: str) -> str:
    m = re.search(r"^if \[ \"\$ID\" = ubuntu \].*?ge 24\.04; then\n(.*?)^fi$", script, re.DOTALL | re.MULTILINE)
    assert m, "the Ubuntu 24.04 AppArmor block"
    return m.group(1)


def _run_apparmor_block(tmp_path: Path, block: str) -> subprocess.CompletedProcess[str]:
    body = block.replace("/etc/apparmor.d", str(tmp_path)).replace("apparmor_parser -r", "echo parsed")
    body = body.replace("apparmor_parser -R", "echo removed")
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + body], text=True, capture_output=True)


def test_ubuntu_2404_allows_user_namespaces_for_pasta_too(tmp_path):
    # Ubuntu 24.04's passt ships no AppArmor profile, so pasta (the network helper) cannot make
    # its user namespace and every run with network fails.
    for script in (_remote(), _local()):
        block = _apparmor_block(script)
        assert "profile teamai-pasta /usr/bin/pasta{,.avx2} flags=(unconfined) {\n  userns," in block
        assert "apparmor_parser -r /etc/apparmor.d/teamai-pasta" in block
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert "userns," in (tmp_path / "teamai-pasta").read_text()
    assert f"parsed {tmp_path}/teamai-pasta" in proc.stdout
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))  # a rerun rewrites ours
    assert proc.returncode == 0 and f"parsed {tmp_path}/teamai-pasta" in proc.stdout


def test_a_pasta_profile_of_the_distro_is_left_alone(tmp_path):
    # Two profiles attached to the same binary conflict: when passt ships its own, ours is not added.
    (tmp_path / "usr.bin.passt").write_text("profile passt /usr/bin/passt{,.avx2} {\n}\n"
                                            "profile pasta /usr/bin/pasta{,.avx2} {\n  userns,\n}\n")
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "teamai-pasta").exists()
    assert "teamai-pasta" not in proc.stdout
    assert (tmp_path / "teamai-bwrap").exists()


DISTRO_BWRAP = "profile bwrap /usr/bin/bwrap flags=(attach_disconnected) {\n}\n"


def test_a_bwrap_profile_of_the_distro_is_left_alone(tmp_path):
    # Ubuntu 26.04 ships its own profile for bwrap (file bwrap-userns-restrict).
    (tmp_path / "bwrap-userns-restrict").write_text(DISTRO_BWRAP)
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "teamai-bwrap").exists()
    assert "teamai-bwrap" not in proc.stdout
    assert (tmp_path / "teamai-pasta").exists()


def test_our_bwrap_profile_is_removed_when_the_distro_has_one(tmp_path):
    (tmp_path / "bwrap-userns-restrict").write_text(DISTRO_BWRAP)
    (tmp_path / "teamai-bwrap").write_text("profile teamai-bwrap /usr/bin/bwrap flags=(unconfined) {\n}\n")
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "teamai-bwrap").exists()
    assert f"removed {tmp_path}/teamai-bwrap" in proc.stdout


BINARIES = [("bwrap", "/usr/bin/bwrap"), ("pasta", "/usr/bin/pasta")]


@pytest.mark.parametrize("name,path", BINARIES)
@pytest.mark.parametrize(
    "line",
    [
        "  Px {path} -> other//sandbox,",
        "  {path} ix,",
        "  {path} Px -> other//{{a,b}},",
        "{path} rix,  # {{",
        "# profile x {path} {{",
        "  # runs {path} to sandbox itself",
        "  profile child {path} {{",  # a child profile does not attach system-wide
        "profile other {path}-helper {{",
    ],
)
def test_a_line_that_only_names_the_binary_leaves_our_profile(tmp_path, name, path, line):
    other = "profile other /usr/bin/other {\n" + line.format(path=path) + "\n}\n"
    (tmp_path / "usr.bin.other").write_text(other)
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert f"profile teamai-{name} {path}" in (tmp_path / f"teamai-{name}").read_text()
    assert f"parsed {tmp_path}/teamai-{name}" in proc.stdout


@pytest.mark.parametrize("name,path", BINARIES)
@pytest.mark.parametrize(
    "header",
    [
        "profile theirs {path} flags=(attach_disconnected,mediate_deleted) {{",
        "profile theirs {path} {{",
        'profile theirs "{path}" flags=(unconfined) {{',
        '"{path}" {{',
        "{path} {{",
        "{path} flags=(complain) {{",
        "profile {path} {{",
        "profile theirs {path}{{,.avx2}} flags = (unconfined) {{  # theirs",
    ],
)
def test_a_profile_header_for_the_binary_keeps_ours_out(tmp_path, name, path, header):
    (tmp_path / "theirs").write_text(header.format(path=path) + "\n  userns,\n}\n")
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / f"teamai-{name}").exists()
    assert f"teamai-{name}" not in proc.stdout
