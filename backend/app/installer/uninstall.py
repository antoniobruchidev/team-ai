"""Removing TeamAI and keeping the person's data, and putting back what an uninstall saved.

Everything that needs root is one list of commands, shown and allowed before the first change. The
Operator's user runs what an AI writes, so what it owns may hold any name and any link: it is read as
that user, never as root, into a tar file that only unpack.py unpacks, for a new Operator's user.

Each part can be repeated, so a run that was cut off is finished by the next. The program deletes its
own folder: everything is loaded before that, and the folder gets another name first, so that whatever
is left of it is never taken for an installed TeamAI."""
import json
import os
import re
import stat
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import phone, service, subscription, upgrade, voice, vpn
from .state import Paths, State
from .subscription import USER
from .system import Declined, StepFailed, System
from .unpack import entries

if TYPE_CHECKING:
    from .cli import Ctx

ARCHIVE, SETTINGS = "operator-archive", "settings-archive"  # in the data folder
WAIT_S = 10.0  # for the Operator's processes to end
_ANYWHERE = "/"  # a working folder that the Operator's user can enter
_TALKS = (".claude/projects", ".codex/sessions")  # in the Operator's home
# Codex keeps its sign-in in one place, Claude Code's may be anywhere in its folder. For tar and find.
_LOGINS = (".codex/auth.json", ".claude/.credentials.json", ".claude/*/.credentials.json")
MOUNTS = Path("/proc/self/mountinfo")
_UNPACK = str(Path(__file__).with_name("unpack.py"))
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
    disks: list[Path] = field(default_factory=list)  # those of them that are mounted on their own
    unsaved: str = ""  # the folders are there, but no user that could copy them: why there is no copy
    leaving: bool = False  # only the program is left to remove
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
    return any(line.startswith(f"{name}:") for line in _lines(file))


def _lines(file: str) -> list[str]:
    return _system(f"/etc/{file}").read_text(encoding="utf-8", errors="replace").splitlines()


def _mounts() -> list[Path]:
    """Where something is mounted. The file writes odd characters as octal numbers."""
    lines = MOUNTS.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    return [Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split(" ")[4])) for line in lines]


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
        if paths.app.exists() and paths.command.exists():
            again = "teamai uninstall"
        elif plan.leaving:
            again = _by_hand(paths, plan)
        else:  # what is there may be needed still
            again = f"{service.COMMAND}\nand then:\n  teamai uninstall"
        raise StepFailed(f"{problem}\nTeamAI is not completely removed. To go on, run:\n  {again}") from error


def _look(ctx: "Ctx") -> _Plan:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    plan = _Plan(operator=bool(state.agents) or state.setup_pending)
    if problem := problem_with(paths.root):
        raise StepFailed(f"{problem}, so it is not deleted. Nothing was changed.")
    if paths.root.exists() and paths.root.stat().st_uid != os.getuid():
        raise StepFailed(f"{paths.root} is not yours. Nothing was changed.")
    if plan.operator:
        _look_at_folders(plan, paths, state)
    if state.serve_port is not None:
        try:
            plan.serve = vpn.still_ours(sys, state.serve_port)
        except Declined:
            plan.serve = None
    plan.command = (not paths.command.is_symlink() and paths.command.is_file()
                    and f"{paths.app}/backend" in paths.command.read_text(encoding="utf-8", errors="replace"))
    plan.data = _data(paths)
    return plan


def _look_at_folders(plan: _Plan, paths: Paths, state: State) -> None:
    """Of the Operator. For the uninstall, and for an install that finds what one left."""
    plan.user = _listed("passwd", USER)
    plan.folders = folders = [folder for folder in (_home(), _harness()) if os.path.lexists(folder)]
    for folder in folders:
        if problem := problem_with(folder):
            raise StepFailed(f"{problem}, so it is not deleted. Nothing was changed.")
    if odd := [name for name in _harness_holds() if not re.fullmatch(r"[\w.][\w.-]*", name)]:
        raise StepFailed(f"{_harness()} holds {odd[0]!r}, which TeamAI did not make. Nothing was changed.")
    plan.disks = [place for place in _mounts() if any(place.is_relative_to(folder) for folder in folders)]
    ours = (_home(), _harness(), *(_harness() / name for name in ("repos", "operator")))
    if other := [place for place in plan.disks if place not in ours]:
        raise StepFailed(f"Something is mounted at {other[0]}, among the Operator's files, which would be deleted. "
                         "Unmount it and try again. Nothing was changed.")
    if not plan.user and _folders_hold_something():
        plan.unsaved = _why_unsaved(plan, paths, state)


def _why_unsaved(plan: _Plan, paths: Paths, state: State) -> str:
    """Nothing when this uninstall made a copy that is complete."""
    if not (copies := _files(paths, state.archived)):
        return "there is no copy of its files on record"
    problem = _incomplete(copies[-1], plan) if copies[-1].exists() else "it is not there"
    return f"there is no copy of its files that can be used ({copies[-1]}: {problem})" if problem else ""


def _harness_holds() -> list[str]:
    return sorted({*os.listdir(_harness())} - {"lost+found"}) if _harness().is_dir() else []


def _folders_hold_something() -> bool:
    """More than the empty folders that disks leave, or the setup makes."""
    for folder in (_home(), _harness(), _harness() / "repos", _harness() / "operator"):
        usual = {"lost+found", *(("repos", "operator") if folder == _harness() else ())}
        try:
            if {*os.listdir(folder)} - usual:
                return True
        except FileNotFoundError:
            continue
        except (PermissionError, NotADirectoryError):
            return True
    return False


def _files(paths: Paths, names: list[str]) -> list[Path]:
    """Of archives on record."""
    return [paths.data / ARCHIVE / name for name in names if re.fullmatch(r"[\d-]+\.tar", name)]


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
                 f"its sudo rule, {_sudoers()}"]
        if not plan.unsaved:
            goes.append(f"its folders, {_home()} and {_harness()}")
    goes += [f"a permission for the sandbox, {file}" for file in service.added_files(state)]
    if plan.serve:
        goes.append(f"TeamAI's address in your Tailscale network, on port {state.serve_port}")
    lines = ["This removes:", *(f"  {what}" for what in goes)]
    if plan.user:
        lines.append(f"{_FORGET} are first copied into {paths.data / ARCHIVE}, without the sign-ins.")
    if plan.unsaved:
        lines.append(_not_copied(plan))
    lines += [f"{place} is a disk of its own, so it is emptied and stays." for place in plan.disks if not plan.unsaved]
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


def _not_copied(plan: _Plan) -> str:
    return (f"The user {USER} is gone already, and {plan.unsaved}. So its folders stay: "
            f"{' and '.join(map(str, plan.folders))}. They become yours. Move them away before you install TeamAI "
            "again.")


def _serve_by_hand(port: int) -> str:
    return (f"Tailscale may still serve TeamAI's address on port {port}. To see it, run: tailscale serve status\n"
            f"To remove it, run: {' '.join(vpn.off_command(port))}")


def _ask_to_delete(sys: System, plan: _Plan) -> bool:
    question = "Your data stays. To delete all that was listed as staying too, for good"
    if plan.user or plan.unsaved:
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
        talks = [str(_home() / name) for name in _TALKS] if _home() in plan.folders else []
        holds = _harness_holds() if _harness() in plan.folders else []
        if (talks or holds) and not plan.delete:
            commands["measure"] = _as_operator("du", "--summarize", "--total", "--count-links", "--block-size=1", "--",
                                               *([harness] if holds else []), *talks)
            # A disk has a folder that only root can read.
            closed = [place / "lost+found" for place in plan.disks if (place / "lost+found").exists()]
            commands["prepare"] = _as_operator("sh", "-c", _PREPARE, "sh", home, harness)
            places = " -o ".join(f"-path */{name}" for name in _LOGINS).split(" ")
            commands["logins"] = _as_operator(
                "find", *(f"{harness}/{name}" for name in holds), *talks,
                *(word for place in closed for word in ("-path", str(place), "-prune", "-o")),
                "(", *places, ")", "-print0")
            # Each hard link as a file: so every repo is whole without the others.
            commands["archive"] = _as_operator(
                "tar", "--create", "--file=-", "--hard-dereference", *(f"--exclude={name}" for name in _LOGINS),
                *(["--anchored"] if closed else []),
                *(f"--exclude={place.relative_to(_harness())}" for place in closed if place.is_relative_to(harness)),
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
        commands |= _folder_commands(plan)
    if plan.serve:
        commands["serve"] = vpn.off_command(ctx.state.serve_port)
    if plan.command:
        commands["command"] = ["sudo", "rm", "-f", "--", str(paths.command)]
    commands["root"] = ["sudo", "rmdir", "--", str(paths.root)]
    return commands


def _folder_commands(plan: _Plan) -> dict[str, list[str]]:
    """A disk cannot be removed, so what it holds is. find goes through no link either."""
    commands, stay = {}, plan.folders
    if plan.delete or not plan.unsaved:
        stay = [folder for folder in plan.folders if any(disk.is_relative_to(folder) for disk in plan.disks)]
        if whole := [str(folder) for folder in plan.folders if folder not in stay]:
            commands["folders"] = ["sudo", "rm", "-rf", "--one-file-system", "--", *whole]
        for place in sorted({*stay, *plan.disks}, reverse=True):
            below = [disk for disk in plan.disks if disk != place and disk.is_relative_to(place)]
            commands[f"empty {place}"] = ["sudo", "find", str(place), "-xdev", "-mindepth", "1",
                                          *(word for disk in below for word in ("!", "-path", str(disk))), "-delete"]
    if stay:  # a later user could get the numbers of the one that goes
        commands["adopt"] = ["sudo", "find", *map(str, [*stay, *(d for d in plan.disks if d not in stay)]), "-xdev",
                             "(", "-nouser", "-o", "-nogroup", ")", "-execdir", "chown", "-h", "--",
                             f"{os.getuid()}:{os.getgid()}", "{}", "+"]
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
    by_hand += _left_folders(plan)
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


def _left_folders(plan: _Plan) -> list[str]:
    if plan.unsaved and not plan.delete:
        return [_not_copied(plan)]
    return [f"{place} is a disk of its own. It was emptied and is still there." for place in plan.disks]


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
    state.setup_pending = True  # whoever goes on with this Operator has to set it up again
    state.save()
    sys.say("Removing the Operator's user.")
    _run(sys, plan, "rule", "The Operator's sudo rule could not be removed")
    _run(sys, plan, "user", "The Operator's user could not be removed")
    if _listed("group", USER):  # userdel may have taken it along
        _run(sys, plan, "group", "The Operator's group could not be removed")
    _delete_folders(sys, plan)
    state.agents, state.setup_pending, state.owner_reads_home, state.claude_copied = [], False, False, ""
    state.archived = []
    state.save()


def _delete_folders(sys: System, plan: _Plan) -> None:
    for name in plan.commands:
        if name == "folders" or name.startswith("empty "):
            _run(sys, plan, name, "The Operator's folders could not be removed")
    if "adopt" in plan.commands and sys.run_approved(plan.commands["adopt"], timeout=None, cwd=_ANYWHERE).code:
        sys.say("Not every file that stays in the Operator's folders could be made yours.")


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
    """The file has its name, without .partial, when all of it is on the disk. It is on record before, so
    that it is known as this uninstall's whenever that stops: a name without a file is no copy."""
    sys, state, folder = ctx.sys, ctx.state, ctx.paths.data / ARCHIVE
    if folder.is_symlink():
        raise StepFailed(f"{folder} is a link, so the Operator's files are not copied there.")
    sys.say(f"Copying the Operator's repos, files and conversations into {folder}.")
    _private(folder)
    for cut_short in folder.glob("*.tar.partial"):
        cut_short.unlink()
    _open_to_operator()
    _run(sys, plan, "prepare", "The Operator's files could not be read, so they are not deleted")
    _name_logins(sys, plan)
    archive = _free_name(folder, "", ".tar")
    while archive.name in [*state.archived, *state.to_restore] or list(folder.glob(f"{archive.name}.*")):
        time.sleep(0.2)  # a name is of one archive for good, also once that is gone or has a longer name
        archive = _free_name(folder, "", ".tar")
    partial = archive.with_name(f"{archive.name}.partial")
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            done = sys.run_approved(plan.commands["archive"], timeout=None, cwd=_ANYWHERE, write_to=file)
            os.fsync(file.fileno())
        problem = _why(done) if done.code else _incomplete(partial, plan)
        if problem:
            raise StepFailed(f"The Operator's files could not be copied, so they are not deleted: {problem}")
        state.archived.append(archive.name)
        state.to_restore.append(archive.name)
        state.save()
        os.rename(partial, archive)
        upgrade.sync_folder(folder)
    finally:
        partial.unlink(missing_ok=True)
    _supersede(ctx.paths, state, state.archived[:-1])


def _supersede(paths: Paths, state: State, names: list[str]) -> None:
    """The same Operator worked on after these copies, so they are never put back. They are kept."""
    if not names:
        return
    for archive in _files(paths, names):
        if archive.exists():
            os.rename(archive, archive.with_name(f"{archive.name}.superseded"))
    state.archived = [name for name in state.archived if name not in names]
    state.to_restore = [name for name in state.to_restore if name not in names]
    state.save()


def given_up(paths: Paths, state: State) -> None:
    """For whatever goes on with TeamAI where an uninstall stopped, with the Operator's user that is still
    there. `archived` is about that user, because it is emptied before a new one is made."""
    if state.archived and _listed("passwd", USER):
        _supersede(paths, state, state.archived)


def clear_leftovers(sys: System, paths: Paths, state: State) -> None:
    """Before a new Operator's user is made: deletes what an uninstall that was cut off left of the earlier
    one, whose files are in the archive. Otherwise a repo that is half deleted would pass for a whole one, and
    the new user would get the old sign-ins, or folders that it cannot enter."""
    if _listed("passwd", USER):
        return
    plan, group = _Plan(operator=True), _listed("group", USER)
    problems = [problem] if group and (problem := _others_group(state)) else []
    if left := _folders_hold_something():
        _look_at_folders(plan, paths, state)
        folders = " and ".join(map(str, plan.folders))
        if plan.unsaved:
            problems.insert(0, f"The user {USER} does not exist, but files of an earlier one are in {folders}, and "
                            f"{plan.unsaved}. So they are not deleted, and the Operator is not set up on top of them. "
                            "Look at what you need there, and move them away or delete them.")
    if problems:
        raise StepFailed("\n".join([*problems, "Then try again. Nothing was deleted."]))
    why = []
    if left:
        why.append(f"An uninstall was cut off before it had deleted all of {folders}. The Operator's repos, files and "
                   f"conversations are in {_files(paths, state.archived)[-1]}, and can be put back from there "
                   "afterwards. The rest goes, with the old sign-ins, so that the Operator starts clean.")
    if group:  # userdel leaves it, because the person is in it; useradd would then fail
        why.append(f"The group {USER} is left from an uninstall, and the Operator's user cannot be made while it is "
                   "there.")
        plan.commands["group"] = ["sudo", "groupdel", USER]
    if left:
        plan.commands |= _folder_commands(plan)
    if plan.commands:
        sys.approve(" ".join([*why, "This removes it:"]), list(plan.commands.values()))
        _run(sys, plan, "group", "The Operator's group could not be removed")
        _delete_folders(sys, plan)
    if state.archived:
        state.archived = []
        state.save()


def _others_group(state: State) -> str:
    """Why the group is not ours to remove, or nothing."""
    entry = next(line for line in _lines("group") if line.startswith(f"{USER}:")).split(":")
    others = {name for name in entry[3].split(",") if name} - {service.account()}
    others |= {line.split(":")[0] for line in _lines("passwd") if line.split(":")[3:4] == [entry[2]]}
    if others:
        why = f"{', '.join(sorted(others))} is in it"
    elif not state.archived and not state.to_restore:
        why = "no uninstall is on record that left it"
    else:
        return ""
    return (f"The group {USER} exists without its user, and {why}. So it is not removed, and the Operator's user "
            f"cannot be made while it is there. If nothing needs it, remove it with: sudo groupdel {USER}")


def _name_logins(sys: System, plan: _Plan) -> None:
    done = sys.run_approved(plan.commands["logins"], timeout=None, cwd=_ANYWHERE)
    if done.code:
        raise StepFailed(f"The Operator's files could not all be read, so they are not deleted: {_why(done)}")
    if names := [_printable(name) for name in done.out.split("\0") if name]:
        sys.say("\n  ".join(["These are sign-ins, so they are not in the copy and go with the Operator's user:",
                             *names]))


def _printable(name: str) -> str:
    return name if name.isprintable() else ascii(name)


def _is_login(name: str) -> bool:
    *folders, last = name.split("/")
    return last == "auth.json" and folders[-1:] == [".codex"] or last == ".credentials.json" and ".claude" in folders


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
    for line in _lines("group"):
        if line.startswith(f"{USER}:"):
            return int(line.split(":")[2])
    return -1


def _all_entries(archive: Path) -> Iterator[tarfile.TarInfo]:
    """tarfile stops at a header that it cannot read as if the archive ended there. Its end is two empty blocks."""
    with open(archive, "rb") as file, tarfile.open(fileobj=file, mode="r:") as tar:
        yield from entries(tar)
        file.seek(tar.offset)
        if file.read(1024) != bytes(1024):
            raise tarfile.ReadError("it is damaged or cut short")


def _incomplete(archive: Path, plan: _Plan) -> str:
    """What is wrong with it, read from its first to its last entry, or nothing."""
    wanted = {*(_harness_holds() if _harness() in plan.folders else []), *(_TALKS if _home() in plan.folders else [])}
    try:
        for member in _all_entries(archive):
            wanted.discard(member.name)
            if _is_login(member.name):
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
    settings = (paths.app / ".env", paths.data / SETTINGS / ".env")
    if ctx.state.voice == "local" or any(map(voice.has_token_here, settings)):
        if not voice.revoke_token(sys):
            left.append("transcribe may still have a token for TeamAI. To remove it, run: "
                        "transcribe token revoke teamai")
        ctx.state.voice = ""
    ctx.state.to_restore = []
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
    sys, paths, plan.leaving = ctx.sys, ctx.paths, True
    sys.say("Removing the program. If this is cut off and the command `teamai` is gone, finish with:\n"
            f"  {_by_hand(paths, plan)}")
    phone.delete_left_pages()
    # What it recorded is no longer there, but for the archives.
    ctx.state = State(ctx.state.path, to_restore=ctx.state.to_restore, unknown=ctx.state.unknown)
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
    """Gives a new Operator's user what the earlier one had. A repo, a work folder or a conversation that is
    there already stays as it is, so the newest archive goes first. What cannot be put back is told: the
    Operator works without it."""
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    waiting = unrestored(paths)
    for file in _files(paths, state.to_restore):
        if file not in waiting and not list(file.parent.glob(f"{file.name}.*")):  # nor under its later name
            sys.say(f"{file}, with earlier files of the Operator, is not there any more.")
    state.to_restore = [file.name for file in reversed(waiting)]  # also those that a lost record did not name
    state.save()
    for archive in waiting:
        later = (f"They stay in {archive}, and are offered again when you run `teamai setup` and choose the "
                 "subscription.")
        try:
            commands, others = _restore_commands(ctx, archive)
        except (tarfile.TarError, OSError, ValueError) as error:
            sys.say(f"The Operator's earlier files in {archive} cannot be read, so they stay there: {error}")
            continue
        there, left_out = [], [*others]
        try:
            sys.approve(f"{_FORGET} from before are in {archive}. These commands give them back. They run as the "
                        "Operator's user, and for the work folders, which are yours, as you with its group:", commands)
            for command in commands:
                with open(archive, "rb") as file:
                    done = sys.run_approved(command, timeout=None, cwd=_ANYWHERE, read_from=file)
                if done.code:
                    raise StepFailed(_why(done))
                if _UNPACK in command:
                    told = json.loads(done.out)
                    there += _some(told["there"])
                    left_out += _some(told["left_out"])
        except (Declined, StepFailed, ValueError) as problem:
            why = "" if isinstance(problem, Declined) else f": {problem}"
            sys.say(f"The Operator's earlier files were not all put back{why}\n{later}")
            return
        kept = archive.with_name(f"{archive.name}.restored")
        os.rename(archive, kept)
        state.to_restore.remove(archive.name)
        state.save()
        sys.say("The Operator has its earlier repos, files and conversations again. It has to sign in again, because "
                "its sign-ins were not kept.")
        if there:
            sys.say("\n  ".join([f"These were there already and stay as they are. The earlier ones are in {kept}:",
                                 *there]))
        if left_out:
            sys.say("\n  ".join(["These were not put back, because they are not ordinary files of the Operator or "
                                 f"lead out of its folders. They are in {kept}:", *left_out]))


def _some(told: list) -> list[str]:
    count, names = told
    return [*map(_printable, names), *([f"and {count - len(names)} more"] if count > len(names) else [])]


def _restore_commands(ctx: "Ctx", archive: Path) -> tuple[list[list[str]], list[str]]:
    """Only for the parts that are in it, and what else is."""
    names = {"/".join(member.name.split("/")[:2]) for member in _all_entries(archive)}
    tops = {name.split("/")[0] for name in names}
    commands = []
    if "repos" in tops:
        commands.append(_as_operator(*_unpack(_harness(), "repos")))
    commands += [_as_operator(*_unpack(_home(), name)) for name in _TALKS if name in names]
    if "operator" in tops:  # through root, because the person's own sudo rule may not allow -g
        commands.append(["sudo", "sudo", "-u", service.account(), "-g", USER, *_unpack(_harness(), "operator")])
    if _TALKS[0] in names and ctx.state.owner_reads_home:
        commands.append(_as_operator("chmod", "-R", "g+rX", "--", str(_home() / _TALKS[0])))
    return commands, [_printable(name) for name in sorted(tops - {"repos", "operator", ".claude", ".codex"})]


def _unpack(folder: Path, part: str) -> list[str]:
    return ["/usr/bin/python3", "-I", _UNPACK, str(folder), part]
