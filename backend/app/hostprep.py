"""Bash text, run as root, that prepares a machine for the package sandbox. The deployer's setup
script embeds it, and the installer runs it. Standard library only.

Both blocks need `ID` and `VERSION_ID` (from /etc/os-release) set by the caller.
"""
import re

# The start of a line that opens an AppArmor profile attached to a program, before and after the
# program's path, for grep -E.
_HEADER = r'''^(profile[[:space:]]+(([^[:space:]"]+|"[^"]*")[[:space:]]+)?)?"?'''
_OPENING = r'''(\.avx2|\{[^}[:space:]]*\})?"?([[:space:]]+([a-z]+[[:space:]]*=[[:space:]]*)?\([^)]*\))*[[:space:]]*\{[[:space:]]*(#.*)?$'''


def opens_profile(program: str) -> re.Pattern:
    """APPARMOR_BLOCK's test for a line that opens a profile attached to `program`, for Python."""
    return re.compile((_HEADER + re.escape(program) + _OPENING).replace("[:space:]", r"\s"))


DELEGATE_BLOCK = """\
# Let user services limit their own CPU, memory, IO and process count (cgroup delegation).
install -d -m 0755 /etc/systemd/system/user@.service.d
cat > /etc/systemd/system/user@.service.d/teamai-delegate.conf <<'EOF'
[Service]
Delegate=cpu cpuset io memory pids
EOF
systemctl daemon-reload
"""

APPARMOR_BLOCK = """\
# Ubuntu 24.04 and newer restrict unprivileged user namespaces; allow them for bwrap and for
# pasta, its network helper, only.
if [ "$ID" = ubuntu ] && dpkg --compare-versions "$VERSION_ID" ge 24.04; then
  # Another profile for one of these binaries is a line that opens a profile attached to it, such
  # as `profile name /usr/bin/x flags=(...) {`: not a rule or a comment that only names it.
  # (A child profile is indented and does not attach system-wide.)
  header='@HEADER@'
  opening='@OPENING@'
  # A distro that ships its own bwrap profile (Ubuntu 26.04) keeps it, for the same reason as
  # pasta's below; ours, from an earlier run, is then taken out.
  other_bwrap=
  for f in /etc/apparmor.d/*; do
    [ "$f" = /etc/apparmor.d/teamai-bwrap ] || [ ! -f "$f" ] || ! grep -Eq "$header/usr/bin/bwrap$opening" "$f" || other_bwrap=$f
  done
  if [ -z "$other_bwrap" ]; then
    cat > /etc/apparmor.d/teamai-bwrap <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile teamai-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/teamai-bwrap>
}
EOF
    apparmor_parser -r /etc/apparmor.d/teamai-bwrap
  elif [ -f /etc/apparmor.d/teamai-bwrap ]; then
    apparmor_parser -R /etc/apparmor.d/teamai-bwrap || true  # it may not be loaded
    rm -f /etc/apparmor.d/teamai-bwrap
  fi
  # A passt that ships its own pasta profile keeps it: two profiles for one binary conflict.
  other_pasta=
  for f in /etc/apparmor.d/*; do
    [ "$f" = /etc/apparmor.d/teamai-pasta ] || [ ! -f "$f" ] || ! grep -Eq "$header/usr/bin/pasta$opening" "$f" || other_pasta=$f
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
""".replace("@HEADER@", _HEADER).replace("@OPENING@", _OPENING)
