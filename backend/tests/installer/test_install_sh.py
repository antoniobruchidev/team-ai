"""scripts/install.sh, run as `curl ... | bash` runs it: the script on standard input, a terminal (a
pseudo-terminal here) for the questions. Nothing real is reached: the script sees a made-up root and
home, and a PATH that holds only stand-ins and a few harmless file tools."""

import fcntl
import hashlib
import os
import pty
import shutil
import socket
import subprocess
import tarfile
import termios
import threading
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from app.installer import service
from app.installer.state import Paths

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "install.sh"
VERSION = "0.5.0"
OLDER = "0.3.1"
RELEASES = "https://github.com/antoniobruchidev/team-ai/releases/download"
UBUNTU_2404 = 'PRETTY_NAME="Ubuntu 24.04.3 LTS"\nID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n'
DEBIAN_12 = 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\nVERSION_ID="12"\n'
FEDORA = 'PRETTY_NAME="Fedora Linux 42"\nID=fedora\nVERSION_ID=42\n'
PACKAGES = ["git", "curl", "ca-certificates", "python3", "python3-venv", "bubblewrap", "passt", "nftables", "iproute2",
            "dbus-user-session"]
LISTENING = "   0: 0100007F:1D10 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1 1\n"

# The only real programs the script can find.
REAL_TOOLS = ["cat", "chmod", "cp", "flock", "gzip", "mkdir", "mktemp", "mv", "readlink", "rm", "sha256sum", "sort", "stat", "tar"]
# Reaching one of these without a stand-in fails the test.
FORBIDDEN = ["sudo", "su", "apt-get", "dpkg-query", "git", "curl", "loginctl", "systemd-run", "pip", "python3"]

# Every machine: who is asking and what it runs on.
MACHINE = {
    "id": 'case "$1" in -u) echo 1000 ;; -un) echo someone ;; *) exit 9 ;; esac',
    "uname": 'case "$1" in -s) echo Linux ;; -m) echo x86_64 ;; *) exit 9 ;; esac',
    "systemctl": r"""
case "$*" in
  "--user show-environment") ;;
  "--user show -p UnitPath --value") echo "$HOME/.config/systemd/user $FAKE/etc $FAKE/lib" ;;
  "--user daemon-reload"|"--user start dbus.socket") exit 1 ;;  # not there unless a test brings it
  *) echo "UNSTUBBED systemctl $*" >>"$CALLS"; exit 97 ;;
esac""",
    "df": 'echo "    Avail"; echo 90000000',
}
# A machine where the install can go through.
WORLD = {
    "sudo": r"""
case "$1" in
  -v) exit 0 ;;
  -n) exit 1 ;;  # needs a password, as on most computers
  env) shift; while [[ "$1" == *=* ]]; do shift; done; exec "$@" ;;
  apt-get) exec "$@" ;;
  install) for last; do :; done
    case "$last" in "$TEAMAI_TEST_ROOT"/opt/teamai) mkdir -p "$last"; exit 0 ;; esac ;;
esac
echo "UNSTUBBED sudo $*" >>"$CALLS"; exit 97""",
    "apt-get": r"""
[ "$1" = update ] && exit 0
for word; do case "$word" in install|-*) ;; *) echo "$word" >>"$FAKE/packages" ;; esac; done""",
    "dpkg-query": r"""
for last; do :; done
while read -r name; do [ "$name" = "$last" ] && { echo "install ok installed"; exit 0; }; done <"$FAKE/packages"
echo "no packages found matching $last" >&2; exit 1""",
    "git": r"""
for last; do :; done
[[ " $* " == *" rev-parse HEAD "* ]] && { cat "$FAKE/commit"; exit 0; }
[[ " $* " == *" clone "* ]] || { echo "UNSTUBBED git $*" >>"$CALLS"; exit 97; }
[ -e "$last" ] && { echo "destination path already exists" >&2; exit 128; }
mkdir -p "$last/backend" "$last/scripts"
echo 'VERSION="0.5.0"' >"$last/scripts/install.sh"
echo "fastapi==1 --hash=sha256:00" >"$last/backend/requirements.lock" """,
    "curl": r"""
while [ $# -gt 0 ]; do case "$1" in -o) to="$2"; shift ;; https://*) url="$1" ;; esac; shift; done
cp "$FAKE/release/${url##*/}" "$to" """,
}

# The user's D-Bus once its package is there: `start` makes its socket, but only after a reload.
BUS_STARTS = r"""
case "$*" in
  "--user show -p UnitPath --value") echo "$HOME/.config/systemd/user" ;;
  "--user daemon-reload") cat /dev/null >"$FAKE/reloaded" ;;
  "--user start dbus.socket") [ -e "$FAKE/reloaded" ] && [[ "$(<"$FAKE/packages")" == *dbus-user-session* ]] &&
    mv "$FAKE/bus-to-come" "$XDG_RUNTIME_DIR/bus" ;;
esac"""
ASKED_FOR_SUDO = ["sudo -n true", "sudo -v"]

SYSTEM_PYTHON = r"""
case "$*" in
  "-c import sys; print("*) cat "$FAKE/python-version" ;;
  "-c import ensurepip, venv") [ ! -e "$FAKE/no-venv" ] ;;
  "-m venv "*) mkdir -p "$3/bin"; cp "$FAKE/venv-python" "$3/bin/python" ;;
  *) echo "UNSTUBBED python3 $*" >>"$CALLS"; exit 97 ;;
esac"""
# The Python of an environment. A file named `broken` beside its bin/ makes every import fail.
VENV_PYTHON = r"""
case "$*" in
  "-m pip install "*) [ ! -e "$FAKE/pip-fails" ] ;;
  "-c import app.main as m; m.app"|"-c import app.installer")
    if [ -e "${0%/bin/python}/killed-by" ]; then kill -s "$(cat "${0%/bin/python}/killed-by")" $$; fi
    [ ! -e "$FAKE/imports-fail" ] && [ ! -e "${0%/bin/python}/broken" ] ;;
  "-m app.installer recover") echo "recover in $PWD from $(readlink /proc/self/fd/0)" >>"$CALLS"
    [ -e "$FAKE/recover-fails" ] && exit 1
    rm "$TEAMAI_TEST_ROOT/opt/teamai/upgrade.json" ;;
  "-m app.installer install") flock -n "$HOME" true || echo held >"$FAKE/lock-at-the-end"
    [ -z "${TEAMAI_BUS_STARTED:-}" ] || echo "$TEAMAI_BUS_STARTED" >"$FAKE/told-of-the-bus"
    echo "install in $PWD from $(readlink /proc/self/fd/0)" >>"$CALLS" ;;
  *) echo "UNSTUBBED venv python $*" >>"$CALLS"; exit 97 ;;
esac"""


@dataclass
class Result:
    code: int
    out: str  # standard output and errors
    asked: str  # what only the terminal got
    calls: list[str]
    tty: str

    @property
    def said(self) -> str:
        return self.out + self.asked

    def called(self, name: str) -> list[str]:
        return [c for c in self.calls if c.split(" ")[0] == name]


class Machine:
    """A made-up computer under tmp_path. Its folders have spaces in their names on purpose."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "the root"
        self.home = tmp_path / "the home"
        self.fake = tmp_path / "fake"
        self.bin = tmp_path / "bin"
        self.log = tmp_path / "calls.log"
        self.opt = self.root / "opt" / "teamai"
        self.config = self.home / ".config" / "harness"
        if self.root.exists():  # a second run on the same computer
            return
        for folder in ("etc", "opt", "proc/net", "usr/bin"):
            (self.root / folder).mkdir(parents=True)
        (self.root / ".teamai-test-root").touch()
        (self.root / "etc/passwd").write_text("root:x:0:0::/root:/bin/bash\nsomeone:x:1000:1000::/home/someone:/bin/bash\n")
        (self.root / "proc/net/tcp").write_text("  sl  local_address rem_address   st\n")
        self.home.mkdir()
        self.bin.mkdir()
        (self.fake / "tmp").mkdir(parents=True)
        (self.fake / "packages").write_text("\n".join(PACKAGES) + "\n")
        (self.fake / "python-version").write_text("3.12\n")
        self.stub(self.fake / "venv-python", VENV_PYTHON, "$0")
        self.stub(self.root / "usr/bin/python3", SYSTEM_PYTHON, "python3")
        self.runtime = self.fake / "run"
        self.runtime.mkdir()
        self.make_socket("run/bus")
        self.publish()

    def make_socket(self, name: str) -> None:
        folder = os.open(self.fake, os.O_PATH)  # the whole path is too long for a socket's address
        try:
            with socket.socket(socket.AF_UNIX) as made:
                made.bind(f"/proc/self/fd/{folder}/{name}")
        finally:
            os.close(folder)

    def without_bus(self, comes: bool = True) -> None:
        """No D-Bus of the user runs. With `comes`, BUS_STARTS can start it."""
        (self.fake / "run/bus").unlink()
        if comes:
            self.make_socket("bus-to-come")

    def stub(self, path: Path, body: str, name: str) -> None:
        path.unlink(missing_ok=True)
        path.write_text(f'#!/bin/bash\necho "{name} $*" >>"$CALLS"\n'
                        f'[ ! -e "/proc/$$/fd/9" ] || echo "{name} $*" >>"$FAKE/lock-holders"\n{body}\n')
        path.chmod(0o755)

    def publish(self) -> None:
        """The release's frontend files, as the stand-in for curl serves them."""
        release, site = self.fake / "release", self.fake / "site"
        release.mkdir()
        site.mkdir()
        (site / "index.html").write_text("the canvas")
        archive = release / f"teamai-frontend-{VERSION}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(site, arcname=".")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (release / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n")

    def install(self, version: str, folder: str = "app", broken: bool = False) -> Path:
        """A TeamAI that an earlier run put in place."""
        app = self.opt / folder
        (app / "scripts").mkdir(parents=True)
        (app / "scripts/install.sh").write_text(f'#!/usr/bin/env bash\nVERSION="{version}"\n')
        (app / "backend/.venv/bin").mkdir(parents=True)
        (app / "backend/requirements.lock").touch()
        shutil.copy(self.fake / "venv-python", app / "backend/.venv/bin/python")
        if broken:
            (app / "backend/.venv/broken").touch()
        self.opt.chmod(0o755)
        self.mark()
        return app

    def mark(self) -> None:
        self.config.mkdir(parents=True, exist_ok=True)
        (self.config / ".teamai-installer.json").write_text("{}")

    def environment(self, stubs: dict[str, str]) -> dict[str, str]:
        shutil.rmtree(self.bin)
        self.bin.mkdir()
        for name in FORBIDDEN:
            self.stub(self.bin / name, f'echo "UNSTUBBED {name} $*" >>"$CALLS"; exit 97', name)
        for name in REAL_TOOLS:
            (self.bin / name).symlink_to(shutil.which(name, path="/usr/bin:/bin"))
        for name, body in {**MACHINE, **stubs}.items():
            self.stub(self.bin / name, body, name)
        self.log.write_text("")
        return {"PATH": str(self.bin), "HOME": str(self.home), "TMPDIR": str(self.fake / "tmp"), "USER": "someone",
                "LANG": "it_IT.UTF-8", "CALLS": str(self.log), "FAKE": str(self.fake),
                "XDG_RUNTIME_DIR": str(self.fake / "run"),
                "TEAMAI_TEST_ROOT": str(self.root)}

    def files(self) -> dict[str, bytes | None]:
        """Everything in the made-up root and home, to show that a run changed nothing."""
        return {str(p): p.read_bytes() if p.is_file() else None
                for top in (self.root, self.home) for p in top.rglob("*")}


def run_installer(tmp_path: Path, *, stubs: dict[str, str], answers: str = "", os_release: str = UBUNTU_2404,
                  terminal: bool = True, env: dict[str, str] | None = None, script: str | None = None) -> Result:
    machine = Machine(tmp_path)
    (machine.root / "etc/os-release").write_text(os_release)
    environ = {**machine.environment(stubs), **(env or {})}
    main, side = pty.openpty()
    try:
        modes = termios.tcgetattr(side)
        modes[3] &= ~termios.ECHO
        termios.tcsetattr(side, termios.TCSANOW, modes)
        tty = os.ttyname(side)
        if terminal:
            environ["TEAMAI_TEST_TTY"] = tty
        os.write(main, answers.encode() + b"\x04" * 20)  # then the end of the input, never a test that hangs
        asked: list[bytes] = []

        def drain() -> None:
            try:
                while chunk := os.read(main, 4096):
                    asked.append(chunk)
            except OSError:  # the last holder closed the terminal
                pass

        reader = threading.Thread(target=drain)
        reader.start()
        try:
            r = subprocess.run(["/bin/bash"], input=script or SCRIPT.read_text(), text=True, env=environ, cwd=machine.home,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, timeout=60)
        finally:
            os.close(side)
            reader.join(10)
    finally:
        os.close(main)
    result = Result(r.returncode, r.stdout, b"".join(asked).decode().replace("\r\n", "\n"),
                    machine.log.read_text().splitlines(), tty)
    assert "UNSTUBBED" not in "\n".join(result.calls), result
    assert "command not found" not in result.out and "unbound variable" not in result.out, result
    return result


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def assert_handed_over(r: Result, machine: Machine, folder: str) -> None:
    backend = machine.opt / folder / "backend"
    assert r.code == 0, r
    assert r.calls[-2:] == [f"{backend}/.venv/bin/python -m app.installer install",
                            f"install in {backend} from {r.tty}"]


def assert_refused(r: Result, machine: Machine, before: dict) -> None:
    assert r.code == 1, r
    assert not r.called("sudo") and not r.called("curl") and not r.called("git")
    assert machine.files() == before


# --- the download itself -------------------------------------------------------------------------

def test_cut_short_does_nothing(machine):
    lines = SCRIPT.read_text().splitlines(keepends=True)
    assert lines[-1] == 'main "$@"\n'
    env = machine.environment(WORLD)
    (machine.root / "etc/os-release").write_text(UBUNTU_2404)
    before = machine.files()
    for n in range(len(lines)):
        subprocess.run(["/bin/bash"], input="".join(lines[:n]), text=True, env=env, cwd=machine.home,
                       capture_output=True, start_new_session=True, timeout=30)
        assert machine.log.read_text() == "", f"cut after line {n}"
    assert machine.files() == before


def test_version_is_on_its_own_line():
    assert f'VERSION="{VERSION}"' in SCRIPT.read_text().splitlines()


def test_test_variables_need_a_test_root(tmp_path, machine):
    # Set by accident, they stop the script instead of pointing it somewhere else.
    (machine.root / ".teamai-test-root").unlink()
    before = machine.files()
    r = run_installer(tmp_path, stubs=WORLD)
    before[str(machine.root / "etc/os-release")] = UBUNTU_2404.encode()
    assert r.code == 1 and "TEAMAI_TEST_ROOT" in r.out and r.calls == []
    assert machine.files() == before
    r = run_installer(tmp_path, stubs=WORLD, env={"TEAMAI_TEST_ROOT": ""})
    assert r.code == 1 and "TEAMAI_TEST_ROOT" in r.out and r.calls == []


# --- the checks: nothing changes -----------------------------------------------------------------

def refused(tmp_path: Path, machine: Machine, **kw) -> Result:
    (machine.root / "etc/os-release").write_text(kw.get("os_release", UBUNTU_2404))
    before = machine.files()
    r = run_installer(tmp_path, **{"stubs": WORLD, **kw})
    assert_refused(r, machine, before)
    return r


def test_root_is_refused(tmp_path, machine):
    r = refused(tmp_path, machine, stubs={**WORLD, "id": "echo 0"})
    assert "your normal user" in r.said


def test_no_terminal_is_refused(tmp_path, machine):
    r = refused(tmp_path, machine, terminal=False)  # a new session has no /dev/tty: the real check runs
    assert "terminal" in r.said


def test_no_systemd_session_is_refused(tmp_path, machine):
    r = refused(tmp_path, machine, stubs={**WORLD, "systemctl": "echo 'Failed to connect to bus' >&2; exit 1"})
    assert "systemd" in r.said


def test_other_processor_is_refused(tmp_path, machine):
    r = refused(tmp_path, machine, stubs={**WORLD, "uname": '[ "$1" = -s ] && echo Linux || echo armv7l'})
    assert "armv7l" in r.said


@pytest.mark.parametrize("version", ["3.10", "3.9", "2.7"])
def test_old_python_is_refused(tmp_path, machine, version):
    (machine.fake / "python-version").write_text(f"{version}\n")
    r = refused(tmp_path, machine)
    assert "3.11" in r.said and version in r.said


def test_no_python_is_refused_where_packages_are_not_installed(tmp_path, machine):
    (machine.root / "usr/bin/python3").unlink()
    r = refused(tmp_path, machine, os_release=FEDORA)
    assert "3.11" in r.said


def test_manual_clone_is_left_alone(tmp_path, machine):
    machine.config.mkdir(parents=True)
    (machine.config / "owner-token").write_text("someone's")
    r = refused(tmp_path, machine)
    assert ".config/harness" in r.said


def test_port_in_use_is_refused(tmp_path, machine):
    with (machine.root / "proc/net/tcp").open("a") as f:
        f.write(LISTENING)
    r = refused(tmp_path, machine)
    assert "7440" in r.said


def test_port_in_use_over_ipv6_is_refused(tmp_path, machine):
    (machine.root / "proc/net/tcp6").write_text(LISTENING.replace("0100007F", "0" * 32))
    assert "7440" in refused(tmp_path, machine).said


def test_connection_from_that_port_is_not_a_server(tmp_path, machine):
    (machine.root / "proc/net/tcp").write_text(LISTENING.replace(" 0A ", " 01 "))
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, answers="y\n"), machine, "app")


def test_operator_user_of_another_teamai_is_refused(tmp_path, machine):
    with (machine.root / "etc/passwd").open("a") as f:
        f.write("harness-operator:x:990:990::/var/lib/harness-operator:/bin/bash\n")
    assert "harness-operator" in refused(tmp_path, machine).said


def test_kept_data_is_accepted(tmp_path, machine):
    machine.mark()
    (machine.config / "owner-token").write_text("kept")
    with (machine.root / "etc/passwd").open("a") as f:
        f.write("harness-operator:x:990:990::/var/lib/harness-operator:/bin/bash\n")
    with (machine.root / "proc/net/tcp").open("a") as f:
        f.write(LISTENING)
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, answers="y\n"), machine, "app")
    assert (machine.config / "owner-token").read_text() == "kept"


# --- a systemd unit named teamai.service that is not ours ---

BY_HAND = "[Service]\nWorkingDirectory=/home/someone/team-ai/backend\nExecStart=/home/someone/team-ai/run\n"


def units(machine) -> Path:
    folder = machine.home / ".config/systemd/user"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.mark.parametrize("record", [False, True])  # True: kept data of ours, and then one set up by hand
@pytest.mark.parametrize("where", ["home", "etc", "lib"])
def test_a_unit_of_another_teamai_stops_it(tmp_path, machine, where, record):
    folder = units(machine) if where == "home" else machine.fake / where
    folder.mkdir(exist_ok=True)
    (folder / "teamai.service").write_text(BY_HAND)
    if record:
        machine.mark()
    r = refused(tmp_path, machine)
    assert f"{folder}/teamai.service" in r.said and "Nothing was changed" in r.said


@pytest.mark.parametrize("where", ["home", "etc"])
def test_a_drop_in_without_our_unit_stops_it(tmp_path, machine, where):
    folder = (units(machine) if where == "home" else machine.fake / where) / "teamai.service.d"
    folder.mkdir(parents=True)
    (folder / "extra.conf").write_text("[Service]\nEnvironment=X=1\n")
    said = refused(tmp_path, machine).said
    assert f"{folder}/extra.conf" in said and "Nothing was changed" in said
    # It may be the person's change to our own service, from before an uninstall.
    assert "another way" not in said and "another program" not in said
    assert "To keep it, move it" in said and "put it back" in said


def test_a_unit_is_named_before_a_drop_in(tmp_path, machine):
    """The drop-in is that unit's."""
    (units(machine) / "teamai.service.d").mkdir()
    (units(machine) / "teamai.service.d/extra.conf").touch()
    (machine.fake / "lib").mkdir()
    (machine.fake / "lib/teamai.service").write_text(BY_HAND)
    said = refused(tmp_path, machine).said
    assert f"{machine.fake}/lib/teamai.service" in said and "extra.conf" not in said


def our_unit(machine) -> str:
    return service.unit_text(replace(Paths.default(), app=machine.opt / "app"))


@pytest.mark.parametrize("cut", ["empty", "zeros", "in a line", "after a line", "in the program", "after the program"])
@pytest.mark.parametrize("record", ["ours", "upgrade", ""])
def test_our_own_unit_that_a_cut_left_torn_goes_on(tmp_path, machine, cut, record):
    text = our_unit(machine)
    torn = {"empty": "", "zeros": "\0" * len(text), "in a line": text[:30], "after a line": text[:text.index("Env")],
            "in the program": text[:text.index("/.venv")], "after the program": text[:text.index(" -m uvicorn")]}[cut]
    unit = units(machine) / "teamai.service"
    unit.write_text(torn)
    if not record:  # then nothing says that it is ours
        assert str(unit) in refused(tmp_path, machine).said
        return
    if record == "ours":
        machine.mark()
    else:  # the record's folder is on its way back
        machine.install(VERSION)
        machine.config.joinpath(".teamai-installer.json").unlink(missing_ok=True)
        (machine.opt / "upgrade.json").write_text("{}")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert "did not set up" not in r.said and r.code == 0
    assert (r.called("recover") != []) == (record == "upgrade")


@pytest.mark.parametrize("text", ["[Unit]\nDescription=Team tool\n", "[Service]\n", "\n"])
def test_a_short_unit_with_other_words_is_not_ours(tmp_path, machine, text):
    machine.mark()
    unit = units(machine) / "teamai.service"
    unit.write_text(text)
    assert str(unit) in refused(tmp_path, machine).said


def test_a_unit_that_is_masked_or_a_dangling_link_stops_it(tmp_path, machine):
    for target in ("/dev/null", "/nowhere/teamai.service"):
        unit = units(machine) / "teamai.service"
        unit.unlink(missing_ok=True)
        unit.symlink_to(target)
        assert f"{unit}" in refused(tmp_path, machine).said


def test_a_unit_that_only_names_our_folder_is_not_ours(tmp_path, machine):
    (units(machine) / "teamai.service").write_text(f"# not {machine.opt}/app/backend\n{BY_HAND}")
    refused(tmp_path, machine)


@pytest.mark.parametrize("comes", ["this release", "an earlier one"])
def test_our_own_unit_goes_on_with_kept_data(tmp_path, machine, comes):
    """Also with the person's changes beside it, and with another that it goes before."""
    machine.mark()
    paths = replace(Paths.default(), app=machine.opt / "app")
    text = service.unit_text(paths)
    if comes == "an earlier one":
        text = text.replace("TimeoutStopSec=20\n", "").replace("--port 7440", "--port 7440 --no-access-log")
    (units(machine) / "teamai.service").write_text(text)
    (units(machine) / "teamai.service.d").mkdir()
    (units(machine) / "teamai.service.d/override.conf").write_text("[Service]\nNice=5\n")
    (machine.fake / "etc").mkdir()
    (machine.fake / "etc/teamai.service").write_text(BY_HAND)
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, answers="y\n"), machine, "app")


def test_drop_ins_for_every_service_are_not_teamais(tmp_path, machine):
    """Fedora has one."""
    (machine.fake / "lib/service.d").mkdir(parents=True)
    (machine.fake / "lib/service.d/10-timeout-abort.conf").touch()
    (machine.fake / "lib/teamai.service.d").mkdir()
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, answers="y\n"), machine, "app")


def test_a_systemd_that_does_not_name_its_folders_stops_it(tmp_path, machine):
    r = refused(tmp_path, machine, stubs={**WORLD, "systemctl": '[ "$2" = show-environment ]'})
    assert "systemd" in r.said


def test_what_an_uninstall_cut_off_left_is_not_an_installed_teamai(tmp_path, machine):
    machine.install(OLDER, "app.previous")
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, answers="y\ny\n"), machine, "app")


def test_little_space_is_refused(tmp_path, machine):
    r = refused(tmp_path, machine, stubs={**WORLD, "df": 'echo "  Avail"; echo 500000'})
    assert "GB" in r.said


# --- sudo ----------------------------------------------------------------------------------------

def test_user_without_sudo_gets_the_fix(tmp_path, machine):
    r = run_installer(tmp_path, stubs={**WORLD, "sudo": "exit 1"})
    assert r.code == 1
    assert "usermod -aG sudo someone" in r.said
    assert r.called("sudo") == ASKED_FOR_SUDO
    assert list((machine.root / "opt").iterdir()) == []


@pytest.mark.parametrize("os_release, advice, not_said", [
    (UBUNTU_2404, "\n  sudo usermod -aG sudo someone", "su - -c"),  # root has no password there
    (DEBIAN_12, "\n  su - -c 'usermod -aG sudo someone'", "wheel"),
    (FEDORA, "\n  su - -c 'usermod -aG wheel someone'", "-aG sudo")])
def test_the_fix_for_an_account_without_sudo_works_on_that_system(tmp_path, machine, os_release, advice, not_said):
    tools = {name: "exit 9" for name in ("bwrap", "pasta", "nft", "ip")}
    r = run_installer(tmp_path, stubs={**WORLD, **tools, "sudo": "exit 1"}, os_release=os_release)
    assert r.code == 1 and advice in r.said and not_said not in r.said


def test_no_sudo_program_gets_the_fix(tmp_path, machine, monkeypatch):
    monkeypatch.setattr(f"{__name__}.FORBIDDEN", [n for n in FORBIDDEN if n != "sudo"])
    r = run_installer(tmp_path, stubs={k: v for k, v in WORLD.items() if k != "sudo"})
    assert r.code == 1 and "apt-get install" in r.said and "usermod -aG sudo someone" in r.said
    assert list((machine.root / "opt").iterdir()) == []


def test_no_to_the_folder_stops(tmp_path, machine):
    for answers in ("n\n", "\n", ""):  # no, Enter, and a terminal that went away
        r = run_installer(tmp_path, stubs=WORLD, answers=answers)
        assert r.code == 1 and r.called("sudo") == ASKED_FOR_SUDO and not r.called("git")
        assert "sudo install -d -o someone -m 755 " in r.asked and "/opt/teamai" in r.asked
        assert "run the same command again" in r.said


def test_an_unclear_answer_asks_again(tmp_path, machine):
    r = run_installer(tmp_path, stubs=WORLD, answers="maybe\nyes\n")
    assert_handed_over(r, machine, "app")
    assert r.asked.count("[y/N]") == 2


def test_passwordless_sudo_is_accepted(tmp_path, machine):
    # Ubuntu's cloud images: every command is allowed without a password, and `sudo -v` still wants one.
    sudo = 'case "$1" in -v) exit 1 ;; -n) exit 0 ;; esac\n' + WORLD["sudo"]
    assert_handed_over(run_installer(tmp_path, stubs={**WORLD, "sudo": sudo}, answers="y\n"), machine, "app")


# --- one at a time, and Ctrl-C -------------------------------------------------------------------

def test_a_second_copy_is_refused(tmp_path, machine):
    machine.install(VERSION)
    (machine.opt / "upgrade.json").write_text("{}")  # the first copy is in the middle of a switch
    held = os.open(machine.home, os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = refused(tmp_path, machine)
    finally:
        os.close(held)
    assert "The installer is already running in another terminal." in r.said
    assert {c.split(" ")[0] for c in r.calls} == {"id", "uname"}


def test_no_flock_is_refused(tmp_path, machine, monkeypatch):
    monkeypatch.setattr(f"{__name__}.REAL_TOOLS", [t for t in REAL_TOOLS if t != "flock"])
    assert "flock" in refused(tmp_path, machine).said


def test_the_next_stage_holds_the_lock_and_other_programs_do_not(tmp_path, machine):
    (machine.fake / "packages").write_text("git\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\ny\n")
    assert_handed_over(r, machine, "app")
    assert (machine.fake / "lock-at-the-end").read_text() == "held\n"
    holders = (machine.fake / "lock-holders").read_text().splitlines()
    assert f"{machine.opt}/app/backend/.venv/bin/python -m app.installer install" in holders
    could_outlive = ("sudo ", "apt-get ", "git ", "curl ", "python3 -m venv", "-m pip", "-c import app")
    assert not [h for h in holders if any(word in h for word in could_outlive)]


def test_ctrl_c_during_the_package_refresh_stops(tmp_path, machine):
    # sudo can run apt on a terminal of its own: then Ctrl-C reaches apt and not the script.
    (machine.fake / "packages").write_text("git\n")
    r = run_installer(tmp_path, stubs={**WORLD, "apt-get": "kill -INT $$"}, answers="y\ny\n")
    assert r.code == 1 and "Stopped." in r.said and "run the same command again" in r.said
    assert r.called("apt-get") == ["apt-get update"] and not r.called("git")


def test_failed_package_refresh_still_tries_to_install(tmp_path, machine):
    (machine.fake / "packages").write_text("git\n")
    apt = '[ "$1" = update ] && exit 100\n' + WORLD["apt-get"]
    assert_handed_over(run_installer(tmp_path, stubs={**WORLD, "apt-get": apt}, answers="y\ny\n"), machine, "app")


@pytest.mark.parametrize("switching", [False, True])
def test_ctrl_c_while_looking_at_the_environment_is_not_a_broken_one(tmp_path, machine, switching):
    app = machine.install(VERSION)
    (app / "backend/.venv/killed-by").write_text("INT")
    if switching:
        machine.install(OLDER, "app.previous")
        (machine.opt / "upgrade.json").write_text("{}")
    r = refused(tmp_path, machine)
    assert "Stopped." in r.said and not any("venv" in c and "import" not in c for c in r.calls)
    assert not any("app.previous" in c for c in r.calls)


def test_environment_that_crashes_is_rebuilt(tmp_path, machine):
    app = machine.install(VERSION)
    (app / "backend/.venv/killed-by").write_text("SEGV")
    assert_handed_over(run_installer(tmp_path, stubs=WORLD), machine, "app")
    assert not (app / "backend/.venv/killed-by").exists()


@pytest.mark.parametrize("name", ["dpkg-query", "sudo", "id"])
def test_ctrl_c_in_another_check_stops(tmp_path, machine, name):
    r = run_installer(tmp_path, stubs={**WORLD, name: "kill -INT $$"}, answers="y\ny\n")
    assert r.code == 1 and "Stopped." in r.said and len(r.called(name)) == 1
    assert not r.called("apt-get") and not r.called("git")


# --- packages ------------------------------------------------------------------------------------

@pytest.mark.parametrize("os_release", [UBUNTU_2404, DEBIAN_12])
def test_only_missing_packages_are_installed(tmp_path, machine, os_release):
    (machine.fake / "packages").write_text("\n".join(p for p in PACKAGES if p not in ("passt", "python3-venv")) + "\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\ny\n", os_release=os_release)
    assert_handed_over(r, machine, "app")
    update, install = r.called("apt-get")
    assert update == "apt-get update"
    assert [w for w in install.split()[1:] if not w.startswith("-")] == ["install", "python3-venv", "passt"]
    # Both commands are shown in full, under one question, exactly as they then ran.
    first_question = r.asked.split("[y/N]")[0]
    ran = [c for c in r.called("sudo") if "apt-get" in c]
    assert len(ran) == 2 and all(c in first_question for c in ran)
    assert "DEBIAN_FRONTEND=noninteractive" in ran[1]


def test_nothing_missing_means_no_apt(tmp_path, machine):
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert_handed_over(r, machine, "app")
    assert not r.called("apt-get")
    assert r.called("systemctl") == ["systemctl --user show-environment", "systemctl --user show -p UnitPath --value"]


def test_the_users_bus_is_installed_and_starts_in_the_same_run(tmp_path, machine):
    """Debian's cloud images have none, and its package alone starts nothing before the next login."""
    machine.without_bus()
    (machine.fake / "packages").write_text("\n".join(p for p in PACKAGES if p != "dbus-user-session") + "\n")
    r = run_installer(tmp_path, stubs={**WORLD, "systemctl": BUS_STARTS}, answers="y\ny\n", os_release=DEBIAN_12)
    assert_handed_over(r, machine, "app")
    assert r.called("apt-get")[1].endswith(" dbus-user-session")
    assert (machine.fake / "run/bus").is_socket()
    assert "does not start" not in r.said


def test_a_bus_from_another_package_is_enough(tmp_path, machine):
    (machine.fake / "packages").write_text("\n".join(p for p in PACKAGES if p != "dbus-user-session") + "\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n", os_release=DEBIAN_12)
    assert_handed_over(r, machine, "app")
    assert not r.called("apt-get")


def test_a_bus_that_does_not_start_is_told_and_the_install_goes_on(tmp_path, machine):
    machine.without_bus(comes=False)
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n", os_release=DEBIAN_12)
    assert_handed_over(r, machine, "app")
    assert "D-Bus" in r.said and "Restart the computer" in r.said


def test_the_same_command_again_starts_a_bus_that_was_installed_meanwhile(tmp_path, machine):
    machine.install(VERSION)
    machine.without_bus()
    r = run_installer(tmp_path, stubs={**WORLD, "systemctl": BUS_STARTS})
    assert_handed_over(r, machine, "app")
    assert (machine.fake / "run/bus").is_socket() and not r.called("sudo")
    assert "D-Bus was not running and is now" in r.out


@pytest.mark.parametrize("bus", ["runs", "does not start"])
def test_a_teamai_that_a_restart_would_not_help_is_not_restarted(tmp_path, machine, bus):
    machine.install(VERSION)
    if bus != "runs":
        machine.without_bus(comes=False)
    r = run_installer(tmp_path, stubs=WORLD)
    assert_handed_over(r, machine, "app")
    assert "is now" not in r.out and not (machine.fake / "told-of-the-bus").exists()


def test_the_restart_after_the_bus_started_is_left_to_the_next_stage(tmp_path, machine):
    """That one asks when an Operator or a run is at work, and says when it fails."""
    machine.install(VERSION)
    machine.without_bus()
    r = run_installer(tmp_path, stubs={**WORLD, "systemctl": BUS_STARTS})
    assert_handed_over(r, machine, "app")
    assert (machine.fake / "told-of-the-bus").read_text() == "yes\n"
    assert r.called("systemctl")[-1] == "systemctl --user start dbus.socket"


def test_a_variable_of_the_persons_shell_restarts_nothing(tmp_path, machine):
    machine.install(VERSION)
    assert_handed_over(run_installer(tmp_path, stubs=WORLD, env={"TEAMAI_BUS_STARTED": "yes"}), machine, "app")
    assert not (machine.fake / "told-of-the-bus").exists()


def test_other_linux_waits_for_the_users_bus(tmp_path, machine):
    machine.without_bus()
    tools = {name: "exit 9" for name in ("bwrap", "pasta", "nft", "ip")}
    r = run_installer(tmp_path, stubs={**WORLD, **tools}, answers="\n", os_release=FEDORA)
    assert r.code == 1 and "D-Bus" in r.asked and "dbus-user-session" in r.asked and not r.called("git")
    r = run_installer(tmp_path, stubs={**WORLD, **tools, "systemctl": BUS_STARTS}, answers="y\n", os_release=FEDORA)
    assert_handed_over(r, machine, "app")
    assert "press Enter" not in r.asked


def test_no_to_packages_stops(tmp_path, machine):
    (machine.fake / "packages").write_text("git\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="n\n")
    assert r.code == 1 and not r.called("apt-get")
    assert "run the same command again" in r.said and "antoniobruchi.dev/install/teamai.sh | bash" in r.said
    assert list((machine.root / "opt").iterdir()) == []


def test_failed_packages_stop(tmp_path, machine):
    (machine.fake / "packages").write_text("git\n")
    r = run_installer(tmp_path, stubs={**WORLD, "apt-get": "exit 100"}, answers="y\ny\n")
    assert r.code == 1 and not r.called("git") and "run the same command again" in r.said


def test_other_linux_waits_for_packages(tmp_path, machine):
    (machine.fake / "no-venv").touch()
    tools = {name: "exit 9" for name in ("pasta", "nft", "ip")}
    # bwrap and venv stay missing, however often Enter is pressed.
    present = {**WORLD, **tools}
    r = run_installer(tmp_path, stubs=present, answers="\n\n", os_release=FEDORA)
    assert r.code == 1 and not r.called("apt-get") and "bwrap" in r.said and "venv" in r.said
    assert "nft" not in r.asked and r.asked.count("press Enter") >= 2  # still missing: asked again
    assert not r.called("git")

    (machine.fake / "no-venv").unlink()
    r = run_installer(tmp_path, stubs={**present, "bwrap": "exit 9"}, answers="y\n", os_release=FEDORA)
    assert_handed_over(r, machine, "app")
    assert not r.called("apt-get")


def test_other_linux_continues_once_they_are_there(tmp_path, machine):
    # The stand-in for Python reports venv missing the first time it is asked, present the second.
    machine.stub(machine.root / "usr/bin/python3", SYSTEM_PYTHON.replace(
        '[ ! -e "$FAKE/no-venv" ]', '[ -e "$FAKE/asked" ] || { cat /dev/null >"$FAKE/asked"; exit 1; }'), "python3")
    tools = {name: "exit 9" for name in ("bwrap", "pasta", "nft", "ip")}
    r = run_installer(tmp_path, stubs={**WORLD, **tools}, answers="\ny\n", os_release=FEDORA)
    assert_handed_over(r, machine, "app")
    assert not r.called("apt-get") and r.asked.count("press Enter") == 1


# --- the download and the environment ------------------------------------------------------------

def test_fresh_install_hands_over_from_app(tmp_path, machine):
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert_handed_over(r, machine, "app")
    assert (machine.opt / "app/frontend/dist/index.html").read_text() == "the canvas"
    assert sorted(p.name for p in machine.opt.iterdir()) == ["app"]
    assert sorted(p.name for p in (machine.opt / "app").iterdir()) == ["backend", "frontend", "scripts"]
    clone = r.called("git")[0]
    assert "-c init.defaultBranch=" in clone  # without it, Debian's git explains branch names for ten lines
    assert clone.endswith(f"clone --depth 1 --branch v{VERSION} https://github.com/antoniobruchidev/team-ai.git "
                          f"{machine.opt}/app.next")
    name = f"teamai-frontend-{VERSION}.tar.gz"
    assert [c.split()[-1] for c in r.called("curl")] == [f"{RELEASES}/v{VERSION}/{name}", f"{RELEASES}/v{VERSION}/{name}.sha256"]
    pip = next(c for c in r.calls if " -m pip install " in c)
    assert "--require-hashes" in pip and pip.endswith(f"-r {machine.opt}/app.next/backend/requirements.lock")
    assert list((machine.fake / "tmp").iterdir()) == []


def test_everything_downloaded_is_readable_by_the_operator(tmp_path, machine):
    before = os.umask(0o077)
    try:
        run_installer(tmp_path, stubs=WORLD, answers="y\n")
    finally:
        os.umask(before)
    folders = [machine.opt / "app", machine.opt / "app/backend", machine.opt / "app/backend/.venv/bin"]
    assert all(f.stat().st_mode & 0o055 == 0o055 for f in folders)
    assert (machine.opt / "app/backend/requirements.lock").stat().st_mode & 0o044 == 0o044


def test_bad_checksum_stops(tmp_path, machine):
    (machine.fake / f"release/teamai-frontend-{VERSION}.tar.gz.sha256").write_text(
        f"{'0' * 64}  teamai-frontend-{VERSION}.tar.gz\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert r.code == 1 and "checksum" in r.said
    assert not (machine.opt / "app").exists() and not (machine.opt / "app.next/frontend").exists()


def pinned(commit: str, sum_: str) -> str:
    """The script as build-release.sh fills it in."""
    text = SCRIPT.read_text()
    assert text.count('\nCOMMIT=""\n') == text.count('\nWEB_SHA256=""\n') == 1
    return text.replace('\nCOMMIT=""\n', f'\nCOMMIT="{commit}"\n').replace('\nWEB_SHA256=""\n', f'\nWEB_SHA256="{sum_}"\n')


def test_the_released_script_installs_only_the_release_it_was_made_for(tmp_path, machine):
    archive = machine.fake / f"release/teamai-frontend-{VERSION}.tar.gz"
    good = hashlib.sha256(archive.read_bytes()).hexdigest()
    (machine.fake / "commit").write_text("a" * 40 + "\n")
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n", script=pinned("b" * 40, good))  # somebody moved the tag
    assert r.code == 1 and "not the TeamAI" in r.said and not (machine.opt / "app").exists() and not r.called("curl")
    # somebody replaced the web pages, and their checksum beside them
    r = run_installer(tmp_path, stubs=WORLD, script=pinned("a" * 40, "0" * 64))
    assert r.code == 1 and "checksum" in r.said and not (machine.opt / "app").exists()
    r = run_installer(tmp_path, stubs=WORLD, script=pinned("a" * 40, good))
    assert_handed_over(r, machine, "app")
    assert not any(c.endswith(".sha256") for c in r.called("curl"))


@pytest.mark.parametrize("text", ["", "not a checksum\n"])
def test_unreadable_checksum_stops(tmp_path, machine, text):
    (machine.fake / f"release/teamai-frontend-{VERSION}.tar.gz.sha256").write_text(text)
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert r.code == 1 and "checksum" in r.said and not (machine.opt / "app").exists()


def test_failed_download_stops_and_the_next_run_finishes(tmp_path, machine):
    r = run_installer(tmp_path, stubs={**WORLD, "curl": "exit 22"}, answers="y\n")
    assert r.code == 1 and "run the same command again" in r.said and not (machine.opt / "app").exists()
    r = run_installer(tmp_path, stubs=WORLD)  # the folder is there: no sudo question left
    assert_handed_over(r, machine, "app")
    assert r.called("sudo") == ASKED_FOR_SUDO


@pytest.mark.parametrize("problem", ["pip-fails", "imports-fail"])
def test_environment_that_does_not_work_stops(tmp_path, machine, problem):
    (machine.fake / problem).touch()
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert r.code == 1 and not (machine.opt / "app").exists()
    assert not any("app.installer" in c for c in r.calls)


def test_a_network_that_stalls_does_not_hang_it(tmp_path, machine):
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert all("--connect-timeout " in call and "--speed-time " in call and "--speed-limit " in call
               for call in r.called("curl"))
    assert "-c http.lowSpeedLimit=" in r.called("git")[0] and "-c http.lowSpeedTime=" in r.called("git")[0]


@pytest.mark.parametrize("name, when, said", [
    ("rm", "*app.next", "could not be deleted"), ("mkdir", "*.download", "could not be made"),
    ("mkdir", "*/dist", "could not be made"), ("mv", "*/app", "could not be put in its place"),
    ("mv", "*.venv", "could not be put in its place"), ("mktemp", "*", "temporary folder")])
def test_a_small_step_that_fails_says_what_happened_and_how_to_go_on(tmp_path, machine, name, when, said):
    real = shutil.which(name, path="/usr/bin:/bin")
    stub = f'for last; do :; done; case "$last" in {when}) echo "{name}: no space" >&2; exit 1 ;; esac; exec {real} "$@"'
    r = run_installer(tmp_path, stubs={**WORLD, name: stub}, answers="y\n")
    assert r.code == 1 and said in r.said and "run the same command again" in r.said, r
    assert not any("app.installer install" in call for call in r.calls)


def test_leftover_download_is_discarded(tmp_path, machine):
    (machine.opt / "app.next").mkdir(parents=True)
    (machine.opt / "app.next/half").touch()
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert_handed_over(r, machine, "app")
    assert not (machine.opt / "app/half").exists() and not (machine.opt / "app.next").exists()


# --- running it again ----------------------------------------------------------------------------

def test_same_version_hands_over_directly(tmp_path, machine):
    machine.install(VERSION)
    r = run_installer(tmp_path, stubs=WORLD)
    assert_handed_over(r, machine, "app")
    assert not r.called("sudo") and not r.called("git") and not r.called("curl")


def test_broken_environment_is_rebuilt(tmp_path, machine):
    app = machine.install(VERSION, broken=True)
    (app / ".env").write_text("MINE=1")
    r = run_installer(tmp_path, stubs=WORLD)
    assert_handed_over(r, machine, "app")
    assert not (app / "backend/.venv/broken").exists()
    assert (app / ".env").read_text() == "MINE=1" and not r.called("git") and not r.called("curl")
    assert sorted(p.name for p in (app / "backend").iterdir()) == [".venv", "requirements.lock"]


def test_broken_environment_stays_until_the_new_one_works(tmp_path, machine):
    app = machine.install(VERSION, broken=True)
    (machine.fake / "pip-fails").touch()
    r = run_installer(tmp_path, stubs=WORLD)
    assert r.code == 1 and (app / "backend/.venv/broken").exists()


def test_older_version_is_refused(tmp_path, machine):
    machine.install("0.10.0")  # newer than 0.5.0, though not as text
    r = refused(tmp_path, machine)
    assert "0.10.0" in r.said and VERSION in r.said


def test_unrecognised_program_folder_is_refused(tmp_path, machine):
    (machine.opt / "app").mkdir(parents=True)
    refused(tmp_path, machine)


def test_upgrade_hands_over_from_app_next(tmp_path, machine):
    app = machine.install(OLDER)
    r = run_installer(tmp_path, stubs=WORLD, answers="y\n")
    assert_handed_over(r, machine, "app.next")
    assert OLDER in r.asked and VERSION in r.asked
    assert f'VERSION="{OLDER}"' in (app / "scripts/install.sh").read_text()


def test_no_to_the_upgrade_changes_nothing(tmp_path, machine):
    machine.install(OLDER)
    (machine.root / "etc/os-release").write_text(UBUNTU_2404)
    before = machine.files()
    r = run_installer(tmp_path, stubs=WORLD, answers="n\n")
    assert r.code == 0 and machine.files() == before and not r.called("sudo")


@pytest.mark.parametrize("working", ["app", "app.previous", "app.next"])
def test_unfinished_switch_is_put_right_first(tmp_path, machine, working):
    for folder in ("app", "app.previous", "app.next"):
        machine.install(VERSION, folder, broken=folder != working)
    (machine.opt / "upgrade.json").write_text("{}")
    r = run_installer(tmp_path, stubs=WORLD)
    assert_handed_over(r, machine, "app")
    backend = machine.opt / working / "backend"
    recover = r.calls.index(f"recover in {backend} from {r.tty}")
    assert not any("sudo" in c or "import app.main" in c for c in r.calls[:recover])


def test_an_upgrade_that_stopped_while_it_put_the_record_back(tmp_path, machine):
    """The record is in a folder that `recover` replaces, so for a moment it is not there."""
    machine.install(VERSION)
    (machine.opt / "upgrade.json").write_text("{}")
    shutil.rmtree(machine.config)
    with open(machine.root / "etc/passwd", "a") as f:
        f.write("harness-operator:x:990:990::/var/lib/harness-operator:/bin/bash\n")
    r = run_installer(tmp_path, stubs=WORLD)
    assert any(c.startswith("recover in ") for c in r.calls), r


def test_unfinished_switch_with_no_working_python(tmp_path, machine):
    machine.install(VERSION, broken=True)
    (machine.opt / "upgrade.json").write_text("{}")
    r = run_installer(tmp_path, stubs=WORLD)
    assert_handed_over(r, machine, "app")
    assert any(c.startswith("recover in ") for c in r.calls)


def test_failed_recovery_stops(tmp_path, machine):
    machine.install(VERSION)
    (machine.opt / "upgrade.json").write_text("{}")
    (machine.fake / "recover-fails").touch()
    r = run_installer(tmp_path, stubs=WORLD)
    assert r.code == 1 and (machine.opt / "upgrade.json").exists()
    assert not any(c.startswith("install in") for c in r.calls)
