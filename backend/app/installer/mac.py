"""What a Mac does in its own way: launchd in the place of systemd, its own tools, its directory of users and its
way to a disk. The other modules ask HERE and otherwise do as on Linux.

TeamAI runs as a LaunchAgent of the person's desktop session, because the super-operator uses the person's own Claude
Code, whose sign-in may be in their Keychain. So it starts at the login and not before it.

Every program is named by its whole path: macOS lets sudo look through the person's own PATH, where Homebrew may have
others by the same names. Standard library only: an upgrade runs this while the Python environment's files move."""
import ctypes
import errno
import fcntl
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys as python
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from xml.parsers.expat import ExpatError

from .system import Result, StepFailed, System

HERE = python.platform == "darwin"
AGENT = "dev.antoniobruchi.teamai"  # as in scripts/install.sh
LIB = "/private/var/lib"  # where the Operator's folders are: /var is a link
SCRATCH = Path("/private/tmp")  # as app.sandbox.macos has it
APPLICATIONS = Path("/Applications")
HOMEBREW = ("/opt/homebrew/bin", "/usr/local/bin")
ENVIRONMENTS = ("library-envs", "test-scratch")  # in the data folder; the sandbox gets folders in them
PORT = 7440  # as service.py has it
UNLOAD_S, POLL_S = 40.0, 0.2  # launchd gives TeamAI 20 seconds to end
MAY_ASK = ("macOS may now show a window that asks whether your terminal app may administer this computer, or may use "
           "certain files. That is for the Operator's user: click Allow.")
ELSEWHERE = ("The script also closes other ways in for that user: it writes /etc/ssh/sshd_config.d/010-teamai-operator.conf, so "
             "that nobody logs in as it over SSH, and puts its name in /var/at/cron.deny and /var/at/at.deny, so that it starts "
             "nothing at a set time. An uninstall takes these back.")
AFTER_A_NO = ("If macOS did not allow it: open System Settings, Privacy & Security, Full Disk Access, and switch on your "
              "terminal app there. Then quit that app, open it again and run the same command again.")
_PROGRAMS = {"chmod": "/bin/chmod", "chown": "/usr/sbin/chown", "cp": "/bin/cp", "du": "/usr/bin/du", "find": "/usr/bin/find",
             "install": "/usr/bin/install", "launchctl": "/bin/launchctl", "lsof": "/usr/sbin/lsof", "mkdir": "/bin/mkdir",
             "mv": "/bin/mv", "nc": "/usr/bin/nc", "netstat": "/usr/sbin/netstat", "open": "/usr/bin/open", "pkill": "/usr/bin/pkill", "ps": "/bin/ps",
             "rm": "/bin/rm", "rmdir": "/bin/rmdir", "sh": "/bin/sh", "tar": "/usr/bin/tar"}
NETWORK = ("macOS asks you before a program that runs in the background, as TeamAI does, may reach other devices in your "
           "network. It does not ask for what the Terminal app starts. If a window asks about the local network, click "
           "Allow. If there is none, or you clicked something else: open System Settings, Privacy & Security, Local Network, "
           "and switch TeamAI on. It is probably listed by the name of its Python, such as python3.13.")
_LIBC = ctypes.CDLL(None, use_errno=True) if HERE else None  # now: a program that deletes itself cannot load it later
_FULL_SYNC, _SYNC_AND_WAIT = getattr(fcntl, "F_FULLFSYNC", None), 0x01 | 0x02  # SYNC_VOLUME_FULLSYNC, SYNC_VOLUME_WAIT


def program(name: str) -> str:
    """How to call one of the system's programs."""
    return _PROGRAMS[name] if HERE else name


# --- the disk ---

def flush(fd: int) -> None:
    """What was written is on the disk when this returns. On a Mac fsync leaves it in the disk's own memory."""
    if HERE and _FULL_SYNC is not None:
        try:
            fcntl.fcntl(fd, _FULL_SYNC)
            return
        except OSError:  # a disk that does not know it, such as one of the network
            pass
    os.fsync(fd)


def sync_volume(folder: Path) -> None:
    """What `sync -f` does on Linux: all of the folder's file system is on the disk when this returns."""
    if _LIBC.sync_volume_np(os.fsencode(folder), _SYNC_AND_WAIT):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))


def copy_command(source: Path, target: Path, *, share: bool = False) -> list[str]:
    """As `cp -a -T` does it: a folder that is there already gets what is in the source. `share`: files take no space
    of their own until they change, where the disk can do that; only for a target that is not there."""
    inside = source.is_dir() and target.is_dir()
    return [program("cp"), "-ac" if share else "-a", f"{source}/." if inside else str(source), str(target)]


def git() -> str:
    """One that works, as scripts/install.sh finds it. /usr/bin/git opens a dialog until Apple's tools are there, and
    then it can still refuse, such as when an update of Xcode has a new licence."""
    def works(*command: str) -> bool:
        return not subprocess.run(command, capture_output=True, timeout=60).returncode
    if works("/usr/bin/xcode-select", "-p") and works("/usr/bin/git", "--version"):
        return "/usr/bin/git"
    return next((f"{folder}/git" for folder in HOMEBREW
                 if all(os.access(f"{folder}/{name}", os.X_OK) for name in ("git", "git-upload-pack"))), "git")


# --- the Python that the installer brings ---

def python_folder() -> Path:
    """Of the Python that this program's environment was made with. Its name says which version it is."""
    return Path(os.path.realpath(python.base_prefix))


def python_program() -> str:
    return str(python_folder() / f"bin/python{python.version_info[0]}.{python.version_info[1]}")


def delete_other_pythons(root: Path) -> None:
    """Those of earlier versions of TeamAI, once nothing goes back to them."""
    mine = python_folder()
    if mine.parent != Path(os.path.realpath(root / "python")):
        return
    for folder in mine.parent.iterdir():
        if folder != mine:
            shutil.rmtree(folder, ignore_errors=True)


@contextmanager
def without_other_pythons(root: Path) -> Iterator[None]:
    """The Operator's setup makes its environment again only when that finds no Python any more. So those of earlier
    versions are out of the way meanwhile, and gone after it; when it does not succeed they come back."""
    mine, moved = python_folder(), []
    if mine.parent == Path(os.path.realpath(root / "python")):
        for folder in [*mine.parent.iterdir()]:
            if folder != mine and not folder.name.startswith("."):
                aside = folder.with_name(f".{folder.name}.aside")
                shutil.rmtree(aside, ignore_errors=True)
                os.rename(folder, aside)
                moved.append((folder, aside))
    try:
        yield
    except BaseException:
        for folder, aside in moved:
            os.rename(aside, folder)
        raise
    delete_other_pythons(root)


# --- the service ---

def agent_file(home: Path) -> Path:
    return home / f"Library/LaunchAgents/{AGENT}.plist"


def service_log() -> Path:
    return Path.home() / "Library/Logs/TeamAI/teamai.log"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def tell_links(sys: System, data: Path) -> None:
    """The sandbox opens no folder through a link, so TeamAI gets the data folder's real path."""
    real = os.path.realpath(data)
    if real != str(data):
        sys.say(f"Your data folder {data} leads through a link: it really is {real}. The sandbox for the code of your "
                "workflows accepts no links, so TeamAI uses the real folder. If you move it or change the link later, run "
                "the install command again. If it is on another disk, connect that before you log in.")
    for name in ENVIRONMENTS:
        if (Path(real) / name).is_symlink():
            sys.say(f"{real}/{name} is a link to {os.readlink(Path(real) / name)}. The sandbox accepts no links, so code "
                    "nodes that use libraries will not run. To repair it, put a real folder in its place: TeamAI fills it "
                    "again.")


def agent_text(app: Path, data: Path) -> str:
    home, backend = Path.home(), app / "backend"
    return plistlib.dumps({
        "Label": AGENT,
        "ProgramArguments": [f"{backend}/.venv/bin/python", "-m", "app.installer.mac_agent"],
        "WorkingDirectory": str(backend),
        "EnvironmentVariables": {
            "HARNESS_DATA_DIR": os.path.realpath(data),
            "PATH": f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ExitTimeOut": 20,
        "ProcessType": "Interactive",  # otherwise macOS slows it down as background work
        "SoftResourceLimits": {"NumberOfFiles": 4096},  # launchd's own is 256
    }).decode()


def is_our_agent(text: str, app: Path) -> bool:
    try:
        agent = plistlib.loads(text.encode())
        return (agent["WorkingDirectory"] == f"{app}/backend"
                and agent["ProgramArguments"][0] == f"{app}/backend/.venv/bin/python")
    except (plistlib.InvalidFileException, ExpatError, KeyError, IndexError, TypeError, ValueError):
        return False


def job(sys: System) -> tuple[str, str, int, int]:
    """The service as systemd would name it: ActiveState, SubState, the process and the number of restarts."""
    shown = sys.run([program("launchctl"), "print", f"{_domain()}/{AGENT}"])
    if shown.code:
        return "inactive", "dead", 0, 0
    found: dict[str, str] = {}
    for name, value in re.findall(r"^\t([a-z ]+) = (.*)$", shown.out, re.MULTILINE):  # one tab: of the job itself
        found.setdefault(name, value)
    state = found.get("state", "")
    pid, runs = (int(found[key]) if found.get(key, "").isdigit() else 0 for key in ("pid", "runs"))
    if state == "running":
        return "active", "running", pid, max(runs - 1, 0)
    starting = runs == 0 or runs == 1 and pid  # otherwise it ended, and launchd tries again in some seconds
    return "active" if starting else "failed", state or "unknown", pid, max(runs - 1, 0)


def is_loaded(sys: System) -> bool:
    return job(sys)[0] != "inactive"


def load(sys: System, agent: Path, *, restart: bool) -> str:
    """Starts the service. Returns what went wrong, or nothing."""
    active, *_ = job(sys)
    if active == "active" and not restart:
        return ""
    if active != "inactive" and (problem := unload(sys)):
        return problem
    if _is_switched_off(sys):
        sys.run([program("launchctl"), "enable", f"{_domain()}/{AGENT}"])
    done = sys.run([program("launchctl"), "bootstrap", _domain(), str(agent)])
    if not done.code:
        return ""
    return (f"{_said(done)}\nIf you switched TeamAI off in System Settings, under General, Login Items & Extensions, switch "
            "it on there: it is listed as python3 or by the name of who made that.")


def _is_switched_off(sys: System) -> bool:
    switches = sys.run([program("launchctl"), "print-disabled", _domain()])
    return bool(re.search(rf'"{re.escape(AGENT)}" => (disabled|true)', switches.out))


def start_by_hand(sys: System, agent: Path) -> str:
    """The command for a person. launchd refuses to load what is loaded, and what was switched off."""
    if is_loaded(sys):
        return f"launchctl kickstart {_domain()}/{AGENT}"
    enable = f"launchctl enable {_domain()}/{AGENT} && " if _is_switched_off(sys) else ""
    return f"{enable}launchctl bootstrap {_domain()} {shlex.quote(str(agent))}"


def unload(sys: System) -> str:
    """Stops the service until it is loaded again, here or by the next login. launchd answers before it has ended, and
    forgets it a moment before its process and its port are gone."""
    _, _, pid, _ = job(sys)
    if not is_loaded(sys):
        return ""
    had_port = pid in listeners(sys, PORT)
    done = sys.run([program("launchctl"), "bootout", f"{_domain()}/{AGENT}"])
    end = time.monotonic() + UNLOAD_S
    while is_loaded(sys) or pid and sys.run([program("ps"), "-p", str(pid), "-o", "pid="]).out.strip():
        if time.monotonic() >= end:
            return _said(done) if done.code else "it did not end in time"
        time.sleep(POLL_S)
    while had_port and listening_ports(sys, PORT) and time.monotonic() < end:
        time.sleep(POLL_S)  # one that stays taken is told by the next start
    return ""


def _said(done: Result) -> str:
    return done.err.strip() or done.out.strip() or f"error {done.code}"


def listeners(sys: System, port: int) -> set[int]:
    """The processes that listen on the port. -1 is one of another account, which lsof does not show."""
    def mine() -> set[int]:
        shown = sys.run([program("lsof"), "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"])  # an error when there is none
        return {int(line) for line in shown.out.split() if line.isdigit()}
    if found := mine():
        return found
    if not listening_ports(sys, port):
        return set()
    return mine() or {-1}  # again: TeamAI may have opened it between the two looks


def listening_ports(sys: System, *asked: int) -> set[int]:
    """Those of the asked ports that a program of any account listens on. From macOS 27 on, netstat shows connections only
    to root, and says nothing about it: so each port is tried too, at the two addresses of this Mac's own loopback."""
    shown = sys.run([program("netstat"), "-an", "-p", "tcp"])
    if shown.code:
        raise StepFailed(f"Which ports are in use on this Mac could not be read: {_said(shown)}")
    lines = (line.split() for line in shown.out.splitlines())
    ports = (fields[3].rsplit(".", 1)[-1] for fields in lines if len(fields) > 5 and fields[5] == "LISTEN")
    shown_ports = {int(port) for port in ports if port.isdigit()}
    answers = lambda port: any(not sys.run([program("nc"), "-z", "-w", "2", address, str(port)]).code  # noqa: E731
                               for address in ("127.0.0.1", "::1"))
    return {port for port in asked if port in shown_ports or answers(port)}


def folder_of(sys: System, pid: int) -> str:
    """The folder that a process of the person's works in, or nothing."""
    shown = sys.run([program("lsof"), "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
    return next((line[1:] for line in shown.out.splitlines() if line.startswith("n")), "")


def log_tail(lines: int) -> str:
    try:
        return "\n".join(service_log().read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def delete_log() -> None:
    for file in service_log().parent.glob("teamai.log*"):
        file.unlink(missing_ok=True)
    try:
        service_log().parent.rmdir()
    except OSError:
        pass


def clear_scratch(start: str, wait_s: float = 10.0) -> None:
    """The folders of sandboxed runs. The sandbox's own guard deletes them when TeamAI ends; this takes what is left."""
    def left() -> list[Path]:
        return [folder for folder in SCRATCH.glob("*") if folder.name.startswith(start) and not folder.is_symlink()
                and folder.is_dir() and folder.lstat().st_uid == os.getuid()]
    end = time.monotonic() + wait_s
    while left() and time.monotonic() < end:
        time.sleep(POLL_S)
    for folder in left():
        shutil.rmtree(folder, ignore_errors=True)


# --- users ---

def has_record(kind: str, name: str) -> bool:
    """Whether there is that user (Users) or group (Groups). Asked of macOS each time: Python may remember one."""
    return subprocess.run(["/usr/bin/dscl", ".", "-read", f"/{kind}/{name}", "RecordName"], capture_output=True,
                          timeout=60).returncode == 0


def programs_of(sys: System, user: str) -> list[str]:
    """The files of the programs that run as that user, without macOS's own helpers. launchd starts those again at once
    for as long as the user has a session, which ends with the user. They touch none of its files that TeamAI keeps.
    Where the file is counts, and not the name that ps shows, which a program can choose. A program of Apple's in a
    folder named bin, such as Ruby, runs anybody's code."""
    shown = sys.run([program("ps"), "-U", user, "-o", "pid="])  # an error when there is none
    files = [_program_file(int(pid)) for pid in shown.out.split() if pid.isdigit()]
    return [file or "a program that macOS does not name" for file in files if file is not None
            and not (file.startswith(("/System/", "/usr/libexec/", "/usr/sbin/")) and "/bin/" not in file)]


def _program_file(pid: int) -> str | None:
    """The real path. None when the process has ended, nothing when macOS does not say."""
    room = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
    if _LIBC.proc_pidpath(pid, room, len(room)) > 0:
        return os.fsdecode(room.value)
    return None if ctypes.get_errno() == errno.ESRCH else ""


def group_number(name: str) -> int:
    shown = subprocess.run(["/usr/bin/dscl", ".", "-read", f"/Groups/{name}", "PrimaryGroupID"], capture_output=True,
                           text=True, timeout=60)
    found = re.search(r"PrimaryGroupID: (\d+)", shown.stdout)
    return int(found[1]) if found else -1


def mounts() -> list[Path]:
    shown = subprocess.run(["/sbin/mount"], capture_output=True, text=True, errors="surrogateescape", timeout=60)
    return [Path(found[1]) for line in shown.stdout.splitlines() if (found := re.search(r" on (/.*) \([^()]*\)$", line))]


# --- Tailscale ---

def tailscale_app() -> Path | None:
    """The app, from Tailscale's own package or from the App Store. Its program is also its command line."""
    for folder in (APPLICATIONS, Path.home() / "Applications"):
        if (folder / "Tailscale.app/Contents/MacOS/Tailscale").exists():
            return folder / "Tailscale.app"
    return None


def tailscale() -> list[str]:
    """How to call its command line. That of the app needs no sudo, and is told that it is not opened as an app:
    https://tailscale.com/kb/1080/cli"""
    if app := tailscale_app():
        return ["/usr/bin/env", "TAILSCALE_BE_CLI=1", f"{app}/Contents/MacOS/Tailscale"]
    places = [shutil.which("tailscale"), "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale"]
    return [next((place for place in places if place and os.access(place, os.X_OK)), "tailscale")]


def at_the_screen() -> bool:
    """Not over SSH, where a browser would open on a screen that nobody may be looking at."""
    return not os.environ.get("SSH_CONNECTION")
