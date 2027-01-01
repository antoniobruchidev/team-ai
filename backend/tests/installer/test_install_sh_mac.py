"""scripts/install.sh on a made-up Mac: as test_install_sh.py, with stand-ins for what macOS brings. It runs on any
system, and on a real Mac with that Mac's own bash, perl, sort, stat and tar."""
import fcntl
import hashlib
import os
import pty
import shutil
import subprocess
import sys
import tarfile
import termios
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "install.sh"
VERSION, PYTHON = "0.5.0", "3.13.18-20261215"
REAL_MAC = sys.platform == "darwin"
LABEL = "dev.antoniobruchi.teamai"
REAL_TOOLS = ["cat", "chmod", "cp", "gzip", "mkdir", "mktemp", "perl", "readlink", "rm", "shasum", "sort", "tar",
              *(["mv", "stat"] if REAL_MAC else [])]
FORBIDDEN = ["sudo", "git", "curl", "flock", "systemctl", "apt-get", "sha256sum", "python3", "brew", "pip", "install"]

MACHINE = {
    "id": 'case "$1" in -u) echo 501 ;; -un) echo someone ;; *) exit 9 ;; esac',
    "uname": 'case "$1" in -s) echo Darwin ;; -m) echo "${CHIP:-arm64}" ;; *) exit 9 ;; esac',
    "sw_vers": '[ "$*" = -productVersion ] && echo "${MACOS:-15.7.3}"',
    "sysctl": 'if [ "${ARM:-1}" = 1 ]; then echo 1; else exit 1; fi',
    "launchctl": '[ "$*" = "print gui/501" ] && [ ! -e "$FAKE/no-desktop" ]',
    "dscl": '[ -e "$FAKE/has-operator" ]',
    "netstat": r"""echo "Active Internet connections (including servers)"
echo "Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)"
echo "tcp4       0      0  127.0.0.1.7440         127.0.0.1.51000        ESTABLISHED"
[ ! -e "$FAKE/port-taken" ] || [ -e "$FAKE/silent" ] || echo "tcp4       0      0  127.0.0.1.7440         *.*                    LISTEN" """,
    "nc": '[ "$1 $2 $3 $5" = "-z -w 2 7440" ] && [ "$4" = ::1 ] && [ -e "$FAKE/port-taken" ]',
    "df": 'echo "Filesystem 1024-blocks Used Available Capacity Mounted"; echo "/dev/disk3s5 100 10 ${FREE:-90000000} 10% /"',
    "xcode-select": r"""case "$1" in
  -p) [ -e "$FAKE/tools" ] ;;
  --install) if [ -e "$FAKE/closes" ]; then rm "$FAKE/closes"; else (sleep 1; cat /dev/null >"$FAKE/tools") >/dev/null 2>&1 & fi ;;
esac""",
}
WORLD = {
    "sudo": r"""case "$1" in
  -n) exit 0 ;;
  install) for last; do :; done; [ "$last" = "$TEAMAI_TEST_ROOT/opt/teamai" ] && mkdir -p "$last" && chmod 755 "$last" ;;
  *) echo "UNSTUBBED sudo $*" >>"$CALLS"; exit 97 ;;
esac""",
    "git": r"""if [ "$1" = --version ]; then
  if [ ! -e "$FAKE/tools" ]; then echo "UNSTUBBED git without the tools opens a dialog" >>"$CALLS"; exit 97; fi
  if [ -e "$FAKE/refuses" ]; then echo "You have not agreed to the Xcode license agreements."; exit 69; fi
  if [ -e "$FAKE/licence" ]; then rm "$FAKE/licence"; echo "You have not agreed to the Xcode license agreements."; exit 69; fi
  echo "git version 2.50.1"; exit 0
fi
for last; do :; done
mkdir -p "$last/backend" "$last/scripts"
echo 'VERSION="0.5.0"' >"$last/scripts/install.sh"
echo "fastapi==1 --hash=sha256:00" >"$last/backend/requirements.lock" """,
    "curl": r"""while [ $# -gt 0 ]; do case "$1" in -o) to="$2"; shift ;; https://*) url="$1" ;; esac; shift; done
name="${url##*/}"; cp "$FAKE/release/${name//%2B/+}" "$to" """,
}
if not REAL_MAC:  # what differs in the tools of Linux
    MACHINE |= {
        "stat": 'case "$1 $2" in "-f %u") exec /usr/bin/stat -c %u "$3" ;; "-f %Lp") exec /usr/bin/stat -c %a "$3" ;; *) exit 9 ;; esac',
        "mv": '[ "$1 $2" = "-h --" ] || exit 9; [ ! -e "$4" ] || exit 8; exec /bin/mv -T -- "$3" "$4"',
    }
OWN_PYTHON = r"""case "$*" in
  "-I -c import ensurepip, ssl, sqlite3, venv") [ ! -e "$FAKE/python-broken" ] ;;
  "-m venv "*) mkdir -p "$3/bin"; cp "$FAKE/venv-python" "$3/bin/python" ;;
  *) echo "UNSTUBBED python $*" >>"$CALLS"; exit 97 ;;
esac"""
VENV_PYTHON = r"""case "$*" in
  "-m pip install "*) ;;
  "-c import app.main as m; m.app"|"-c import app.installer") [ ! -e "${0%/bin/python}/broken" ] || exit "$(cat "${0%/bin/python}/broken")" ;;
  "-m app.installer recover") rm "$TEAMAI_TEST_ROOT/opt/teamai/upgrade.json" ;;
  "-m app.installer install") echo "install in $PWD with $PATH" >>"$CALLS"
    perl -e 'use Fcntl ":flock"; open(my $h, "<", $ENV{HOME}) or exit 3; exit(flock($h, LOCK_EX|LOCK_NB) ? 0 : 1)' || echo held >"$FAKE/lock-at-the-end" ;;
  *) echo "UNSTUBBED venv python $*" >>"$CALLS"; exit 97 ;;
esac"""


class Mac:
    def __init__(self, tmp: Path) -> None:
        self.root, self.home, self.fake, self.bin = (tmp / name for name in ("the root", "the home", "fake", "bin"))
        self.log, self.opt = tmp / "calls.log", self.root / "opt/teamai"
        for folder in (self.root / "opt", self.home, self.bin, self.fake / "tmp", self.fake / "release"):
            folder.mkdir(parents=True, exist_ok=True)
        (self.root / ".teamai-test-root").touch()
        (self.fake / "tools").touch()
        self.stub(self.fake / "venv-python", VENV_PYTHON)
        self.script = SCRIPT.read_text()
        for chip, kind in (("aarch64", "ARM"), ("x86_64", "INTEL")):
            made = self.fake / chip / "python/bin"
            made.mkdir(parents=True)
            self.stub(made / "python3.13", OWN_PYTHON)
            (made / "python3.13").chmod(0o775)
            name = f"cpython-{PYTHON.replace('-', '+')}-{chip}-apple-darwin-install_only_stripped.tar.gz"
            digest = self.pack(name, made.parents[1], "python")
            line = next(line for line in self.script.splitlines() if line.startswith(f"PYTHON_SUM_{kind}="))
            self.script = self.script.replace(line, f'PYTHON_SUM_{kind}="{digest}"')
        (self.fake / "site").mkdir()
        (self.fake / "site/index.html").write_text("the canvas")
        name = f"teamai-frontend-{VERSION}.tar.gz"
        (self.fake / f"release/{name}.sha256").write_text(f"{self.pack(name, self.fake / 'site', '.')}  {name}\n")

    def pack(self, name: str, folder: Path, what: str) -> str:
        archive = self.fake / "release" / name
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(folder / what, arcname=what)
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    def stub(self, path: Path, body: str) -> None:
        path.unlink(missing_ok=True)
        path.write_text(f'#!/bin/bash\necho "${{0##*/}} $*" >>"$CALLS"\n'
                        f'{{ : <&9; }} 2>/dev/null && echo "${{0##*/}} $*" >>"$FAKE/lock-holders"\n{body}\n')
        path.chmod(0o755)

    def install(self, version: str, folder: str = "app", broken: int | None = None) -> Path:
        app = self.opt / folder
        (app / "scripts").mkdir(parents=True)
        (app / "scripts/install.sh").write_text(f'VERSION="{version}"\n')
        (app / "backend/.venv/bin").mkdir(parents=True)
        (app / "backend/requirements.lock").touch()
        shutil.copy(self.fake / "venv-python", app / "backend/.venv/bin/python")
        if broken:
            (app / "backend/.venv/broken").write_text(str(broken))
        self.opt.chmod(0o755)
        config = self.home / ".config/harness"
        config.mkdir(parents=True, exist_ok=True)
        (config / ".teamai-installer.json").write_text("{}")
        return app

    def files(self) -> set[str]:
        return {str(path) for top in (self.root, self.home) for path in top.rglob("*")}

    def run(self, answers: str = "", end: bool = True, **env: str):
        """`end`: after the answers the terminal has no more input. Otherwise a yes follows to `Run it?`."""
        shutil.rmtree(self.bin)
        self.bin.mkdir()
        for name in FORBIDDEN:
            self.stub(self.bin / name, f'echo "UNSTUBBED {name} $*" >>"$CALLS"; exit 97')
        for name in [*REAL_TOOLS, "sleep"]:
            (self.bin / name).symlink_to(shutil.which(name, path="/usr/bin:/bin"))
        for name, body in {**MACHINE, **WORLD}.items():
            self.stub(self.bin / name, body)
        self.log.write_text("")
        main, side = pty.openpty()
        modes = termios.tcgetattr(side)
        modes[3] &= ~termios.ECHO
        termios.tcsetattr(side, termios.TCSANOW, modes)
        os.write(main, answers.encode() + (b"\x04" * 20 if end else b""))
        asked: list[bytes] = []

        def drain() -> None:
            try:
                while chunk := os.read(main, 4096):
                    asked.append(chunk)
                    if not end and b"Run it? [y/N]" in b"".join(asked)[-40:]:  # answered when it is asked
                        os.write(main, b"y\n")
            except OSError:
                pass
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        environ = {"PATH": str(self.bin), "HOME": str(self.home), "TMPDIR": str(self.fake / "tmp"), "CALLS": str(self.log),
                   "FAKE": str(self.fake), "TEAMAI_TEST_ROOT": str(self.root), "TEAMAI_TEST_TTY": os.ttyname(side), **env}
        done = subprocess.run(["/bin/bash"], input=self.script, text=True, env=environ, cwd=self.home,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, timeout=60)
        os.close(side)
        reader.join(5)
        os.close(main)
        self.code, self.calls = done.returncode, self.log.read_text().splitlines()
        self.said = done.stdout + b"".join(asked).decode().replace("\r\n", "\n")
        assert "UNSTUBBED" not in "\n".join(self.calls), self.calls
        assert not any(bad in self.said for bad in ("command not found", "unbound variable", "syntax error")), self.said
        return self


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


def test_a_fresh_install(mac):
    mac.run("y\n")
    python = mac.opt / "python" / PYTHON / "bin/python3.13"
    assert mac.code == 0, mac.said
    assert python.exists() and not python.stat().st_mode & 0o022  # the Operator, another user, may not change it
    assert not (mac.opt / "python/.new").exists()
    assert (mac.opt / "app/frontend/dist/index.html").read_text() == "the canvas"
    assert (mac.opt / "app/backend/.venv/bin/python").exists() and not (mac.opt / "app.next").exists()
    backend = os.path.realpath(mac.opt / "app/backend")
    assert mac.calls[-1] == f"install in {backend} with {mac.bin}", mac.calls[-1]
    assert (mac.fake / "lock-at-the-end").exists()
    holders = (mac.fake / "lock-holders").read_text().splitlines()
    assert not any(line.startswith(("curl", "git", "sudo", "python3.13 -m")) for line in holders), holders


def test_the_intel_chip_gets_its_own_python(mac):
    mac.run("y\n", ARM="0", CHIP="x86_64")
    assert mac.code == 0 and any("x86_64-apple-darwin" in call for call in mac.calls)


def test_a_terminal_that_runs_as_an_intel_program_on_an_apple_chip(mac):
    mac.run("y\n", CHIP="x86_64")
    assert mac.code == 0 and any("aarch64-apple-darwin" in call for call in mac.calls)


@pytest.mark.parametrize("version", ["14.8.3", "13.7", "10.15.7"])
def test_an_older_macos_is_refused_before_any_change(mac, version):
    before = mac.files()
    mac.run(MACOS=version)
    assert mac.code == 1 and f"needs macOS 15 or newer, and this Mac has macOS {version}" in mac.said
    assert mac.files() == before and not any(call.startswith(("sudo", "curl")) for call in mac.calls)


@pytest.mark.parametrize("version,told", [("15.0", 0), ("26.2", 0), ("27.0.1", 0), ("28.0", 1)])
def test_newer_ones_are_not_and_an_untested_one_is_told(mac, version, told):
    assert mac.run("y\n", MACOS=version).code == 0
    assert mac.said.count(f"This Mac has macOS {version}. TeamAI was tested on macOS 15, 26 and 27, so") == told


def test_which_password_and_that_it_does_not_show_is_said_before_sudo_asks(mac):
    mac.run("y\n")
    assert mac.said.index("Nothing shows while you type it") < mac.said.index("Downloading Python")


@pytest.mark.parametrize("sign,said", [("no-desktop", "not logged in at this Mac's screen"),
                                       ("port-taken", "Port 7440, which TeamAI uses, is taken"),
                                       ("has-operator", "The user harness-operator exists")])
def test_refusals_before_any_change(mac, sign, said):
    (mac.fake / sign).touch()
    before = mac.files()
    mac.run()
    assert mac.code == 1 and said in mac.said and "Nothing was changed." in mac.said
    assert mac.files() == before and not any(call.startswith("sudo") for call in mac.calls)


def test_a_taken_port_is_refused_where_netstat_shows_nothing(mac):
    """macOS 27: netstat ends well and shows a person no connection."""
    (mac.fake / "port-taken").touch()
    (mac.fake / "silent").touch()
    mac.run()
    assert mac.code == 1 and "Port 7440, which TeamAI uses, is taken" in mac.said


def test_anothers_background_program_is_refused_and_ours_is_not(mac):
    agent = mac.home / f"Library/LaunchAgents/{LABEL}.plist"
    agent.parent.mkdir(parents=True)
    agent.write_text("<plist/>")
    mac.run()
    assert mac.code == 1 and str(agent) in mac.said and "Nothing was changed." in mac.said
    agent.write_text(f"<string>{mac.opt}/app/backend/.venv/bin/python</string>\n<string>{mac.opt}/app/backend</string>")
    mac.install(VERSION)
    assert mac.run().code == 0


def test_too_little_disk_space(mac):
    mac.run(FREE="1000")
    assert mac.code == 1 and "needs 2 GB free" in mac.said


def test_a_second_copy_is_refused(mac):
    held = os.open(mac.home, os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        mac.run()
    finally:
        os.close(held)
    assert mac.code == 1 and "already running in another terminal" in mac.said


# --- git ---

def test_without_apples_tools_it_opens_their_window_waits_and_goes_on(mac):
    (mac.fake / "tools").unlink()
    mac.run("y\n", end=False)
    assert mac.code == 0, mac.said
    assert "xcode-select --install" in mac.said and "waits here and goes on by itself" in mac.said and "git is here." in mac.said


def test_apples_window_that_was_closed_is_opened_again_by_enter(mac):
    (mac.fake / "tools").unlink()
    (mac.fake / "closes").touch()
    mac.run("y\n\n", end=False)
    assert mac.code == 0 and "press Enter here to open it again" in mac.said, mac.said
    assert mac.calls.count("xcode-select --install") == 2 and "GB of disk space" in mac.said


def test_a_no_to_apples_tools_stops_with_how_to_go_on(mac):
    (mac.fake / "tools").unlink()
    mac.run("\n")
    assert mac.code == 1 and "cannot be installed without git" in mac.said and "run the same command again" in mac.said
    assert not any("--install" in call for call in mac.calls) and not mac.opt.exists()


def test_waiting_for_git_ends_when_the_terminal_goes(mac):
    (mac.fake / "tools").unlink()
    began = time.monotonic()
    mac.stay = MACHINE["xcode-select"]
    MACHINE["xcode-select"] = '[ "$1" = --install ]'  # it never comes
    try:
        mac.run("y\n")
    finally:
        MACHINE["xcode-select"] = mac.stay
    assert mac.code == 1 and "cannot be installed without git" in mac.said and time.monotonic() - began < 30


def test_a_licence_that_was_not_accepted_is_named(mac):
    (mac.fake / "licence").touch()
    mac.run(end=False)
    assert mac.code == 0 and "have not agreed" in mac.said and "sudo xcodebuild -license" in mac.said


@pytest.mark.parametrize("apples", ["missing", "refuses"])
def test_homebrews_git_is_enough(mac, apples):
    if apples == "missing":
        (mac.fake / "tools").unlink()
    else:
        (mac.fake / "refuses").touch()
    folder = mac.root / "opt/homebrew/bin"
    folder.mkdir(parents=True)
    mac.stub(folder / "git", f'[ "${{PATH%%:*}}" = "{folder}" ] || {{ echo "UNSTUBBED: Apple\'s helpers first" >>"$CALLS"; exit 9; }}\n'
             + WORLD["git"])
    mac.stub(folder / "git-upload-pack", "")
    mac.run("y\n")
    assert mac.code == 0 and "xcode-select --install" not in mac.said, mac.said


# --- Python ---

def test_a_python_with_another_checksum_is_not_used(mac):
    for archive in (mac.fake / "release").glob("cpython-*"):
        archive.write_bytes(archive.read_bytes() + b"x")
    mac.run("y\n")
    assert mac.code == 1 and "does not match its checksum" in mac.said and not (mac.opt / "python" / PYTHON).exists()


def test_a_python_that_does_not_run_is_not_used(mac):
    (mac.fake / "python-broken").touch()
    mac.run("y\n")
    assert mac.code == 1 and "does not run on this Mac" in mac.said and not (mac.opt / "python" / PYTHON).exists()


def test_an_interrupted_download_of_python_is_made_again(mac):
    mac.opt.mkdir(mode=0o755)
    (mac.opt / "python/.new/python").mkdir(parents=True)
    (mac.opt / "python" / PYTHON).mkdir()
    assert mac.run().code == 0 and (mac.opt / "python" / PYTHON / "bin/python3.13").exists()


# --- running it again ---

def test_the_same_version_goes_on_without_sudo(mac):
    mac.install(VERSION)
    mac.run()
    assert mac.code == 0 and not any(call.startswith(("sudo", "curl", "git")) for call in mac.calls)


@pytest.mark.parametrize("code", [1, 134, 137, 138, 139])
def test_an_environment_that_is_broken_or_killed_is_made_again(mac, code):
    mac.install(VERSION, broken=code)
    mac.run()
    assert mac.code == 0 and "it is made again" in mac.said, mac.said
    assert (mac.opt / "python" / PYTHON).exists() and not (mac.opt / "app/backend/.venv/broken").exists()


def test_an_upgrade_prepares_the_new_version_beside_the_old(mac):
    mac.install("0.3.9")
    mac.run("y\n")
    assert mac.code == 0 and (mac.opt / "app").exists() and (mac.opt / "app.next/backend/.venv/bin/python").exists()
    assert "install in" in mac.calls[-1] and "app.next/backend" in mac.calls[-1]


def test_an_older_version_is_refused(mac):
    mac.install("0.5.10")
    mac.run()
    assert mac.code == 1 and "newer than the 0.5.0" in mac.said


def test_an_interrupted_upgrade_is_put_right_first_and_gets_a_python_if_it_needs_one(mac):
    mac.install(VERSION, broken=1)
    (mac.opt / "upgrade.json").write_text("{}")
    mac.run()
    assert mac.code == 0 and "An earlier upgrade stopped half way" in mac.said and not (mac.opt / "upgrade.json").exists()
    assert (mac.opt / "python" / PYTHON).exists()
