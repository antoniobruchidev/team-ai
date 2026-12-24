"""Removing TeamAI and keeping the person's data, and putting back what an uninstall saved.

Everything that needs root is one list of commands, shown and allowed before the first change. The
Operator's user runs what an AI writes, so what it owns may hold any name and any link: it is read as
that user, never as root, into a tar file that only unpack.py unpacks, for a new Operator's user.

The Operator's folders are deleted only by an uninstall that copied them, by one that goes on where that was
cut off, or when the person typed `delete`. In every other case they are moved aside, whole, into folders that
only root can enter.

Each part can be repeated, so a run that was cut off is finished by the next. The program deletes its
own folder: everything is loaded before that, and the folder gets another name first, so that whatever
is left of it is never taken for an installed TeamAI. A small script that needs nothing of the program is
written before; the command `teamai` runs that when the program is not there any more."""
import json
import os
import re
import shlex
import stat
import tarfile
import time
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import mac, phone, service, subscription, upgrade, voice, vpn
from .state import Paths, State, write_private
from .subscription import USER, as_operator, setup_script
from .system import Declined, StepFailed, System
from .unpack import entries

if TYPE_CHECKING:
    from .cli import Ctx

ARCHIVE, SETTINGS = "operator-archive", "settings-archive"  # in the data folder
WAIT_S, POLL_S = 10.0, 0.2  # for the Operator's processes to end
_ANYWHERE = "/"  # a working folder that the Operator's user can enter
_TALKS = (".claude/projects", ".codex/sessions")  # in the Operator's home
# Codex keeps its sign-in in one place, Claude Code's may be anywhere in its folder. For tar and find.
_LOGINS = (".codex/auth.json", ".claude/.credentials.json", ".claude/*/.credentials.json")
MOUNTS = Path("/proc/self/mountinfo")
REST = "finish-uninstall"  # in the program's root folder
_UNPACK, _PACK = (str(Path(__file__).with_name(name)) for name in ("unpack.py", "pack.py"))
_THINGS = "Operator's repos, files and conversations"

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

# What is left to do once the program is not whole any more. `teamai` runs it (service.command_text).
_FINISH = """\
#!/bin/sh
# Written by `teamai uninstall`: finishes it if it is cut off while the program is deleted.
root=@ROOT@ command=@COMMAND@
finish() {
  [ "$(id -u)" -ne 0 ] || { echo "Run this as yourself, not as root." >&2; return 1; }
  if [ "$1" != uninstall ]; then
    echo "An uninstall of TeamAI was cut off. To finish it, run: teamai uninstall" >&2
    echo "To install TeamAI again instead, run: @INSTALL@" >&2
    return 1
  fi
  exec 9<"$HOME" && @LOCK@ || { echo "The installer is already running in another terminal." >&2; return 1; }
  if [ -e "$root/app" ] || [ -e "$root/upgrade.json" ]; then
    echo "TeamAI is there again, so nothing was changed. To repair it, run: @INSTALL@" >&2
    return 1
  fi
  others=
  for path in "$root"/* "$root"/.[!.]*; do
    case ${path#"$root"/} in
      app.previous | app.next | download | @PYTHON@@NAME@) ;;
      *) if [ -e "$path" ] || [ -L "$path" ]; then others="$others $path"; fi ;;
    esac
  done
  echo "An uninstall of TeamAI was cut off while it deleted the program. This deletes what is left of it:"
  echo @DELETES@
  echo "These commands need administrator rights:"
  echo "    sudo rm -f -- $command"
  [ -n "$others" ] || echo "    sudo rmdir -- $root"
  printf "Finish the uninstall? [y/N] "
  read -r answer || echo
  case $answer in
    [Yy] | [Yy][Ee][Ss]) ;;
    *) echo "Nothing was changed."; return 1 ;;
  esac
  for path in @OWN@; do
    if [ -d "$path" ] && [ ! -L "$path" ]; then chmod -R u+rwX -- "$path"; fi
    rm -rf -- "$path" || { unfinished; return 1; }
  done
  sudo rm -f -- "$command" || { unfinished; return 1; }
  @SYNC@ "${command%/*}"
  rm -f -- "$root/@NAME@"
  if [ -n "$others" ]; then
    echo "This is not TeamAI's, so it was left there:$others"
  elif ! sudo rmdir -- "$root"; then
    echo "$root could not be removed. To remove it, run: sudo rmdir -- $root"
    return 1
  fi
  printf '%s\\n' @CLOSING@
}
unfinished() {
  echo "TeamAI is not completely removed. To go on, run: teamai uninstall"
  echo "If that stops here again, run:"
  echo @BY_HAND@
}
answer=
finish "$@"
exit
"""


@dataclass
class _Plan:
    """What there is to remove, from looking only."""
    delete: bool = False  # the data too
    operator: bool = False  # the installer made its user
    user: bool = False  # which is still there
    folders: list[Path] = field(default_factory=list)  # the Operator's
    disks: list[Path] = field(default_factory=list)  # those of them that are mounted on their own
    copied: Path | None = None  # the copy of them, by an uninstall that was cut off
    # Those that hold something, with no such copy and no user to make one: where each is moved, unless `delete`.
    aside: dict[Path, Path] = field(default_factory=dict)
    kept: list[Path] = field(default_factory=list)  # what was moved aside earlier
    tars: bool = False  # there are copies from before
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
    return _system(f"{'/private' if mac.HERE else ''}/etc/sudoers.d/harness-operator")


def _is_whole() -> bool:
    """Whether there is an Operator's user that may have worked since an uninstall was cut off, and has its files. On
    Linux that user goes before its files. On a Mac it goes after them, and its sudo rule before."""
    return _listed("passwd", USER) and (not mac.HERE or _sudoers().exists())


def _listed(file: str, name: str) -> bool:
    """Whether the computer has that user (passwd) or group (group)."""
    if mac.HERE:
        return mac.has_record({"passwd": "Users", "group": "Groups"}[file], name)
    return any(line.startswith(f"{name}:") for line in _lines(file))


def _lines(file: str) -> list[str]:
    return _system(f"/etc/{file}").read_text(encoding="utf-8", errors="replace").splitlines()


def _mounts() -> list[Path]:
    """Where something is mounted. The file writes odd characters as octal numbers."""
    if mac.HERE:
        return mac.mounts()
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
    if not plan.delete and (problem := _not_movable(plan.aside)):
        raise StepFailed(f"{problem}. Nothing was changed.")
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
        if paths.command.exists() and (paths.app.exists() or plan.command and (paths.root / REST).exists()):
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
    plan.kept = _kept()
    if state.serve_port is not None:
        try:
            plan.serve = vpn.still_ours(sys, state.serve_port)
        except Declined:
            plan.serve = None
    plan.command = (not paths.command.is_symlink() and paths.command.is_file()
                    and f"{paths.app}/backend" in paths.command.read_text(encoding="utf-8", errors="replace"))
    plan.tars = _has_tars(paths)
    only = plan.operator and not plan.user or not plan.operator and not _listed("passwd", USER)
    plan.data = [(path, f"{what}, which may be the only ones" if only and plan.tars and path.name == ARCHIVE else what)
                 for path, what in _data(paths)]
    return plan


def _has_tars(paths: Paths) -> bool:
    return bool(list((paths.data / ARCHIVE).glob("*.tar*")))


def _look_at_folders(plan: _Plan, paths: Paths, state: State) -> None:
    """Of the Operator."""
    plan.user = _listed("passwd", USER)
    plan.folders = folders = [folder for folder in (_home(), _harness()) if os.path.lexists(folder)]
    for folder in folders:
        if problem := problem_with(folder):
            raise StepFailed(f"{problem}, so it is not deleted. Nothing was changed.")
    if plan.user and (odd := [name for name in _harness_holds() if not re.fullmatch(r"[\w.][\w.-]*", name)]):
        raise StepFailed(f"{_harness()} holds {odd[0]!r}, which TeamAI did not make. Nothing was changed.")
    plan.disks = [place for place in _mounts() if any(place.is_relative_to(folder) for folder in folders)]
    ours = (_home(), _harness(), *(_harness() / name for name in ("repos", "operator")))
    if other := [place for place in plan.disks if place not in ours]:
        raise StepFailed(f"Something is mounted at {other[0]}, among the Operator's files. "
                         "Unmount it and try again. Nothing was changed.")
    if not _is_whole():
        plan.copied = next((file for file in _files(paths, [state.archived]) if not _incomplete(file, plan)), None)
        plan.aside = {} if plan.copied or plan.user else _places_aside(_full_folders())


def _harness_holds() -> list[str]:
    if mac.HERE:  # also a copy of Codex, which is root's
        return [name for name in ("operator", "repos") if (_harness() / name).is_dir()]
    return sorted({*os.listdir(_harness())} - {"lost+found"}) if _harness().is_dir() else []


def _full_folders() -> list[Path]:
    """Of the two, those that hold more than the empty folders that disks leave, or the setup makes."""
    harness = _harness()
    full = {_home(): _holds(_home()),
            harness: _holds(harness, "repos", "operator", *(["codex"] if mac.HERE else [])) or _holds(harness / "repos") or _holds(harness / "operator")}
    return [folder for folder, holds in full.items() if holds]


def _holds(folder: Path, *usual: str) -> bool:
    try:
        return bool({*os.listdir(folder)} - {"lost+found", *usual})
    except FileNotFoundError:
        return False
    except (PermissionError, NotADirectoryError):
        return True


# --- moving the Operator's folders aside ---

def _kept() -> list[Path]:
    """What was moved aside, by an uninstall or before a setup. Each holds one of the Operator's folders."""
    return sorted(path for folder in (_home(), _harness()) for path in folder.parent.glob(f"{folder.name}.kept-*")
                  if re.fullmatch(r"\d{8}-\d{6}", path.name.removeprefix(f"{folder.name}.kept-"))
                  and path.is_dir() and not path.is_symlink())


def _places_aside(folders: list[Path]) -> dict[Path, Path]:
    return {folder: _free_name(folder.parent, f"{folder.name}.kept-", "") / folder.name for folder in folders}


def _not_movable(folders: Iterable[Path]) -> str:
    """Why one of them cannot get another name, or nothing."""
    for folder in folders:
        if problem := problem_with(folder):
            return f"{problem}, so it cannot be moved aside"
        if inside := [place for place in _mounts() if place.is_relative_to(folder)]:
            return f"Something is mounted at {inside[0]}, so {folder} cannot be moved aside"
    return ""


def _aside_commands(places: dict[Path, Path]) -> dict[str, list[str]]:
    """Only a rename: nothing in the folders is read, changed or followed."""
    if not places:
        return {}
    return {"aside": ["sudo", mac.program("mkdir"), "-m", "700", "--", *(str(place.parent) for place in places.values())],
            **{f"move {folder}": ["sudo", *([mac.program("mv"), "-h"] if mac.HERE else ["mv", "-T"]), "--", str(folder),
                                  str(place)]
               for folder, place in places.items()}}


def make_room(sys: System, state: State) -> None:
    """Before a new Operator's user is made: moves aside what is left of an earlier one, and removes its group.
    Otherwise a repo that is half deleted would pass for a whole one, and the new user would get the old sign-ins,
    or folders that it cannot enter."""
    if _listed("passwd", USER):
        return
    full, group = _full_folders(), not mac.HERE and _listed("group", USER)  # the Mac's script takes its own up again
    problems = [_others_group(state) if group else "", _not_movable(full)]
    if any(problems):
        raise StepFailed("\n".join([*filter(None, problems), "Nothing was changed. Try again when that is solved."]))
    plan, why = _Plan(aside=_places_aside(full)), []
    if full:
        why.append(f"The user {USER} does not exist, but files of an earlier one do. They are moved aside, so that the "
                   f"Operator starts clean. {_about_aside(plan)} They may be newer than the copy that an uninstall "
                   "made, if there is one to put back afterwards.")
    if group:  # userdel leaves it, because the person is in it; useradd would then fail
        why.append(f"The group {USER} is left from an earlier user, and the Operator's user cannot be made while it is "
                   "there, so it is removed.")
        plan.commands["group"] = ["sudo", "groupdel", USER]
    plan.commands |= _aside_commands(plan.aside)
    if plan.commands:
        sys.approve(" ".join(why), list(plan.commands.values()))
        _run(sys, plan, "group", "The Operator's group could not be removed")
        _change_folders(sys, plan)


def _others_group(state: State) -> str:
    """Why the group is not ours to remove, or nothing."""
    entry = next(line for line in _lines("group") if line.startswith(f"{USER}:")).split(":")
    others = {name for name in entry[3].split(",") if name} - {service.account()}
    others |= {line.split(":")[0] for line in _lines("passwd") if line.split(":")[3:4] == [entry[2]]}
    if not others and state.to_restore:
        return ""
    why = f"{', '.join(sorted(others))} is in it" if others else "the installer cannot tell whether anything needs it"
    return (f"The group {USER} exists without its user, and {why}. So it is not removed, and the Operator's user "
            f"cannot be made while it is there. If nothing needs it, remove it with: sudo groupdel {USER}")


def _about_aside(plan: _Plan) -> str:
    moves = " and ".join(f"{folder} goes to {place.parent}" for folder, place in plan.aside.items())
    return (f"{moves}. Only root can enter there, and nothing uses it. It may hold sign-ins of that Operator, and "
            "stays until you delete it.")


def _files(paths: Paths, names: list[str]) -> list[Path]:
    """Of archives on record."""
    return [paths.data / ARCHIVE / name for name in names if re.fullmatch(r"[\d-]+\.tar", name)]


def _data(paths: Paths) -> list[tuple[Path, str]]:
    """All that is kept unless the person types `delete`: only what TeamAI and its installer made."""
    found = [(paths.data, "your workflows, runs, files and saved settings"),
             *((paths.data / name.name, "in the same folder: settings and keys of an earlier TeamAI")
               for name in sorted(paths.data.glob(f"{SETTINGS}*"))),
             (paths.data / ARCHIVE, "in the same folder: copies of the Operator's files"),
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
    goes = [f"TeamAI's service, {paths.unit}"] if not service.is_anothers(paths) else []
    goes.append(f"the program, {paths.root}")
    if plan.command:
        goes.append(f"the command, {paths.command}")
    if plan.operator:
        if plan.user:
            goes.append(f"the Operator's user, {USER}, with its group and its Claude and Codex sign-ins")
        elif _listed("group", USER):
            goes.append(f"the Operator's group, {USER}")
        goes.append(f"the Operator's sudo rule, {_sudoers()}{'' if plan.user else ', if it is still there'}")
        if mac.HERE:
            goes.append("what closes SSH, cron and at to that user: /etc/ssh/sshd_config.d/010-teamai-operator.conf, and its "
                        "name in /var/at/cron.deny and /var/at/at.deny")
        if going := [str(folder) for folder in plan.folders if folder not in plan.aside]:
            goes.append(f"the Operator's folders, {' and '.join(going)}")
    if mac.HERE:
        goes += [f"the Python that came with TeamAI, {paths.root / 'python'}",
                 f"the log of TeamAI's service, {mac.service_log()}"]
    goes += [f"a permission for the sandbox, {file}" for file in service.added_files(state)]
    if plan.serve:
        goes.append(f"TeamAI's address in your Tailscale network, on port {state.serve_port}")
    lines = ["This removes:", *(f"  {what}" for what in goes)]
    if plan.user and not plan.copied and (_home() in plan.folders or _harness_holds()):
        lines.append(f"Unless you type delete below, the {_THINGS} are first copied into {paths.data / ARCHIVE}, "
                     "without the sign-ins.")
    if plan.copied:
        lines.append(f"An uninstall that was cut off has copied the {_THINGS} into {plan.copied}. "
                     "Anything that changed after that was not copied.")
    if plan.aside:
        stuck = _not_movable(plan.aside)
        lines.append(f"The user {USER} is gone already, and there may be no copy of what its folders hold now. So they "
                     "are not deleted, unless you type delete below. "
                     + (f"{stuck}. So without that word the uninstall stops." if stuck else _about_aside(plan)))
    lines += [f"{place} is a disk of its own, so it is emptied and stays." for place in plan.disks
              if not any(place.is_relative_to(folder) for folder in plan.aside)]
    lines += ["", "This stays, unless you type delete below. A later install uses your data, settings and tokens "
              "again. It holds passwords, keys and tokens:",
              *(f"  {path} ({_amount(_size(path))}): {what}" for path, what in plan.data)]
    if plan.kept:
        lines += ["", "Folders of the Operator that were moved aside stay too, unless you type delete below. Nothing "
                  "uses them, and only root can enter them. They may hold its sign-ins, and files that are nowhere "
                  "else:",
                  *(f"  {path} ({size})" for path, size in _sizes_as_root(sys, plan.kept).items())]
    lines += ["", "This is left alone: Tailscale, Claude Code, Codex, transcribe with its model and settings, uv, and "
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
    if plan.user or plan.copied or plan.aside:
        question += f", and the {_THINGS} without a copy"
    elif plan.tars:
        question += f", with the tar files of the {_THINGS}, which may be the only copy"
    return sys.ask(f"{question}, type delete. To keep it, press Enter:") == "delete"


def _sizes_as_root(sys: System, folders: list[Path]) -> dict[Path, str]:
    how, unit = (["-sk"], 1024) if mac.HERE else (["--summarize", "--block-size=1"], 1)
    command = ["sudo", mac.program("du"), *how, "--", *map(str, folders)]
    sizes = {}
    if folders:
        try:
            sys.approve("Folders of the Operator were moved aside, where only root can enter. This "
                        "measures them for the list of what is on this computer. It changes nothing:", [command])
            lines = sys.run_approved(command, timeout=None, cwd=_ANYWHERE).out.splitlines()
            sizes = {name: _amount(int(size) * unit) for size, _, name in (line.partition("\t") for line in lines)
                     if size.isdigit()}
        except Declined:
            pass
    return {folder: sizes.get(str(folder), "size not known") for folder in folders}


def _size(path: Path) -> int:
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
    return size


def _amount(size: int) -> str:
    for unit, name in ((1e9, "GB"), (1e6, "MB")):
        if size >= unit:
            return f"{size / unit:.1f} {name}"
    return f"{size / 1e3:.1f} KB"


# --- the commands ---

def _commands(ctx: "Ctx", plan: _Plan) -> dict[str, list[str]]:
    """In the order in which they run, but for the first look at the size. Those for the sandbox are
    service.py's."""
    paths, home, harness = ctx.paths, str(_home()), str(_harness())
    commands = {}
    if plan.user:
        # On a Mac the script does it: crontab refuses, to root too, a user who is in cron.deny.
        if not mac.HERE and _system("/usr/bin/crontab").exists():
            commands["timers"] = ["sudo", mac.program("crontab"), "-u", USER, "-r"]
        commands["stop"] = ["sudo", mac.program("pkill"), "-KILL", "-u", USER]
        talks = [str(_home() / name) for name in _TALKS] if _home() in plan.folders else []
        holds = _harness_holds() if _harness() in plan.folders else []
        if (talks or holds) and not plan.delete and mac.HERE:
            commands |= {} if plan.copied else _mac_copy(holds, talks)
        elif (talks or holds) and not plan.delete:
            commands["measure"] = as_operator("du", "--summarize", "--total", "--count-links", "--block-size=1", "--",
                                               *([harness] if holds else []), *talks)
            # A disk has a folder that only root can read.
            closed = [place / "lost+found" for place in plan.disks if (place / "lost+found").exists()]
            commands["prepare"] = as_operator("sh", "-c", _PREPARE, "sh", home, harness)
            places = " -o ".join(f"-path */{name}" for name in _LOGINS).split(" ")
            commands["logins"] = as_operator(
                "find", *(f"{harness}/{name}" for name in holds), *talks,
                *(word for place in closed for word in ("-path", str(place), "-prune", "-o")),
                "(", *places, ")", "-print0")
            # Each hard link as a file: so every repo is whole without the others.
            commands["archive"] = as_operator(
                "tar", "--create", "--file=-", "--hard-dereference", *(f"--exclude={name}" for name in _LOGINS),
                *(["--anchored"] if closed else []),
                *(f"--exclude={place.relative_to(_harness())}" for place in closed if place.is_relative_to(harness)),
                *(["--directory", harness, *holds] if holds else []),
                *(["--directory", home, *_TALKS] if talks else []))
        if not plan.delete:  # -execdir: a whole path could lead through a link that was put there after the look
            commands["own"] = ["sudo", mac.program("find"), *_kept_folders(paths, plan), "-xdev", "(", "-user", USER, "-o", "-group",
                               USER, ")", "-execdir", mac.program("chown"), "-h", "--", f"{os.getuid()}:{os.getgid()}", "{}",
                               ";" if mac.HERE else "+"]
    if plan.operator and mac.HERE:
        commands |= _aside_commands({} if plan.delete else plan.aside)
        commands["uninstall"] = ["sudo", *setup_script(paths, "--uninstall", "--delete-work")]
    elif plan.operator:
        commands["rule"] = ["sudo", "rm", "-f", "--", str(_sudoers())]
        if plan.user:
            commands["user"] = ["sudo", "userdel", USER]
        if _listed("group", USER):
            commands["group"] = ["sudo", "groupdel", USER]
        commands |= _folder_commands(plan)
    if plan.delete and plan.kept:
        commands["kept"] = ["sudo", mac.program("rm"), "-rf", "-x" if mac.HERE else "--one-file-system", "--",
                            *map(str, plan.kept)]
    if plan.serve:
        commands["serve"] = vpn.off_command(ctx.state.serve_port)
    if plan.command:
        commands["command"] = ["sudo", mac.program("rm"), "-f", "--", str(paths.command)]
    commands["root"] = ["sudo", mac.program("rmdir"), "--", str(paths.root)]
    return commands


def _mac_copy(holds: list[str], talks: list[str]) -> dict[str, list[str]]:
    """What _commands has for Linux, with a Mac's tools."""
    home, harness = str(_home()), str(_harness())
    places = " -o ".join(f"-path */{name}" for name in _LOGINS).split(" ")
    folders = [*(f"{harness}/{name}" for name in holds), *talks]
    return {
        "measure": as_operator(mac.program("du"), "-sclk", "--", *folders),
        "prepare": as_operator(mac.program("sh"), "-c", _PREPARE, "sh", home, harness),
        "logins": as_operator(mac.program("find"), *folders, "(", *places, ")", "-print0"),
        "archive": as_operator(mac.python_program(), "-I", _PACK, harness, *holds,
                               *(["--", home, *_TALKS] if talks else [])),
    }


def _folder_commands(plan: _Plan) -> dict[str, list[str]]:
    """A disk cannot be removed, so what it holds is. find goes through no link either."""
    aside = {} if plan.delete else plan.aside
    commands, going = _aside_commands(aside), [folder for folder in plan.folders if folder not in aside]
    stay = [folder for folder in going if any(disk.is_relative_to(folder) for disk in plan.disks)]
    if whole := [str(folder) for folder in going if folder not in stay]:
        commands["folders"] = ["sudo", "rm", "-rf", "--one-file-system", "--", *whole]
    for place in sorted({*stay, *plan.disks}, reverse=True):
        below = [disk for disk in plan.disks if disk != place and disk.is_relative_to(place)]
        commands[f"empty {place}"] = ["sudo", "find", str(place), "-xdev", "-mindepth", "1",
                                      *(word for disk in below for word in ("!", "-path", str(disk))), "-delete"]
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
        if "archive" in plan.commands:
            does += ["measure and copy its files, as that user and not as root, into a file of yours"]
        if "own" in plan.commands:
            does.append("make what it owns in your folders yours")
    if "uninstall" in plan.commands:
        does += [*(["move the Operator's folders aside"] if "aside" in plan.commands else []),
                 "remove the Operator's sudo rule, folders, user and group, with TeamAI's own script"]
    elif plan.operator:
        parts = ["sudo rule", *(name for name in ("user", "group") if name in plan.commands)]
        if any(name == "folders" or name.startswith("empty ") for name in plan.commands):
            parts.append("folders")
        does.append(f"remove the Operator's {', '.join(parts)}")
        if "aside" in plan.commands:
            does.append("move its folders aside")
    does.append("remove what else was listed. The program's own folder is emptied without them")
    return ("These commands need administrator rights. Nothing has been changed yet, and a no changes nothing. In "
            f"this order, they {', '.join(does)}:")


def _run(sys: System, plan: _Plan, name: str, problem: str) -> None:
    """If it is part of the plan."""
    if name in plan.commands:
        done = sys.run_approved(plan.commands[name], timeout=None, cwd=_ANYWHERE)
        if done.code:
            raise StepFailed(f"{problem}: {_why(done)}")
        if name in ("user", "group", "uninstall"):  # they do not wait for the disk; a cut would leave a part of the user
            _sync(sys, _system("/etc"))


def _sync(sys: System, folder: Path) -> None:
    """For what root did. That it could not be written says the next step."""
    if mac.HERE:
        with suppress(StepFailed):
            upgrade.sync(sys, folder)
    else:
        sys.run(["sync", "-f", str(folder)], timeout=None)


def _why(done) -> str:
    return "\n".join(done.err.strip().splitlines()[:3]) or f"error {done.code}"


# --- removing ---

def _remove(ctx: "Ctx", plan: _Plan) -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    sys.say("Stopping TeamAI.")
    left = service.remove(sys, paths)
    state.finished = False
    state.save()
    if not plan.delete:
        _private(paths.data)
        _save_settings(ctx)
    if plan.operator:
        _remove_operator(ctx, plan)
    service.take_permissions_back(sys, state)
    by_hand = [left] if left else []
    by_hand += _stop_serving(ctx, plan)
    if plan.delete:
        by_hand += _delete_data(ctx, plan)
    by_hand += [f"{place} is a disk of its own. It was emptied and is still there." for place in plan.disks]
    if plan.delete:
        closing = ["TeamAI and its data are removed.", *by_hand]
    else:
        closing = [
            "TeamAI is removed. Your data is still here, with passwords, keys and tokens in it:",
            *(f"  {path}" for path, _ in _data(paths)), *by_hand, *_where_the_files_are(paths, plan),
            "To use your data again, install TeamAI with the same command as before; it asks you to sign the Operator "
            f"in again:\n  {service.COMMAND}"]
    _remove_program(ctx, plan, closing)
    if plan.delete:
        _delete_last(ctx, closing)
    else:
        sys.say("\n".join(closing))


def _where_the_files_are(paths: Paths, plan: _Plan) -> list[str]:
    """Of the Operator. How to delete what was moved aside is told only when a tar file has the current ones."""
    tars, look = paths.data / ARCHIVE, "To look into one: tar -tf <file>"
    moved = [place.parent for place in plan.aside.values()]
    earlier = [folder for folder in _kept() if folder not in moved]
    copied = "archive" in plan.commands  # by this run, which has read the copy to its end
    lines = []
    if moved:
        lines.append(f"The Operator's current files are in {_and(moved)}. Only root can enter there. They may hold its "
                     "sign-ins. This is the only current copy, so deleting them is final. A later install does not put "
                     "them back by itself.")
        if _has_tars(paths):
            lines.append(f"The tar files in {tars} are older, or may not be readable. Only what an uninstall that was "
                         f"cut off had deleted before can be there and nowhere else. {look}")
    elif copied:
        lines.append(f"The Operator's files are in the tar files in {tars}. {look}")
    elif plan.copied:
        lines.append(f"The Operator's files are in {plan.copied}. This run did not make that copy: an uninstall that "
                     f"was cut off did, and deleted the files. So it may be the only one. Look into it before you "
                     f"rely on it: tar -tf {plan.copied}")
    elif _has_tars(paths):
        lines.append(f"Earlier copies of the Operator's files are in the tar files in {tars}. They may be the only ones "
                     f"left. They may also be old, or not be readable. {look}")
    if earlier:
        lines.append(f"Folders of the Operator that were moved aside before are still in {_and(earlier)}. Nothing uses "
                     "them, and only root can enter them. They may hold its sign-ins, and files that are nowhere else. "
                     + (f"When you need nothing in them, delete them with: sudo rm -rf -- {' '.join(map(str, earlier))}"
                        if copied else "They may be the current ones, so deleting them is final."))
    return lines


def _and(folders: list[Path]) -> str:
    return " and ".join(map(str, folders))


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
        if not plan.copied:
            give_up(ctx, tell=not plan.delete)  # of an earlier uninstall, which this one does not go on with
        _end_processes(sys, plan)
        if "archive" in plan.commands:
            _archive(ctx, plan)
        if "own" in plan.commands and sys.run_approved(plan.commands["own"], timeout=None, cwd=_ANYWHERE).code:
            sys.say("Not every file in your folders could be checked. Some may still belong to "
                    f"{USER}, which goes now.")
    state.setup_pending, state.operator_python = True, ""  # whoever goes on with this Operator has to set it up again
    state.save()
    sys.say("Removing the Operator's user." if plan.user else "Removing what is left of the Operator's setup.")
    if "uninstall" in plan.commands:
        _change_folders(sys, plan)  # first: the script would delete them
        sys.say(mac.MAY_ASK)
        try:
            _run(sys, plan, "uninstall", "The Operator's user could not be removed")
        except StepFailed as error:
            raise StepFailed(f"{error}\n{mac.AFTER_A_NO}") from error
        _forget_operator(state)
        return
    _run(sys, plan, "rule", "The Operator's sudo rule could not be removed")
    _run(sys, plan, "user", "The Operator's user could not be removed")
    if _listed("group", USER):  # userdel may have taken it along
        _run(sys, plan, "group", "The Operator's group could not be removed")
    _change_folders(sys, plan)
    _forget_operator(state)


def _forget_operator(state: State) -> None:
    state.agents, state.setup_pending, state.owner_reads_home, state.claude_copied = [], False, False, ""
    state.archived = ""
    state.save()


def _change_folders(sys: System, plan: _Plan) -> None:
    for name in plan.commands:
        if name == "aside" or name.startswith("move "):
            _run(sys, plan, name, "The Operator's folders could not be moved aside")
        elif name == "folders" or name.startswith("empty "):
            _run(sys, plan, name, "The Operator's folders could not be removed")


def _end_processes(sys: System, plan: _Plan) -> None:
    if "timers" in plan.commands:
        sys.run_approved(plan.commands["timers"], cwd=_ANYWHERE)  # without any it is an error, which is fine
    end = None
    while (done := sys.run_approved(plan.commands["stop"], cwd=_ANYWHERE)).code == 0:  # it found some
        if mac.HERE and not mac.programs_of(sys, USER):
            return
        end = end or time.monotonic() + WAIT_S  # not before: the person may have typed a password first
        if time.monotonic() >= end:
            raise StepFailed(f"Programs of the user {USER} do not end. To see them, run: ps -u {USER}")
        time.sleep(POLL_S)
    if done.code != 1:
        raise StepFailed(f"The programs of the user {USER} could not be stopped: {_why(done)}")


# --- the archive ---

def _check_space(sys: System, paths: Paths, plan: _Plan) -> None:
    done = sys.run_approved(plan.commands["measure"], timeout=None, cwd=_ANYWHERE)
    total = re.search(r"^\s*(\d+)\s+total$", done.out, re.MULTILINE)  # it complains about folders that are not there
    if not total:
        raise StepFailed(f"The size of the Operator's files could not be read: {_why(done)}. Nothing was changed.")
    needed, place = int(total[1]) * (1024 if mac.HERE else 1) * 11 // 10 + upgrade.MARGIN, paths.data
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
    while archive.name in state.to_restore or list(folder.glob(f"{archive.name}.*")):
        time.sleep(0.2)  # a name is of one archive for good, also once that is gone or has a longer name
        archive = _free_name(folder, "", ".tar")
    partial = archive.with_name(f"{archive.name}.partial")
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            done = sys.run_approved(plan.commands["archive"], timeout=None, cwd=_ANYWHERE, write_to=file)
            mac.flush(file.fileno())
        problem = _why(done) if done.code else _incomplete(partial, plan)
        if problem:
            raise StepFailed(f"The Operator's files could not be copied, so they are not deleted: {problem}")
        state.archived = archive.name
        state.to_restore.append(archive.name)
        state.save()
        os.rename(partial, archive)
        upgrade.sync_folder(folder)
    finally:
        partial.unlink(missing_ok=True)


def give_up(ctx: "Ctx", tell: bool = True) -> None:
    """For whatever puts TeamAI to use after an uninstall that was cut off: from now on its copy is no reason to
    delete anything. If the Operator's user is still there, it may work on, so the copy is never put back either."""
    paths, state = ctx.paths, ctx.state
    if not state.archived:
        return
    if _is_whole():
        for archive in _files(paths, [state.archived]):
            if archive.exists():
                later = archive.with_name(f"{archive.name}.superseded")
                os.rename(archive, later)
                if tell:
                    ctx.sys.say(f"An earlier uninstall was not finished, and the user {USER} is there. So the copy of "
                                f"the Operator's files from then is not put back by itself. It stays in {later}")
        state.to_restore = [name for name in state.to_restore if name != state.archived]
    state.archived = ""
    state.save()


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
    if mac.HERE:
        return mac.group_number(USER)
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
    failed = "serve" in plan.commands and ctx.sys.run_approved(plan.commands["serve"], timeout=60).code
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
    if "kept" in plan.commands:
        done = sys.run_approved(plan.commands["kept"], timeout=None, cwd=_ANYWHERE)
        if done.code:
            left.append(f"The folders that were moved aside could not all be deleted: {_why(done)}")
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


def _own(paths: Paths) -> list[Path]:
    """What the installer keeps beside the program. The Python that this runs with goes last."""
    return [paths.previous, paths.next, paths.root / "download", *([paths.root / "python"] if mac.HERE else [])]


def _others(paths: Paths) -> list[Path]:
    ours = {paths.app, *_own(paths), paths.root / REST}
    return sorted({*paths.root.iterdir()} - ours) if paths.root.exists() else []


def _by_hand(paths: Paths, plan: _Plan) -> str:
    """True in every state from the moment that only the program is left."""
    root = [*_own(paths), paths.root / REST] if _others(paths) else [paths.root]
    places = shlex.join(map(str, [*root, *([paths.command] if plan.command else [])]))
    return f"sudo rm -rf -- {places}" + (f"\n  rm -rf -- {_last_data(paths)}" if plan.delete else "")


def _last_data(paths: Paths) -> str:
    return shlex.join(str(folder) for folder in (paths.config, paths.log.parent) if not problem_with(folder))


def _finish_text(paths: Paths, plan: _Plan, closing: list[str]) -> str:
    own = shlex.join(map(str, _own(paths))) + (f" {_last_data(paths)}" if plan.delete else "")
    deletes = f"    rm -rf -- {own}"
    if plan.delete and not problem_with(paths.config):
        deletes += (f"\n{paths.config} holds tokens, keys and passwords. If you have set up another TeamAI since, it "
                    "uses that folder too: then answer no.")
    lock, sync = "flock -n 9", "sync -f"
    if mac.HERE:  # sync takes no folder there, and there is no flock
        lock, sync = "/usr/bin/perl -e 'open(my $h, \"<&=\", 9) or exit 1; flock($h, 6) or exit 1'", "/bin/sync; :"
    values = {"LOCK": lock, "SYNC": sync, "PYTHON": "python | " if mac.HERE else "", "NAME": REST, "INSTALL": service.COMMAND, "OWN": own,
              **{name: shlex.quote(value) for name, value in {
                  "ROOT": str(paths.root), "COMMAND": str(paths.command), "DELETES": deletes,
                  "BY_HAND": f"  {_by_hand(paths, plan)}", "CLOSING": "\n".join(closing)}.items()}}
    return re.sub(r"@([A-Z_]+)@", lambda name: values[name[1]], _FINISH)


def forget_the_rest(sys: System, paths: Paths) -> None:
    """For an install after an uninstall that was cut off: from now on there is a program again."""
    if (paths.root / REST).exists():
        upgrade.delete_or_say(sys, paths.previous)  # half deleted
        (paths.root / REST).unlink()


def _remove_program(ctx: "Ctx", plan: _Plan, closing: list[str]) -> None:
    """Nothing may be imported from here on."""
    sys, paths, plan.leaving = ctx.sys, ctx.paths, True
    by_hand = f"with:\n  {_by_hand(paths, plan)}"
    sys.say("Removing the program. If this is cut off, finish it "
            + (f"with: teamai uninstall\nIf that command is gone, {by_hand}" if plan.command else by_hand))
    phone.delete_left_pages()
    # What it recorded is no longer there, but for the archives.
    ctx.state = State(ctx.state.path, to_restore=ctx.state.to_restore, unknown=ctx.state.unknown)
    ctx.state.save()
    os.chdir("/")
    upgrade.delete(paths.previous)
    if paths.root.exists():
        write_private(paths.root / REST, _finish_text(paths, plan, closing))
        upgrade.sync_folder(paths.root)
    if paths.app.exists():
        os.rename(paths.app, paths.previous)
        upgrade.sync_folder(paths.root)
    for folder in _own(paths):
        upgrade.delete(folder)
    _run(sys, plan, "command", f"{paths.command} could not be removed")
    if "command" in plan.commands:  # while it is there, it needs the script
        _sync(sys, paths.command.parent)
    forget_the_rest(sys, paths)
    if others := _others(paths):
        sys.say("This is not TeamAI's, so it was left there: " + ", ".join(map(str, others)))
    elif paths.root.exists():
        _run(sys, plan, "root", f"{paths.root} could not be removed")


def _delete_last(ctx: "Ctx", closing: list[str]) -> None:
    sys, paths = ctx.sys, ctx.paths
    left = _delete(paths.config)
    paths.log.unlink(missing_ok=True)
    _delete_if_empty(paths.log.parent)
    sys.show("\n".join([*closing, *left]))  # say would begin a new log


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
            sys.approve(f"The {_THINGS} from before are in {archive}. These commands give them back. They run as the "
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
            break
        kept = archive.with_name(f"{archive.name}.restored")
        os.rename(archive, kept)
        state.to_restore.remove(archive.name)
        state.save()
        but = ", but for those named below" if there or left_out else ""
        sys.say(f"The {_THINGS} from that copy are put back{but}. It holds no sign-ins, so a new Operator's user has "
                "to sign in again.")
        if there:
            sys.say("\n  ".join([f"These were there already and stay as they are. Those of the copy are in {kept}:",
                                 *there]))
        if left_out:
            sys.say("\n  ".join(["These were not put back, because they are not ordinary files of the Operator or "
                                 f"lead out of its folders. They are in {kept}:", *left_out]))
    if waiting and (aside := _kept()):
        sys.say(f"What an earlier Operator left is in {_and(aside)}, where only root can enter. It may be newer than "
                "the copy from the uninstall, so look there before you delete it.")


def _some(told: list) -> list[str]:
    count, names = told
    return [*map(_printable, names), *([f"and {count - len(names)} more"] if count > len(names) else [])]


def _restore_commands(ctx: "Ctx", archive: Path) -> tuple[list[list[str]], list[str]]:
    """Only for the parts that are in it, and what else is."""
    names = {"/".join(member.name.split("/")[:2]) for member in _all_entries(archive)}
    tops = {name.split("/")[0] for name in names}
    commands = []
    if "repos" in tops:
        commands.append(as_operator(*_unpack(_harness(), "repos")))
    commands += [as_operator(*_unpack(_home(), name)) for name in _TALKS if name in names]
    if "operator" in tops:  # through root, because the person's own sudo rule may not allow -g
        commands.append(["sudo", "sudo", "-u", service.account(), "-g", USER, *_unpack(_harness(), "operator")])
    if _TALKS[0] in names and ctx.state.owner_reads_home:
        commands.append(as_operator("chmod", "-R", "g+rX", "--", str(_home() / _TALKS[0])))
    return commands, [_printable(name) for name in sorted(tops - {"repos", "operator", ".claude", ".codex"})]


def _unpack(folder: Path, part: str) -> list[str]:
    return [mac.python_program() if mac.HERE else "/usr/bin/python3", "-I", _UNPACK, str(folder), part]
