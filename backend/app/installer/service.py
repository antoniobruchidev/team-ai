"""TeamAI on this computer: its private files, the permissions its sandbox needs, the systemd user
service, and talking to it once it runs.

Standard library only, plus app.hostprep: an upgrade runs this while the Python environment's files
move."""
import http.client
import json
import os
import pwd
import re
import secrets
import shlex
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.hostprep import APPARMOR_BLOCK, DELEGATE_BLOCK, opens_profile

from . import mac
from .state import RECORD, Paths, State, env_get, write_private
from .system import Result, SaysWhatNext, StepFailed, System

COMMAND = "curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash"
GUIDE = "https://github.com/antoniobruchidev/team-ai/blob/main/docs/guide/setup-and-run.md"
PROBLEMS = "https://github.com/antoniobruchidev/team-ai/issues"
PORT = 7440
SCRATCH = "teamai-sbx-"  # how the names of the sandbox's folders begin: app.config's sandbox_unit_prefix
SANDBOX = "sandbox"  # in state.skipped: the person went on without a sandbox that fully works
# The tests point these elsewhere.
BASE = f"http://127.0.0.1:{PORT}"
SYSTEM_ROOT = Path("/")
START_TIMEOUT_S = 300.0
STILL_STARTING_S = 30.0
POLL_S = 2.0  # each look at the service adds lines to the log

PORT_TAKEN = (f"Port {PORT}, which TeamAI uses, is taken by another program or another TeamAI. Stop it "
              "first. To see which one it is, run: "
              + (f"sudo lsof -nP -iTCP:{PORT} -sTCP:LISTEN" if mac.HERE else f"sudo ss -ltnp 'sport = :{PORT}'"))
HOW_TO_LOOK = f"tail -n 50 {shlex.quote(str(mac.service_log()))}" if mac.HERE else "journalctl --user -u teamai"
RUNS = ("It runs in the background and starts when you log in to this Mac, not before. While the Mac sleeps, TeamAI "
        "rests too." if mac.HERE else "It runs in the background and starts with the computer.")

DELEGATION = "[Service]\nDelegate=cpu cpuset io memory pids\n"  # as DELEGATE_BLOCK writes it
SANDBOXED = {"teamai-bwrap": "/usr/bin/bwrap", "teamai-pasta": "/usr/bin/pasta"}  # profile: program
_TOKEN_FILES = ("owner_token", "remote_token", "super/token", "operators/*", "boxes/*/*")


def installed_version(paths: Paths, program: Path | None = None) -> str:
    """The version of the program in paths.app, or in the folder `program`."""
    file = (program or paths.app) / "backend/pyproject.toml"
    try:
        return tomllib.loads(file.read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, ValueError, KeyError) as error:
        raise StepFailed(f"TeamAI's version cannot be read from {file}: {error}") from error


# --- its files ---

def prepare_files(paths: Paths) -> None:
    """The data folder and .env, closed to other users. What is there already is kept."""
    _private_folder(paths.data)
    settings = paths.app / ".env"
    if settings.exists():
        settings.chmod(0o600)
    else:
        write_private(settings, (paths.app / ".env.example").read_text(encoding="utf-8"))
    examples = paths.app / "workflows"
    examples.chmod(examples.stat().st_mode & 0o770)


def files_ready(paths: Paths) -> bool:
    settings, examples = paths.app / ".env", paths.app / "workflows"
    return (not other_copies(paths) and paths.data.is_dir() and not paths.data.stat().st_mode & 0o077
            and settings.is_file() and not settings.stat().st_mode & 0o077
            and not examples.stat().st_mode & 0o007)


def other_copies(paths: Paths) -> list[str]:
    """Settings that name other copies of the Operator's programs, or another sudo. TeamAI refuses to start the Operator
    with them. On a Mac those would start in the person's desktop
    session, where they could act as the person, so the installer takes them out."""
    names = ("HARNESS_OPERATOR_CLAUDE", "HARNESS_OPERATOR_CODEX", "HARNESS_OPERATOR_OPENCODE",
             "HARNESS_OPERATOR_SUDO") if mac.HERE else ()
    return [name for name in names if env_get(paths.app / ".env", name) is not None]


def _private_folder(folder: Path) -> None:
    if not folder.parent.is_dir():
        _private_folder(folder.parent)
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)


# --- the computer ---

def prepare_host(sys: System, paths: Paths, state: State) -> None:
    """Lets the sandbox work and the service run without a login. Asks only for what is missing. A Mac needs neither."""
    if mac.HERE:
        return
    if not _sandbox_allowed():
        _allow_sandbox(sys, state)
    if not starts_at_boot():
        done = sys.sudo("This lets TeamAI start with the computer, before you log in.",
                        ["loginctl", "enable-linger", account()])
        _check(done, "TeamAI could not be allowed to start with the computer")


def host_ready() -> bool:
    return mac.HERE or _sandbox_allowed() and starts_at_boot()


def starts_at_boot() -> bool:
    """Whether the person's services run without a login."""
    return not mac.HERE and _lingering().exists()


def _allow_sandbox(sys: System, state: State) -> None:
    added = {name: _profile(name) for name in SANDBOXED if not _profile(name).exists()}
    new_delegation = not _delegation().exists()
    script = _root_script()
    sys.say("TeamAI runs the code of your workflows in a sandbox, closed off from your files. For that, "
            f"this computer has to allow a few things. The script that sets them, run as root:\n\n{script}")
    # Written down before it runs, so that an uninstall removes them whatever stops this.
    state.added_profiles += [name for name in added if name not in state.added_profiles]
    state.added_delegation = state.added_delegation or new_delegation
    state.save()
    try:
        done = sys.sudo("This command runs the script above.", ["bash", "-s"], input=script)
    finally:
        state.added_profiles = [name for name in state.added_profiles if _profile(name).exists()]
        state.added_delegation = state.added_delegation and _delegation().exists()
        state.save()
    _check(done, "The sandbox could not be allowed")


def _root_script() -> str:
    system, version = _distribution()
    # The delegation goes last: its file then says that the rest worked.
    blocks = [APPARMOR_BLOCK, DELEGATE_BLOCK] if _restricts_namespaces() else [DELEGATE_BLOCK]
    return "\n".join(["set -euo pipefail\n"
                      f"ID={shlex.quote(system)}\nVERSION_ID={shlex.quote(version)}\n", *blocks])


def _sandbox_allowed() -> bool:
    if _read(_delegation()) != DELEGATION:
        return False
    if not _restricts_namespaces():
        return True
    bwrap, pasta = ((_profile(name).exists(), _has_other_profile(name)) for name in SANDBOXED)
    # Two profiles for one program conflict; for bwrap the script then takes ours out.
    return bwrap[0] != bwrap[1] and any(pasta)


def _has_other_profile(name: str) -> bool:
    opening = opens_profile(SANDBOXED[name])
    others = (file for file in _profile(name).parent.glob("*") if file.is_file() and file.name != name)
    return any(opening.search(line) for file in others for line in (_read(file) or "").split("\n"))


def _restricts_namespaces() -> bool:
    system, version = _distribution()
    number = re.match(r"(\d+)\.(\d+)", version)
    return system == "ubuntu" and bool(number) and (int(number[1]), int(number[2])) >= (24, 4)


def _distribution() -> tuple[str, str]:
    """ID and VERSION_ID of /etc/os-release."""
    values = {}
    for line in (_read(SYSTEM_ROOT / "etc/os-release") or "").splitlines():
        key, _, value = line.partition("=")
        values[key] = value.strip().strip("\"'")
    return values.get("ID", ""), values.get("VERSION_ID", "")


def _profile(name: str) -> Path:
    return SYSTEM_ROOT / "etc/apparmor.d" / name


def _delegation() -> Path:
    return SYSTEM_ROOT / "etc/systemd/system/user@.service.d/teamai-delegate.conf"


def _lingering() -> Path:
    return SYSTEM_ROOT / "var/lib/systemd/linger" / account()


def account() -> str:
    return pwd.getpwuid(os.getuid()).pw_name


def added_files(state: State) -> list[Path]:
    """What the installer added for the sandbox, by its record, and is still there as it was made."""
    files = [_profile(name) for name in SANDBOXED if name in state.added_profiles]
    if state.added_delegation and _read(_delegation()) == DELEGATION:
        files.append(_delegation())
    return [file for file in files if file.is_file() and not file.is_symlink()]


def removal_commands(state: State) -> list[list[str]]:
    """These take the sandbox's permissions back."""
    commands = []
    for file in added_files(state):
        unload = ["sudo", "apparmor_parser", "-R", str(file)]
        remove = ["sudo", "rm", "-f", "--", str(file)]
        commands += [remove, ["sudo", "systemctl", "daemon-reload"]] if file == _delegation() else [unload, remove]
    return commands


def take_permissions_back(sys: System, state: State) -> None:
    """After a yes to removal_commands. A profile that is not loaded cannot be unloaded, which is no error."""
    for command in removal_commands(state):
        done = sys.run_approved(command)
        if done.code and command[1] == "rm":
            _check(done, f"{command[-1]} could not be removed")
    state.added_profiles, state.added_delegation = [], False
    state.save()


# --- the service ---

def unit_text(paths: Paths) -> str:
    if mac.HERE:
        return mac.agent_text(paths.app, paths.data)
    try:
        data = f"%h/{paths.data.relative_to(Path.home())}"
    except ValueError:
        data = str(paths.data)
    backend = paths.app / "backend"
    return f"""\
[Unit]
Description=TeamAI
After=network-online.target

[Service]
WorkingDirectory={backend}
Environment=HARNESS_DATA_DIR={data}
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart={backend}/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port {PORT}
Restart=on-failure
TimeoutStopSec=20

[Install]
WantedBy=default.target
"""


def _is_our_unit(text: str, paths: Paths) -> bool:
    """Whether an installer of ours wrote it, this release's or an earlier one's. As in scripts/install.sh."""
    if mac.HERE:
        return mac.is_our_agent(text, paths.app)
    lines, backend = text.splitlines(), paths.app / "backend"
    return (f"WorkingDirectory={backend}" in lines
            and any(line.startswith(f"ExecStart={backend}/.venv/bin/python ") for line in lines))


def _is_torn(paths: Paths) -> bool:
    """Whether the unit is only the beginning of ours, or empty. Earlier builds did not write it in one step, so
    a cut could leave that. Without our record nothing says that it is ours. As in scripts/install.sh."""
    if mac.HERE or paths.unit.is_symlink() or not paths.unit.is_file() or not (paths.config / RECORD).exists():
        return False
    text, whole = (_read(paths.unit) or "").rstrip("\0"), unit_text(paths)
    return text != whole and whole.startswith(text)


def is_anothers(paths: Paths) -> bool:
    """Whether the person, or another program, put a unit in the place of ours. It is never changed or stopped."""
    return os.path.lexists(paths.unit) and not _is_our_unit(_read(paths.unit) or "", paths) and not _is_torn(paths)


def _refuse_another_unit(paths: Paths) -> None:
    if is_anothers(paths):
        raise StepFailed(f"This installer did not write {paths.unit}, so it leaves that file and its service alone: "
                         "TeamAI was neither started nor stopped. If nothing needs that file any more, remove it. To "
                         "keep it, move it to another folder.")


def _write_unit(paths: Paths) -> None:
    """In one step: a cut leaves the old one or this one."""
    if mac.HERE:
        _check_agents_folder(paths.unit.parent)
    write_private(paths.unit, unit_text(paths))


def _check_agents_folder(folder: Path) -> None:
    """Some programs leave ~/Library/LaunchAgents to root. The same command again would stop here again."""
    if not folder.is_dir() or os.access(folder, os.W_OK | os.X_OK):
        return
    place = shlex.quote(str(folder))
    anothers = folder.stat().st_uid != os.getuid()
    repair = f"sudo chown {shlex.quote(account())} {place}" if anothers else f"chmod u+rwx {place}"
    raise SaysWhatNext(f"TeamAI cannot be set to start when you log in, because your account may not write to {folder}"
                       + (", which belongs to another user of this Mac" if anothers else "")
                       + f". To repair that, run:\n  {repair}\nThen go on with:\n  {COMMAND}")


def _mend_unit(sys: System, paths: Paths) -> None:
    """For a stop: systemd takes an empty unit for one that was switched off."""
    if _is_torn(paths):
        _write_unit(paths)
        sys.run(["systemctl", "--user", "daemon-reload"])


@dataclass(frozen=True)
class _Service:
    active: str  # systemd's ActiveState; mac.job gives a Mac's the same names
    sub: str  # its SubState
    pid: int  # the main process, 0 without one
    restarts: int


def start(sys: System, paths: Paths, *, keep_unit: bool = False) -> None:
    """Returns once the service that this starts answers, also to the owner. The installer's record
    must be saved before. With keep_unit a unit that is there stays: it is that of another version,
    which this starts. One that the installer did not write is never overwritten."""
    _refuse_another_unit(paths)
    unit = _read(paths.unit)
    new_unit = unit is None or unit != unit_text(paths) and not keep_unit or _is_torn(paths)
    if port_is_taken(sys):
        # It would be restarted for ever. launchd goes on also with one that failed.
        if _service(sys).active not in (("inactive",) if mac.HERE else ("inactive", "failed")):
            _stop_quietly(sys)
        raise StepFailed(PORT_TAKEN)
    restart = (new_unit or State.load(paths).version != installed_version(paths)
               or _sandbox_was_broken(sys, paths))
    _make_owner_token(paths)
    hide_tokens(sys, paths)
    if new_unit:
        _write_unit(paths)
    sys.say("Starting TeamAI in the background. The first start can take a few minutes.")
    if mac.HERE:
        mac.tell_links(sys, paths.data)
        if problem := mac.load(sys, paths.unit, restart=restart):
            raise StepFailed(f"TeamAI's service could not be started: {problem}")
    else:
        for command in (["daemon-reload"], ["enable", "teamai"], ["restart" if restart else "start", "teamai"]):
            _check(sys.run(["systemctl", "--user", *command]), "TeamAI's service could not be started")
    try:
        _wait_for_service(sys, paths)
    except StepFailed:
        _stop_quietly(sys)  # each restart by systemd would repeat what TeamAI does when it starts
        raise
    owner_api(paths, "GET", "/api/sandbox")


def why_not_working(sys: System, paths: Paths) -> str:
    """Of the service as systemd has it, which this neither starts nor stops. Nothing when it works."""
    try:
        if _service(sys).active != "active":
            return "It is not running."
        _wait_for_service(sys, paths)
        owner_api(paths, "GET", "/api/sandbox")
    except StepFailed as error:
        return str(error)
    return ""


def not_running(sys: System, paths: Paths) -> str:
    """What to tell a person when it does not answer, with a command that works as things are."""
    if not mac.HERE:
        return "TeamAI is not running. To start it, run: systemctl --user start teamai"
    if not paths.unit.exists():
        return f"TeamAI is not running, and what starts it is not there: {paths.unit}\nTo repair it, run: {COMMAND}"
    state = _service(sys).active
    start = mac.start_by_hand(sys, paths.unit)
    if state == "inactive":
        return f"TeamAI is not running. To start it, run: {start}"
    if state == "active":
        return f"TeamAI is still starting, or does not answer. Try again in a minute. To see what it does, run: {HOW_TO_LOOK}"
    return (f"TeamAI keeps failing: macOS has started it, and it ended again. To see why, run: {HOW_TO_LOOK}\n"
            f"Once that is repaired, start it with: {start}")


def unit_is_current(paths: Paths) -> bool:
    return _read(paths.unit) == unit_text(paths)


def _wait_for_service(sys: System, paths: Paths) -> None:
    """Until our service answers. TeamAI opens the port at the end of its start."""
    began = noted = time.monotonic()
    first = _service(sys)
    while True:
        now = _service(sys)
        if now.active != "active" or now.restarts > first.restarts:
            taken = f"\n{PORT_TAKEN}" if port_is_taken(sys) else ""
            raise StepFailed(f"TeamAI stopped while it started. The end of its log:\n{_journal(sys, paths)}{taken}")
        if port_is_taken(sys):
            raise StepFailed(PORT_TAKEN)
        if is_running(sys):
            return
        moment = time.monotonic()
        if moment - began >= START_TIMEOUT_S:
            raise StepFailed(f"TeamAI did not start in time. The end of its log:\n{_journal(sys, paths)}")
        if moment - noted >= STILL_STARTING_S:
            sys.say("TeamAI is still starting.")
            noted = moment
        time.sleep(POLL_S)


def is_running(sys: System) -> bool:
    """Whether our service, and no other TeamAI, is what answers on the port."""
    service = _service(sys)
    return (service.active, service.sub) == ("active", "running") and service.pid in _listeners(sys) \
        and wait_healthy(0)


def port_is_taken(sys: System) -> bool:
    """Whether a program that is not our service listens on the port."""
    listeners = _listeners(sys)
    return bool(listeners) and _service(sys).pid not in listeners


def _service(sys: System) -> _Service:
    if mac.HERE:
        return _Service(*mac.job(sys))
    shown = sys.run(["systemctl", "--user", "show", "teamai", "-p", "ActiveState,SubState,MainPID,NRestarts"])
    _check(shown, "The state of TeamAI's service could not be read")
    values = dict(line.split("=", 1) for line in shown.out.splitlines() if "=" in line)
    return _Service(values.get("ActiveState", ""), values.get("SubState", ""),
                    int(values.get("MainPID") or 0), int(values.get("NRestarts") or 0))


def _listeners(sys: System) -> set[int]:
    """The processes that listen on the port. -1 is one of another account, whose number is not shown."""
    if mac.HERE:
        return mac.listeners(sys, PORT)
    shown = sys.run(["ss", "-ltnpH", f"sport = :{PORT}"])
    _check(shown, f"What uses port {PORT} could not be read")
    found: set[int] = set()
    for line in shown.out.splitlines():
        if line.strip():
            found |= {int(pid) for pid in re.findall(r"\bpid=(\d+)", line)} or {-1}
    return found


def _stop_quietly(sys: System) -> None:
    """Without an error when it cannot: for a stop on the way to another error."""
    if mac.HERE:
        mac.unload(sys)
    else:
        sys.run(["systemctl", "--user", "stop", "teamai"])


def _stop(sys: System) -> None:
    if not mac.HERE:
        _check(sys.run(["systemctl", "--user", "stop", "teamai"]), "TeamAI could not be stopped")
    elif problem := mac.unload(sys):
        raise StepFailed(f"TeamAI could not be stopped: {problem}")


def restart_if_needed(sys: System, paths: Paths, state: State) -> bool:
    """Makes TeamAI read .env again, and returns whether it has. A step sets state.restart_needed and
    saves it before it changes .env, so that this happens on the next run when something stops the step,
    or when the person puts it off because of live work. Their no holds until sys.put_off is taken back."""
    if not state.restart_needed:
        return True
    _refuse_another_unit(paths)
    if sys.put_off:
        return False
    if not agree_to_stop(sys, paths):
        sys.say("TeamAI goes on with its old settings. To restart it with the new ones later, run: teamai setup")
        return False
    stop(sys, paths)
    start(sys, paths)
    state.restart_needed = False
    state.save()
    return True


def agree_to_stop(sys: System, paths: Paths) -> bool:
    """Whether TeamAI may be stopped. Asks only when that would end a run or an Operator."""
    if is_anothers(paths) and not _runs_our_program(sys, paths) or not is_running(sys):
        return True  # there is nothing that this would stop
    agreed = _ask_to_stop(sys, paths)
    sys.put_off = not agreed
    return agreed


def _ask_to_stop(sys: System, paths: Paths) -> bool:
    try:
        live = [str(flow["name"]) for flow in owner_api(paths, "GET", "/api/workflows")
                if flow["run"] or flow["operator"]]
    except (StepFailed, KeyError, TypeError):
        sys.say("TeamAI has to stop for a moment. It did not say whether runs or Operators are at work, and they "
                "would be stopped too.")
        return sys.yes("Stop it now?", default=False)
    if not live:
        return True
    sys.say("TeamAI has to stop for a moment, and these workflows have a run or an Operator at work, which will be "
            "stopped:\n" + "\n".join(f"  {name}" for name in live))
    return sys.yes("Stop them now?", default=False)


def stop(sys: System, paths: Paths) -> None:
    _refuse_another_unit(paths)
    _mend_unit(sys, paths)
    if paths.unit.exists():
        _stop(sys)


def remove(sys: System, paths: Paths) -> str:
    """Stops the service for good. Returns what was left there, if the unit is not ours any more."""
    if is_anothers(paths):
        if _runs_our_program(sys, paths):  # what the old unit started, and it goes on until a stop
            _stop(sys)
        if not mac.HERE:
            sys.run(["systemctl", "--user", "reset-failed", "teamai-*"])
        return f"This installer did not write {paths.unit}, so it was left there, and its service was not changed."
    if mac.HERE:
        _stop(sys)
        paths.unit.unlink(missing_ok=True)
        mac.delete_log()
        mac.clear_scratch(SCRATCH)
        return ""
    _mend_unit(sys, paths)
    if paths.unit.exists():
        _check(sys.run(["systemctl", "--user", "disable", "--now", "teamai"]), "TeamAI's service could not be stopped")
        paths.unit.unlink()
        sys.run(["systemctl", "--user", "daemon-reload"])
        # Also the runs of the sandbox: one that failed stays loaded until this. Without any it is an error.
        sys.run(["systemctl", "--user", "reset-failed", "teamai*"])
    return ""


def _runs_our_program(sys: System, paths: Paths) -> bool:
    """Whatever its file says now."""
    if mac.HERE:
        folder = mac.folder_of(sys, _service(sys).pid)
        return bool(folder) and Path(folder).is_relative_to(os.path.realpath(paths.app))
    try:
        folder = os.readlink(SYSTEM_ROOT / "proc" / str(_service(sys).pid) / "cwd")
    except OSError:
        return False
    return Path(folder).is_relative_to(paths.app)


def wait_healthy(timeout_s: float = 90) -> bool:
    """Whether a TeamAI answers within that time, asked at least once. is_running says if it is ours."""
    end = time.monotonic() + timeout_s
    while True:
        try:
            if _request(urllib.request.Request(f"{BASE}/healthz"), timeout=5) == {"ok": True}:
                return True
        except (OSError, http.client.HTTPException, ValueError):
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(POLL_S)


def is_current(sys: System, paths: Paths, state: State) -> bool:
    """Whether the installed version runs, from this unit and with the current .env, and with a sandbox
    that works or that the person chose to go on without."""
    if state.restart_needed or state.version != installed_version(paths) or not unit_is_current(paths):
        return False
    try:
        return is_running(sys) and (SANDBOX in state.skipped or not sandbox_problem(paths))
    except StepFailed:
        return False


def _journal(sys: System, paths: Paths) -> str:
    hide_tokens(sys, paths)  # a start makes new ones
    if mac.HERE:
        shown = mac.log_tail(20)
    else:
        shown = sys.run(["journalctl", "--user", "-u", "teamai", "-n", "20", "--no-pager", "-o", "cat"]).out
    text = "\n".join(shown.splitlines()[-20:]) or "(it is empty)"
    return sys.mask(re.sub(r"((?:token|pair|unlock)=)[^\s&\"']+", r"\1***", text))


# --- the sandbox ---

def check_sandbox(sys: System, paths: Paths, state: State) -> None:
    """Asks whether to go on when workflows cannot run code here."""
    problem = sandbox_problem(paths)
    state.skipped = [item for item in state.skipped if item != SANDBOX]
    if not problem:
        return
    sys.say(f"TeamAI runs, but its sandbox does not fully work: {problem}")
    if not sys.yes("Go on without it?", default=False):
        raise StepFailed("The installer stopped, so that you can repair the sandbox first. Restart the computer: that "
                         f"is often enough. If it is not, {GUIDE} explains the reason above, under Sandbox.")
    state.skipped.append(SANDBOX)


def sandbox_problem(paths: Paths) -> str:
    """What does not work and why, or nothing. TeamAI looks only when it starts."""
    status = owner_api(paths, "GET", "/api/sandbox")
    if not status["available"]:
        return f"code nodes will not run ({status['reason']})."
    if not status["network"]:
        return ("code nodes that use the network will not run, and the libraries of code nodes cannot be installed "
                f"({status['network_reason']}).")
    return ""


def _sandbox_was_broken(sys: System, paths: Paths) -> bool:
    try:
        return is_running(sys) and bool(sandbox_problem(paths))
    except StepFailed:
        return False


# --- talking to TeamAI ---

def owner_api(paths: Paths, method: str, path: str, body: dict | None = None) -> Any:
    """Asks TeamAI as its owner. The token is in no error."""
    token = (_read(paths.config / "owner_token") or "").strip()
    if not token:
        raise StepFailed("TeamAI has no owner token yet: it has not been started.")
    data = None if body is None else json.dumps(body).encode()
    try:
        request = urllib.request.Request(f"{BASE}{path}", data=data, method=method, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        return _request(request, timeout=30)
    except urllib.error.HTTPError as error:
        problem = f"TeamAI refused {method} {path} (error {error.code})."
    except (OSError, http.client.HTTPException):
        problem = "TeamAI does not answer."
    except ValueError:  # a token that cannot be sent, which the error quotes, or an answer that is not JSON
        problem = f"TeamAI could not be asked for {method} {path}, or its answer could not be read."
    raise StepFailed(problem)


def hide_tokens(sys: System, paths: Paths) -> None:
    """Keeps TeamAI's tokens out of the log. Call it before a command whose output may hold one."""
    for pattern in _TOKEN_FILES:
        for file in paths.config.glob(pattern):
            sys.hide(_read(file) or "")


def _make_owner_token(paths: Paths) -> None:
    """TeamAI makes it at the first sign-in; the installer needs it before that."""
    file = paths.config / "owner_token"
    if not (_read(file) or "").strip():
        write_private(file, secrets.token_hex(32))
        write_private(paths.config / "browser-sessions.json", "[]")  # a new token: nothing to replace at the first start


def _request(request: urllib.request.Request, timeout: float) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never a proxy
    with opener.open(request, timeout=timeout) as response:
        text = response.read()
    return json.loads(text) if text else None


# --- the teamai command ---

def command_text(paths: Paths) -> str:
    """When an uninstall was cut off while it deleted the program, this runs what that left to finish it."""
    rest = paths.root / "finish-uninstall"
    repair = f"TeamAI does not work. To repair it, run: {COMMAND}"
    return f"""\
#!/bin/sh
if [ ! -e {paths.app} ] && [ ! -e {paths.journal} ] && [ -f {rest} ]; then exec /bin/sh {rest} "$@"; fi
cd {paths.app}/backend && .venv/bin/python -c 'import app.installer.cli' ||
  {{ echo '{repair}' >&2; exit 1; }}
exec .venv/bin/python -m app.installer "$@"
"""


def install_command(sys: System, paths: Paths) -> None:
    text, source = command_text(paths), paths.app / "teamai-command"
    sys.say(f"The command `teamai` opens, checks and changes TeamAI. It is this small file, {paths.command}:"
            f"\n\n{text}")
    if paths.command.exists():
        sys.say(f"It takes the place of the {paths.command} that is there now.")
    install = ["install", "-D", "-o", "root", "-g", "root"]
    if mac.HERE:
        install = [mac.program("install"), "-o", "root", "-g", "wheel"]
        if not paths.command.parent.is_dir():  # as on a new Mac
            _check(sys.sudo(f"The folder {paths.command.parent}, where macOS looks for commands, is not there yet. This "
                            "makes it.", [*install, "-m", "755", "-d", str(paths.command.parent)]),
                   "The folder for the command could not be made")
    try:
        source.write_text(text, encoding="utf-8")
        done = sys.sudo("This puts it there.", [*install, "-m", "755", str(source), str(paths.command)])
    finally:
        source.unlink(missing_ok=True)
    _check(done, "The command could not be installed")


def command_ready(paths: Paths) -> bool:
    return _read(paths.command) == command_text(paths)


# --- helpers ---

def _check(result: Result, problem: str) -> None:
    if result.code:
        why = (result.err.strip() or result.out.strip() or f"error {result.code}")
        raise StepFailed(f"{problem}: {why}")


def _read(path: Path) -> str | None:
    """The text of a file, or None when there is none to read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
