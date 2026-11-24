"""The setup script a host's root runs once (and may run again): it prepares the `team-ai` user,
what the package sandbox needs, and the deploy command, then lets TeamAI in.

Remote form (`local_owner=None`): TeamAI's key goes to the root-owned
/etc/ssh/teamai/authorized_keys, which an sshd drop-in names for `team-ai` alone. It never goes
under team-ai's home: package code runs as `team-ai` and could rewrite its own .ssh files to drop
the `command=` restriction and get a shell.

Local form (`local_owner="<user>"`): no SSH at all; one sudoers rule lets that user run only the
deploy command as `team-ai`.

The script is shown to the owner to paste as root, so it is written to be read.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.deployer.remote.teamai_deploy import HELPER_VERSION

HELPER_PATH = Path(__file__).resolve().parent / "remote" / "teamai_deploy.py"
DEPLOY_COMMAND = "/usr/local/lib/teamai/teamai-deploy"
HELPER_DELIMITER = "TEAMAI_DEPLOY_EOF"

_KEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/=]+ [a-z0-9-]+$")
_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

DISTRO_CHECK = """\
# Debian and Ubuntu only, for now.
ID=$(. /etc/os-release && echo "${ID:-unknown}")
VERSION_ID=$(. /etc/os-release && echo "${VERSION_ID:-}")
case "$ID" in
  debian|ubuntu) ;;
  *) echo "teamai setup: $ID is not supported yet (Debian and Ubuntu are)" >&2; exit 1 ;;
esac
"""

_HEAD = """\
#!/usr/bin/env bash
# TeamAI setup: run once as root on this machine. Running it again is safe.
# It creates the user `team-ai`, installs what packages need, and installs the deploy command,
# the only thing TeamAI can run here.
set -euo pipefail

# Root only.
if [ "$(id -u)" -ne 0 ]; then
  echo "teamai setup: run this as root" >&2
  exit 1
fi

"""

_COMMON = """\
# The user packages run as. It has no password and no sudo.
# (Its shell is /bin/sh: a forced SSH command runs through the user's shell.)
if ! id -u team-ai >/dev/null 2>&1; then
  useradd --create-home --shell /bin/sh team-ai
  usermod -p '*' team-ai
fi

# What packages need: the bwrap sandbox, its network helper, and Python with venv.
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y bubblewrap passt python3 python3-venv

# Packages need Python 3.12 or newer.
if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "teamai setup: Python $(/usr/bin/python3 -c 'import platform; print(platform.python_version())') is too old (3.12 or newer is needed)" >&2
  exit 1
fi

# Let user services limit their own CPU, memory, IO and process count (cgroup delegation).
install -d -m 0755 /etc/systemd/system/user@.service.d
cat > /etc/systemd/system/user@.service.d/teamai-delegate.conf <<'EOF'
[Service]
Delegate=cpu cpuset io memory pids
EOF
systemctl daemon-reload

# Keep team-ai's services running when nobody is logged in.
loginctl enable-linger team-ai

# Ubuntu 24.04 and newer restrict unprivileged user namespaces; allow them for bwrap and for
# pasta, its network helper, only.
if [ "$ID" = ubuntu ] && dpkg --compare-versions "$VERSION_ID" ge 24.04; then
  cat > /etc/apparmor.d/teamai-bwrap <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile teamai-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/teamai-bwrap>
}
EOF
  apparmor_parser -r /etc/apparmor.d/teamai-bwrap
  # A passt that ships its own pasta profile keeps it: two profiles for one binary conflict.
  other_pasta=
  for f in /etc/apparmor.d/*; do
    [ "$f" = /etc/apparmor.d/teamai-pasta ] || [ ! -f "$f" ] || ! grep -q /usr/bin/pasta "$f" || other_pasta=$f
  done
  if [ -z "$other_pasta" ]; then
    cat > /etc/apparmor.d/teamai-pasta <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile teamai-pasta /usr/bin/pasta{,.avx2} flags=(unconfined) {
  userns,

  include if exists <local/teamai-pasta>
}
EOF
    apparmor_parser -r /etc/apparmor.d/teamai-pasta
  fi
fi

# The deploy command, root-owned so team-ai cannot change it.
install -d -o root -g root -m 0755 /usr/local/lib/teamai
helper_tmp=$(mktemp /usr/local/lib/teamai/.teamai-deploy.XXXXXX)
cat > "$helper_tmp" <<'{delimiter}'
{helper}{delimiter}
install -o root -g root -m 0755 "$helper_tmp" {deploy}
rm -f "$helper_tmp"

"""

_REMOTE = """\
# TeamAI's key, allowed to run only the deploy command. It lives in a root-owned file, not in
# team-ai's home, because package code runs as team-ai and could rewrite files there.
install -d -o root -g root -m 0755 /etc/ssh/teamai
printf '%s\\n' '{line}' > /etc/ssh/teamai/authorized_keys.new
chown root:root /etc/ssh/teamai/authorized_keys.new
chmod 0644 /etc/ssh/teamai/authorized_keys.new
mv -f /etc/ssh/teamai/authorized_keys.new /etc/ssh/teamai/authorized_keys

# Tell sshd to read team-ai's keys from that file only.
install -d -o root -g root -m 0755 /etc/ssh/sshd_config.d
# (The closing `Match all` keeps the block from reaching past this file, whatever the OpenSSH.)
cat > /etc/ssh/sshd_config.d/teamai.conf <<'EOF'
Match User team-ai
    AuthorizedKeysFile /etc/ssh/teamai/authorized_keys
Match all
EOF
chown root:root /etc/ssh/sshd_config.d/teamai.conf
chmod 0644 /etc/ssh/sshd_config.d/teamai.conf

# sshd must read the drop-in directory, or the line above does nothing.
if ! grep -Eqi '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\\.d/\\*\\.conf' /etc/ssh/sshd_config; then
  rm -f /etc/ssh/sshd_config.d/teamai.conf
  echo "teamai setup: /etc/ssh/sshd_config has no 'Include /etc/ssh/sshd_config.d/*.conf' line; add it at the top and run this again" >&2
  exit 1
fi

# Check sshd's configuration before reloading it, so a mistake cannot lock anyone out.
if ! /usr/sbin/sshd -t; then
  rm -f /etc/ssh/sshd_config.d/teamai.conf
  echo "teamai setup: sshd rejected its configuration; nothing was reloaded" >&2
  exit 1
fi
# A socket-activated ssh.service is inactive: each login starts an sshd that reads the drop-in then.
# An active one is reloaded, and a reload that fails stops the script.
if systemctl is-active --quiet ssh; then systemctl reload ssh; elif systemctl is-active --quiet sshd; then systemctl reload sshd; fi
if [ ! -f /etc/ssh/sshd_config.d/teamai.conf ]; then
  echo "teamai setup: the sshd drop-in /etc/ssh/sshd_config.d/teamai.conf is missing" >&2
  exit 1
fi

"""

_LOCAL = """\
# Let {owner} run the deploy command as team-ai, and nothing else, without a password.
# (sudo skips files in /etc/sudoers.d whose name has a dot, so the draft is never live.)
if ! id -u {owner} >/dev/null 2>&1; then
  echo "teamai setup: there is no user {owner} here" >&2
  exit 1
fi
sudoers_tmp=$(mktemp /etc/sudoers.d/.teamai-deploy.XXXXXX)
printf '%s\\n' '{rule}' > "$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
if ! visudo -cf "$sudoers_tmp"; then
  rm -f "$sudoers_tmp"
  echo "teamai setup: visudo rejected the sudoers rule" >&2
  exit 1
fi
mv -f "$sudoers_tmp" /etc/sudoers.d/teamai-deploy

"""

_TAIL = 'echo "teamai setup: done (helper {version})"\n'


def _helper_text() -> str:
    text = HELPER_PATH.read_text()
    if not text.endswith("\n") or HELPER_DELIMITER in text.splitlines():
        raise RuntimeError("the deploy command cannot be embedded in the setup script")
    return text


def setup_script(public_key: str, *, local_owner: str | None = None) -> str:
    """The bash script a host's root runs once. Remote when `local_owner` is None, else the form
    for this machine with a sudoers rule for `local_owner`."""
    if not _KEY_RE.fullmatch(public_key):
        raise ValueError("public_key must be one ssh-ed25519 key with a plain comment")
    if local_owner is not None and not _USER_RE.fullmatch(local_owner):
        raise ValueError("local_owner must be a plain user name")
    # Plain replace, not str.format: the embedded helper holds braces of its own.
    common = (
        _COMMON.replace("{delimiter}", HELPER_DELIMITER)
        .replace("{deploy}", DEPLOY_COMMAND)
        .replace("{helper}", _helper_text())
    )
    if local_owner is None:
        line = f'restrict,command="{DEPLOY_COMMAND}" {public_key}'
        access = _REMOTE.replace("{line}", line)
    else:
        rule = f"{local_owner} ALL=(team-ai) NOPASSWD: {DEPLOY_COMMAND}"
        access = _LOCAL.replace("{owner}", local_owner).replace("{rule}", rule)
    return _HEAD + DISTRO_CHECK + "\n" + common + access + _TAIL.replace("{version}", str(HELPER_VERSION))
