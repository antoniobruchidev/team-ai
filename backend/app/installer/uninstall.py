"""Removing TeamAI and keeping the person's data, and putting back what an uninstall saved.

Everything that needs root is one list of commands, shown and allowed before the first change. The
Operator's user runs what an AI writes, so what it owns may hold any name and any link: it is read as
that user, never as root, into a tar file that is not unpacked until a new Operator's user does so.

Each part can be repeated, so a run that was cut off is finished by the next. The program deletes its
own folder: everything is loaded before that, and the folder gets another name first, so that whatever
is left of it is never taken for an installed TeamAI."""
import os
import re
import stat
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import phone, service, subscription, upgrade, voice, vpn
from .state import Paths, State
from .subscription import USER
from .system import Declined, StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

ARCHIVE, SETTINGS = "operator-archive", "settings-archive"  # in the data folder
WAIT_S = 10.0  # for the Operator's processes to end
_ANYWHERE = "/"  # a working folder that the Operator's user can enter
_TALKS = (".claude/projects", ".codex/sessions")  # in the Operator's home
_LOGINS = (".credentials.json", ".codex/auth.json", ".codex/*/auth.json", ".claude/auth.json", ".claude/*/auth.json")
_FORGET = "The Operator's repos, files and conversations"

# Run as the Operator's user, with its home and /var/lib/harness. It opens its own files to itself, so
# that all can be read. What it owns among the work folders its group may then change too: there the files
# come back as the person's. It cannot change the person's own files, which is no error.
_PREPARE = """\
if [ -d "$1" ]; then
  cd "$1" || exit 1
  for folder in .claude .claude/projects .codex .codex/sessions; do
    if [ -L "$folder" ]; then echo "$1/$folder is a link" >&2; exit 1; fi
    if [ ! -d "$folder" ]; then mkdir -m 700 "$folder" || exit 1; fi
  done
  chmod -R u+rX .claude/projects .codex/sessions
fi
if [ -d "$2" ]; then chmod -R u+rX "$2"; chmod -R g+u "$2/operator"; fi 2>/dev/null
exit 0"""


@dataclass
class _Plan:
    """What there is to remove, from looking only."""
    delete: bool = False  # the data too
    operator: bool = False  # the installer made its user
    user: bool = False  # which is still there
    folders: list[Path] = field(default_factory=list)  # the Operator's
    serve: bool | None = False  # None: Tailscale does not say
    command: bool = False
    data: list[tuple[Path, str]] = field(default_factory=list)  # what is kept, and what it holds
    commands: dict[str, list[str]] = field(default_factory=dict)


def _system(path: str) -> Path:
    return service.SYSTEM_ROOT / path.lstrip("/")


def _home() -> Path:
    return _system(subscription.HOME)


def _harness() -> Path:
    return _system(subscription.REPOS).parent


def _sudoers() -> Path:
    return _system("/etc/sudoers.d/harness-operator")


def _listed(file: str, name: str) -> bool:
    """Whether the computer has that user (passwd) or group (group)."""
    lines = _system(f"/etc/{file}").read_text(encoding="utf-8", errors="replace").splitlines()
    return any(line.startswith(f"{name}:") for line in lines)


def problem_with(path: Path) -> str:
    """Why this folder is not deleted, or nothing."""
    home = Path(os.path.realpath(Path.home()))
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 3:
        return f"{path} is not a folder that TeamAI uses"
    if path.is_symlink():
        return f"{path} is a link to {os.readlink(path)}"
    real = Path(os.path.realpath(path))
    if real == home or real in home.parents:
        return f"{path} holds your home folder"
    if path.exists() and not path.is_dir():
        return f"{path} is not a folder"
    return ""


# --- uninstalling ---

def uninstall(ctx: "Ctx") -> None:
    sys, paths = ctx.sys, ctx.paths
    plan = _look(ctx)
    _show(ctx, plan)
    if not sys.yes("Remove TeamAI from this computer?", default=False):
        sys.say("Nothing was changed.")
        return
    plan.delete = _ask_to_delete(sys, plan)
    if not service.agree_to_stop(sys, paths):
        raise StepFailed("Nothing was changed. Run it again when that work is over.")
    plan.commands = _commands(ctx, plan)
    last = [plan.commands[name] for name in ("serve", "command", "root") if name in plan.commands]
    first = [command for command in plan.commands.values() if command not in last]
    sys.approve(_reasons(plan), [*first, *service.removal_commands(ctx.state), *last])
    if "measure" in plan.commands:
        _check_space(sys, paths, plan)
    sys.log_may_fail = True
    try:
        _remove(ctx, plan)
    except (StepFailed, OSError, KeyboardInterrupt) as error:
        problem = "Stopped." if isinstance(error, KeyboardInterrupt) else error
        again = "teamai uninstall" if paths.app.exists() and paths.command.exists() else _by_hand(paths, plan)
        raise StepFailed(f"{problem}\nTeamAI is not completely removed. To go on, run:\n  {again}") from error


def _look(ctx: "Ctx") -> _Plan:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    folders = [folder for folder in (_home(), _harness()) if os.path.lexists(folder)]
    plan = _Plan(operator=bool(state.agents) or state.setup_pending)
    for folder in [paths.root, *(folders if plan.operator else [])]:
        if problem := problem_with(folder):
            raise StepFailed(f"{problem}, so it is not deleted. Nothing was changed.")
    if paths.root.exists() and paths.root.stat().st_uid != os.getuid():
        raise StepFailed(f"{paths.root} is not yours. Nothing was changed.")
    if plan.operator:
        plan.user, plan.folders = _listed("passwd", USER), folders
        if odd := [name for name in _harness_holds() if not re.fullmatch(r"[\w.][\w.-]*", name)]:
            raise StepFailed(f"{_harness()} holds {odd[0]!r}, which TeamAI did not make. Nothing was changed.")
    if state.serve_port is not None:
        try:
            plan.serve = vpn.still_ours(sys, state.serve_port)
        except Declined:
            plan.serve = None
    plan.command = (not paths.command.is_symlink() and paths.command.is_file()
                    and f"{paths.app}/backend" in paths.command.read_text(encoding="utf-8", errors="replace"))
    plan.data = _data(paths)
    return plan


def _harness_holds() -> list[str]:
    return sorted(os.listdir(_harness())) if _harness().is_dir() else []


def _data(paths: Paths) -> list[tuple[Path, str]]:
    """All that is kept unless the person types `delete`: only what TeamAI and its installer made."""
    found = [(paths.data, "your workflows, runs, files and saved settings"),
             *((paths.data / name.name, "in the same folder: settings and keys of an earlier TeamAI")
               for name in sorted(paths.data.glob(f"{SETTINGS}*"))),
             (paths.data / ARCHIVE, "in the same folder: earlier copies of the Operator's files"),
             (paths.config, "tokens, keys and passwords"), (paths.tickets, "the Operator's tickets")]
    for path in (paths.data, paths.config, paths.tickets):
        name = re.compile(re.escape(f".{path.name}.teamai-") + upgrade.BACKUP_NAME.pattern)
        beside = Path(os.path.realpath(path)).parent
        if beside.is_dir():
            found += [(folder, "what an upgrade that was undone had put aside")
                      for folder in sorted(beside.iterdir()) if name.fullmatch(folder.name)]
    if paths.backups.is_dir():
        found += [(folder, "a backup from an upgrade, with tokens and keys")
                  for folder in sorted(paths.backups.iterdir())
                  if upgrade.BACKUP_NAME.fullmatch(folder.name.removesuffix(".settings"))]
    found.append((paths.log, "the installer's log"))
    return [(path, what) for path, what in found if os.path.lexists(path)]


def _show(ctx: "Ctx", plan: _Plan) -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    goes = [f"TeamAI's service, {paths.unit}", f"the program, {paths.root}"]
    if plan.command:
        goes.append(f"the command, {paths.command}")
    if plan.operator:
        goes += [f"the Operator's user and group, {USER}, with its Claude and Codex sign-ins",
                 f"its folders, {_home()} and {_harness()}", f"its sudo rule, {_sudoers()}"]
    goes += [f"a permission for the sandbox, {file}" for file in service.added_files(state)]
    if plan.serve:
        goes.append(f"TeamAI's address in your Tailscale network, on port {state.serve_port}")
    lines = ["This removes:", *(f"  {what}" for what in goes)]
    if plan.user:
        lines.append(f"{_FORGET} are first copied into {paths.data / ARCHIVE}, without the sign-ins.")
    lines += ["", "This stays, and an install later uses it again. It holds passwords, keys and tokens:",
              *(f"  {path} ({_amount(path)}): {what}" for path, what in plan.data),
              "", "This is left alone: Tailscale, Claude Code, Codex, transcribe with its model and settings, uv, and "
              "the system's packages."]
    if service.starts_at_boot():
        lines.append("Your account's services go on starting with the computer, because other programs may need that. "
                     f"To turn it off, run: sudo loginctl disable-linger {service.account()}")
    if not plan.operator and _listed("passwd", USER):
        lines.append(f"The user {USER} was not made by this installer, so it stays.")
    if _listed("passwd", "harness-containers"):
        lines.append("The user harness-containers was not made by this installer, so it stays.")
    if state.serve_port is not None and not plan.serve:
        lines.append(_serve_by_hand(state.serve_port) if plan.serve is None else
                     f"What Tailscale serves on port {state.serve_port} is not TeamAI alone, so it stays.")
    sys.say("\n".join(lines))


def _serve_by_hand(port: int) -> str:
    return (f"Tailscale may still serve TeamAI's address on port {port}. To see it, run: tailscale serve status\n"
            f"To remove it, run: {' '.join(vpn.off_command(port))}")


def _ask_to_delete(sys: System, plan: _Plan) -> bool:
    question = "Your data stays. To delete all that was listed as staying too, for good"
    if plan.user:
        question += f", and {_FORGET[0].lower()}{_FORGET[1:]} without a copy"
    return sys.ask(f"{question}, type delete. To keep it, press Enter:") == "delete"


def _amount(path: Path) -> str:
    size = 0
    waiting = [path]
    while waiting:
        here = waiting.pop()
        try:
            info = here.lstat()
            size += info.st_blocks * 512
            if stat.S_ISDIR(info.st_mode):
                waiting += here.iterdir()
        except OSError:
            continue
    for unit, name in ((1e9, "GB"), (1e6, "MB")):
        if size >= unit:
            return f"{size / unit:.1f} {name}"
    return f"{size / 1e3:.1f} KB"


# --- the commands ---

def _as_operator(*argv: str) -> list[str]:
    return ["sudo", "-u", USER, "-H", *argv]


def _commands(ctx: "Ctx", plan: _Plan) -> dict[str, list[str]]:
    """In the order in which they run, but for the first look at the size. Those for the sandbox are
    service.py's."""
    paths, home, harness = ctx.paths, str(_home()), str(_harness())
    commands = {}
    if plan.user:
        if _system("/usr/bin/crontab").exists():
            commands["timers"] = ["sudo", "crontab", "-u", USER, "-r"]
        commands["stop"] = ["sudo", "pkill", "-KILL", "-u", USER]
        if plan.folders and not plan.delete:
            talks = [str(_home() / name) for name in _TALKS] if _home() in plan.folders else []
            holds = _harness_holds()
            commands["measure"] = _as_operator("du", "--summarize", "--total", "--block-size=1", "--",
                                               *([harness] if holds else []), *talks)
            commands["prepare"] = _as_operator("sh", "-c", _PREPARE, "sh", home, harness)
            commands["archive"] = _as_operator(
                "tar", "--create", "--file=-", *(f"--exclude={name}" for name in _LOGINS),
                *(["--directory", harness, *holds] if holds else []),
                *(["--directory", home, *_TALKS] if talks else []))
        if not plan.delete:
            commands["own"] = ["sudo", "find", *_kept_folders(paths, plan), "-xdev", "(", "-user", USER, "-o", "-group",
                               USER, ")", "-exec", "chown", "-h", "--", f"{os.getuid()}:{os.getgid()}", "{}", "+"]
    if plan.operator:
        commands["rule"] = ["sudo", "rm", "-f", "--", str(_sudoers())]
        if plan.user:
            commands["user"] = ["sudo", "userdel", USER]
        if _listed("group", USER):
            commands["group"] = ["sudo", "groupdel", USER]
        if plan.folders:
            commands["folders"] = ["sudo", "rm", "-rf", "--one-file-system", "--", *map(str, plan.folders)]
    if plan.serve:
        commands["serve"] = vpn.off_command(ctx.state.serve_port)
    if plan.command:
        commands["command"] = ["sudo", "rm", "-f", "--", str(paths.command)]
    commands["root"] = ["sudo", "rmdir", "--", str(paths.root)]
    return commands


def _kept_folders(paths: Paths, plan: _Plan) -> list[str]:
    """Where they really are, each once: what is in the data and in the backups counts with those."""
    inside = (paths.data, paths.backups)
    kept = [path for path, _ in plan.data if path.is_dir() and path != paths.data and path.parent not in inside]
    backups = [paths.backups] if paths.backups.is_dir() else []
    return [os.path.realpath(path) for path in [paths.data, *kept, *backups]]


def _reasons(plan: _Plan) -> str:
    does = []
    if plan.user:
        does.append("stop what the Operator's user still runs")
        if not plan.delete:
            does += ["measure and copy its files, as that user and not as root, into a file of yours",
                     "make what it owns in your folders yours"]
    if plan.operator:
        does.append("remove its sudo rule, user, group and folders")
    does.append("remove what else was listed. The program's own folder is emptied without them")
    return ("These commands need administrator rights. Nothing has been changed yet, and a no changes nothing. In "
            f"this order, they {', '.join(does)}:")


def _run(sys: System, plan: _Plan, name: str, problem: str) -> None:
    """If it is part of the plan."""
    if name in plan.commands:
        done = sys.run_approved(plan.commands[name], timeout=None, cwd=_ANYWHERE)
        if done.code:
            raise StepFailed(f"{problem}: {_why(done)}")


def _why(done) -> str:
    return "\n".join(done.err.strip().splitlines()[:3]) or f"error {done.code}"


# --- removing ---

def _remove(ctx: "Ctx", plan: _Plan) -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    sys.say("Stopping TeamAI.")
    service.remove(sys, paths)
    state.finished = False
    state.save()
    if not plan.delete:
        _private(paths.data)
        _save_settings(ctx)
    if plan.operator:
        _remove_operator(ctx, plan)
    service.take_permissions_back(sys, state)
    by_hand = _stop_serving(ctx, plan)
    if plan.delete:
        by_hand += _delete_data(ctx, plan)
    _remove_program(ctx, plan)
    if plan.delete:
        _delete_last(ctx, plan, by_hand)
    else:
        kept = "\n".join(f"  {path}" for path, _ in _data(paths))
        sys.say("\n".join([
            "TeamAI is removed. Your data is still here, with passwords, keys and tokens in it:", kept, *by_hand,
            *([f"The Operator's files are in the tar files in {paths.data / ARCHIVE}. To look into one: tar -tf <file>"]
              if unrestored(paths) else []),
            "To use it all again, install TeamAI with the same command as before; it asks you to sign the Operator in "
            f"again:\n  {service.COMMAND}"]))


def _save_settings(ctx: "Ctx") -> None:
    from . import merge  # it needs PyYAML, so an upgrade must not load it; the program is still whole here
    paths = ctx.paths
    if not (paths.app / ".env").exists():
        return
    folder, partial = paths.data / SETTINGS, paths.data / f"{SETTINGS}.partial"
    upgrade.delete(partial)
    merge.save_settings(ctx.sys, paths.app, partial)
    upgrade.sync(ctx.sys, partial)
    if folder.exists():
        os.rename(folder, _free_name(paths.data, f"{SETTINGS}.earlier-", ""))
    os.rename(partial, folder)
    upgrade.sync_folder(paths.data)


def _private(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)


def _free_name(folder: Path, start: str, end: str) -> Path:
    while os.path.lexists(path := folder / f"{start}{time.strftime('%Y%m%d-%H%M%S')}{end}"):
        time.sleep(0.2)
    return path


def _remove_operator(ctx: "Ctx", plan: _Plan) -> None:
    sys, state = ctx.sys, ctx.state
    if plan.user:
        _end_processes(sys, plan)
        if "archive" in plan.commands:
            _archive(ctx, plan)
        if "own" in plan.commands and sys.run_approved(plan.commands["own"], timeout=None, cwd=_ANYWHERE).code:
            sys.say("Not every file in your folders could be checked. Some may still belong to "
                    f"{USER}, which goes now.")
    sys.say("Removing the Operator's user.")
    _run(sys, plan, "rule", "The Operator's sudo rule could not be removed")
    _run(sys, plan, "user", "The Operator's user could not be removed")
    if _listed("group", USER):  # userdel may have taken it along
        _run(sys, plan, "group", "The Operator's group could not be removed")
    _run(sys, plan, "folders", "The Operator's folders could not be removed")
    state.agents, state.setup_pending, state.owner_reads_home, state.claude_copied = [], False, False, ""
    state.save()


def _end_processes(sys: System, plan: _Plan) -> None:
    if "timers" in plan.commands:
        sys.run_approved(plan.commands["timers"], cwd=_ANYWHERE)  # without any it is an error, which is fine
    end = time.monotonic() + WAIT_S
    while (done := sys.run_approved(plan.commands["stop"], cwd=_ANYWHERE)).code == 0:  # it found some
        if time.monotonic() >= end:
            raise StepFailed(f"Programs of the user {USER} do not end. To see them, run: ps -u {USER}")
        time.sleep(0.2)
    if done.code != 1:
        raise StepFailed(f"The programs of the user {USER} could not be stopped: {_why(done)}")


# --- the archive ---

def _check_space(sys: System, paths: Paths, plan: _Plan) -> None:
    done = sys.run_approved(plan.commands["measure"], timeout=None, cwd=_ANYWHERE)
    total = re.search(r"^(\d+)\ttotal$", done.out, re.MULTILINE)  # it complains about folders that are not there
    if not total:
        raise StepFailed(f"The size of the Operator's files could not be read: {_why(done)}. Nothing was changed.")
    needed, place = int(total[1]) * 11 // 10 + upgrade.MARGIN, paths.data
    while not place.exists():
        place = place.parent
    if (available := upgrade.free(place)) < needed:
        raise StepFailed(f"The copy of the Operator's files needs {upgrade.gigabytes(needed)} GB free on the disk that "
                         f"holds {place}, and there are {upgrade.gigabytes(available)}. Make some space and try again. "
                         "Nothing was changed.")


def _archive(ctx: "Ctx", plan: _Plan) -> None:
    """The file has its name, without .partial, when all of it is on the disk."""
    sys, folder = ctx.sys, ctx.paths.data / ARCHIVE
    if folder.is_symlink():
        raise StepFailed(f"{folder} is a link, so the Operator's files are not copied there.")
    sys.say(f"Copying the Operator's repos, files and conversations into {folder}.")
    _private(folder)
    for cut_short in folder.glob("*.tar.partial"):
        cut_short.unlink()
    _open_to_operator()
    _run(sys, plan, "prepare", "The Operator's files could not be read, so they are not deleted")
    archive = _free_name(folder, "", ".tar")
    partial = archive.with_name(f"{archive.name}.partial")
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            done = sys.run_approved(plan.commands["archive"], timeout=None, cwd=_ANYWHERE, write_to=file)
            os.fsync(file.fileno())
        problem = _why(done) if done.code else _incomplete(partial, plan)
        if problem:
            raise StepFailed(f"The Operator's files could not be copied, so they are not deleted: {problem}")
        os.rename(partial, archive)
        upgrade.sync_folder(folder)
    finally:
        partial.unlink(missing_ok=True)


def _open_to_operator() -> None:
    """Lets the Operator's user, which makes the copy, read what is the person's in its folders. They are
    closed to everyone else, and about to be deleted."""
    group = _group_number()
    for here, folders, files in os.walk(_harness()):
        for name in [*folders, *files]:
            path = Path(here, name)
            info = path.lstat()
            if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                continue
            needed = 0o5 if stat.S_ISDIR(info.st_mode) else 0o4
            needed <<= 3 if info.st_gid == group else 0
            if info.st_mode & needed != needed:
                path.chmod(stat.S_IMODE(info.st_mode) | needed)


def _group_number() -> int:
    for line in _system("/etc/group").read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(f"{USER}:"):
            return int(line.split(":")[2])
    return -1


def _incomplete(archive: Path, plan: _Plan) -> str:
    """What is wrong with it, read from its first to its last entry, or nothing."""
    wanted = {*(_harness_holds() if _harness() in plan.folders else []), *(_TALKS if _home() in plan.folders else [])}
    try:
        with tarfile.open(archive, "r:") as tar:
            for member in tar:
                wanted.discard(member.name)
                parts = member.name.split("/")
                if parts[-1] == ".credentials.json" or parts[-1] == "auth.json" and {".codex", ".claude"} & set(parts):
                    return "a sign-in is among them"
    except (tarfile.TarError, OSError, ValueError) as error:
        return f"the copy cannot be read: {error}"
    return f"{sorted(wanted)[0]} is missing from the copy" if wanted else ""


# --- the rest ---

def _stop_serving(ctx: "Ctx", plan: _Plan) -> list[str]:
    """Returns what is left to the person."""
    port = ctx.state.serve_port
    failed = "serve" in plan.commands and ctx.sys.run_approved(plan.commands["serve"]).code
    ctx.state.serve_port = None
    ctx.state.save()
    return [_serve_by_hand(port)] if failed or plan.serve is None else []


def _delete_data(ctx: "Ctx", plan: _Plan) -> list[str]:
    """All but the record's folder and the log, which are needed to the end. Returns what is left."""
    sys, paths, left = ctx.sys, ctx.paths, []
    if ctx.state.voice == "local":
        if not voice.revoke_token(sys):
            left.append("transcribe may still have a token for TeamAI. To remove it, run: "
                        "transcribe token revoke teamai")
        ctx.state.voice = ""
        ctx.state.save()
    sys.say("Deleting your data.")
    for path, _ in plan.data:
        if path not in (paths.config, paths.log):
            left += _delete(path)
    for folder in (paths.backups, paths.tickets.parent):
        _delete_if_empty(folder)
    return left


def _delete(folder: Path) -> list[str]:
    problem = problem_with(folder)
    if not problem and folder.exists():
        try:
            upgrade.delete(folder)
        except OSError as error:
            problem = f"{folder} could not be deleted: {error}"
    return [f"{problem}. It was left there."] if problem else []


def _delete_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass  # it is not there, or holds something else


def _by_hand(paths: Paths, plan: _Plan) -> str:
    more = f"\n  rm -rf -- {paths.config} {paths.log.parent}" if plan.delete else ""
    return f"sudo rm -rf -- {paths.root} {paths.command}{more}"


def _remove_program(ctx: "Ctx", plan: _Plan) -> None:
    """Nothing may be imported from here on."""
    sys, paths = ctx.sys, ctx.paths
    sys.say("Removing the program. If this is cut off and the command `teamai` is gone, finish with:\n"
            f"  {_by_hand(paths, plan)}")
    phone.delete_left_pages()
    ctx.state = State(ctx.state.path, unknown=ctx.state.unknown)  # what it recorded is no longer there
    ctx.state.save()
    os.chdir("/")
    upgrade.delete(paths.previous)
    if paths.app.exists():
        os.rename(paths.app, paths.previous)
        upgrade.sync_folder(paths.root)
    _run(sys, plan, "command", f"{paths.command} could not be removed")
    for folder in (paths.previous, paths.next, paths.root / "download"):
        upgrade.delete(folder)
    if others := sorted(paths.root.iterdir()) if paths.root.exists() else []:
        sys.say("This is not TeamAI's, so it was left there: " + ", ".join(map(str, others)))
    elif paths.root.exists():
        _run(sys, plan, "root", f"{paths.root} could not be removed")


def _delete_last(ctx: "Ctx", plan: _Plan, left: list[str]) -> None:
    sys, paths = ctx.sys, ctx.paths
    left += _delete(paths.config)
    paths.log.unlink(missing_ok=True)
    _delete_if_empty(paths.log.parent)
    sys.show("\n".join(["TeamAI and its data are removed.", *left]))  # say would begin a new log


# --- coming back ---

def settings_are_back(paths: Paths) -> bool:
    return not (paths.data / SETTINGS).is_dir()


def restore_settings(ctx: "Ctx") -> None:
    """Before the first start. An .env that is there already is in use, and newer."""
    if settings_are_back(ctx.paths):
        return
    from . import merge
    folder = ctx.paths.data / SETTINGS
    if not (ctx.paths.app / ".env").exists():
        ctx.sys.say(f"Putting back the settings of the TeamAI that you had here, from {folder}.")
        merge.restore_settings(ctx.sys, folder, ctx.paths.app)
    os.rename(folder, _free_name(ctx.paths.data, f"{SETTINGS}.restored-", ""))


def unrestored(paths: Paths) -> list[Path]:
    """The newest first. One that was put back ends in .restored."""
    return sorted((file for file in (paths.data / ARCHIVE).glob("*.tar") if file.is_file()), reverse=True)


def restore_operator(ctx: "Ctx") -> None:
    """Gives a new Operator's user what the earlier one had. A file that is there already stays, so the
    newest archive goes first. What cannot be put back is told: the Operator works without it."""
    sys, paths = ctx.sys, ctx.paths
    for archive in unrestored(paths):
        later = (f"They stay in {archive}, and are offered again when you run `teamai setup` and choose the "
                 "subscription.")
        try:
            commands = _restore_commands(ctx, archive)
        except (tarfile.TarError, OSError, ValueError) as error:
            sys.say(f"The Operator's earlier files in {archive} cannot be read, so they stay there: {error}")
            continue
        try:
            sys.approve(f"{_FORGET} from before are in {archive}. These commands give them back. They run as the "
                        "Operator's user, and for the work folders, which are yours, as you with its group:", commands)
            for command in commands:
                with open(archive, "rb") as file:
                    done = sys.run_approved(command, timeout=None, cwd=_ANYWHERE, read_from=file)
                if done.code:
                    raise StepFailed(_why(done))
        except (Declined, StepFailed) as problem:
            why = "" if isinstance(problem, Declined) else f": {problem}"
            sys.say(f"The Operator's earlier files were not all put back{why}\n{later}")
            return
        os.rename(archive, archive.with_name(f"{archive.name}.restored"))
        sys.say("The Operator has its earlier repos, files and conversations again. It has to sign in again, because "
                "its sign-ins were not kept.")


def _restore_commands(ctx: "Ctx", archive: Path) -> list[list[str]]:
    """Only for what is in it: tar fails when a name is not."""
    with tarfile.open(archive, "r:") as tar:
        names = {"/".join(member.name.split("/")[:2]) for member in tar}
    tops = {name.split("/")[0] for name in names}
    unpack = ["tar", "--extract", "--file=-", "--same-permissions", "--skip-old-files", "--directory"]
    commands = []
    if "repos" in tops:
        commands.append(_as_operator(*unpack, str(_harness()), "repos"))
    if talks := [name for name in _TALKS if name in names]:
        commands.append(_as_operator(*unpack, str(_home()), *talks))
    if "operator" in tops:  # through root, because the person's own sudo rule may not allow -g
        commands.append(["sudo", "sudo", "-u", service.account(), "-g", USER, *unpack, str(_harness()), "operator"])
    if _TALKS[0] in talks and ctx.state.owner_reads_home:
        commands.append(_as_operator("chmod", "-R", "g+rX", "--", str(_home() / _TALKS[0])))
    return commands
