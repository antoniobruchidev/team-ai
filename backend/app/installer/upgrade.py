"""Putting the version in `app.next` in the place of the one in `app`, and going back when it fails.

This program runs from one of the folders that get new names meanwhile, so everything it needs is
loaded at the top: the standard library and the installer's modules that need nothing else. merge.py,
which needs PyYAML, is loaded and done with before the first rename. What follows a switch that worked
is the new program's work: `finish-upgrade`, in cli.py.

upgrade.json holds what the upgrade is about to do, written before it does it, so that `recover` can
put things right after a power cut at any point. When the new version is in its place and works, or did
(HEALTHY), it goes on with that, because the backup is older than what was made since. Otherwise it goes
back to the old one. Nobody can tell whether the person has used the version that came up with the
computer, so it then deletes nothing that it replaces, and says before where that goes."""
import json
import os
import re
import shutil
import stat
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import mac, service
from .state import Paths, State, write_private
from .system import Declined, SaysWhatNext, StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

BACKUP = "backup"  # TeamAI is stopped and copied
SWITCH = "switch"  # the folders get their new names
START = "start"  # the new version starts, and may change what is stored
HEALTHY = "healthy"  # it worked: `finish-upgrade` does the rest
BACK = "back"  # the old program and the backup are put back
RESTORED = "restored"  # they are: the old version starts
REPLACE = "replace"  # a version that never ran is replaced, with no way back
PHASES = (BACKUP, SWITCH, START, HEALTHY, BACK, RESTORED, REPLACE)

MARGIN = 500 << 20  # bytes to leave free
KEPT_BACKUPS = 2
BACKUP_NAME = re.compile(r"\d{8}-\d{6}-\d+\.\d+\.\d+(\.partial)?")
_KEPT = "kept"  # a file in a backup that no later upgrade deletes
_SETUP_SCRIPT = f"scripts/setup-operator-user{'-macos' if mac.HERE else ''}.sh"


@dataclass
class Journal:
    old: str
    new: str
    backup: str  # its folder, which is there once the backup is complete
    phase: str
    operator_setup: bool = False  # the new version needs the Operator's user set up again
    keep: bool = False  # the person may have worked since a power cut: what is replaced is not deleted


@dataclass(frozen=True)
class _Folder:
    """One that is backed up. Putting it back goes through `work`, a folder beside it: the copy is
    made there, what is there now moves in, and the copy moves out."""
    name: str  # as in Paths
    path: Path  # without links
    present: bool
    backup: Path

    @property
    def as_root(self) -> bool:
        """The Operator's user owns files in there."""
        return self.name == "operator_files"

    @property
    def work(self) -> Path:
        return self.path.parent / f".{self.path.name}.teamai-{self.backup.name}"

    @property
    def copy(self) -> Path:
        return self.work / self.path.name

    @property
    def replaced(self) -> Path:
        return self.work.joinpath("replaced")

    def commands(self) -> dict[str, list[str]]:
        """For the one that needs root. An archive, so that the person can delete the backup later."""
        tar = ["sudo", "tar", "--acls", "--xattrs", "--numeric-owner"]
        archive = f"{self.name}.tar"
        if mac.HERE:
            return self._mac_commands(archive)
        return {
            "measure": ["sudo", "du", "--summarize", "--block-size=1", "--", str(self.path)],
            "save": [*tar, "--create", "--file", str(_partial(self.backup) / archive),
                     "--directory", str(self.path.parent), self.path.name],
            "delete": ["sudo", "rm", "-rf", "--", str(self.work)],
            "make": ["sudo", "mkdir", "-m", "755", "--", str(self.work)],
            "copy": [*tar, "--extract", "--same-owner", "--same-permissions", "--file", str(self.backup / archive),
                     "--directory", str(self.work)],
            "aside": ["sudo", "mv", "-T", "--", str(self.path), str(self.replaced)],
            "back": ["sudo", "mv", "-T", "--", str(self.copy), str(self.path)],
        }


    def _mac_commands(self, archive: str) -> dict[str, list[str]]:
        """The same with a Mac's tools. Without what the Finder and macOS note about files: some of it only macOS may
        write, so putting it back would fail."""
        tar = ["sudo", mac.program("tar"), "--no-mac-metadata", "--no-xattrs", "--no-fflags", "--acls", "--numeric-owner"]
        move = ["sudo", mac.program("mv"), "-h", "--"]
        return {
            "measure": ["sudo", mac.program("du"), "-sk", "--", str(self.path)],
            "save": [*tar, "--create", "--file", str(_partial(self.backup) / archive),
                     "--directory", str(self.path.parent), self.path.name],
            "delete": ["sudo", mac.program("rm"), "-rf", "--", str(self.work)],
            "make": ["sudo", mac.program("mkdir"), "-m", "755", "--", str(self.work)],
            "copy": [*tar, "--extract", "--same-owner", "--same-permissions", "--file", str(self.backup / archive),
                     "--directory", str(self.work)],
            "aside": [*move, str(self.path), str(self.replaced)],
            "back": [*move, str(self.copy), str(self.path)],
        }


# --- upgrading ---

def upgrade(ctx: "Ctx", to: str) -> None:
    """Ends in the new version's program. A StepFailed says how it is otherwise: before the journal is
    written nothing was changed, and after that the old version runs again."""
    sys, paths = ctx.sys, ctx.paths
    old = service.installed_version(paths)
    if _numbers(to) == _numbers(old):
        sys.say(f"TeamAI {old} is already installed, so there is nothing to upgrade.")
        return
    if _numbers(to) < _numbers(old):
        raise SaysWhatNext(f"TeamAI {old} is installed, and the installer does not go back to an older version, "
                           f"{to}. Nothing was changed.")
    if not ctx.state.version:
        _replace(ctx, old, to)
        return
    backup = paths.backups / f"{time.strftime('%Y%m%d-%H%M%S')}-{old}"
    folders = _folders(paths, backup)
    _check_names(paths, folders, backup)
    sizes = _check_folders(folders)
    _check_space(paths, sizes)
    _ask(sys, paths)
    commands = [command for folder in folders if folder.as_root and folder.present
                for command in folder.commands().values()]
    sys.approve("Some of the Operator's files belong to its own user, so copying them needs administrator rights. "
                "The first command measures them and the second makes the backup. The others put it back, and run "
                "only if the new version does not work:", commands)
    for folder, size in sizes.items():
        if size is None:
            sizes[folder] = _measure(sys, folder)
            _check_space(paths, sizes)
    _prepare_next(ctx)
    journal = Journal(old, to, str(backup), BACKUP, operator_setup=_needs_operator_setup(ctx))
    sys.log_may_fail = True  # from here on TeamAI may be stopped
    try:
        _write(paths, journal, BACKUP)
        sys.say(f"Stopping TeamAI {old} and making a backup of your data, in {backup}.")
        service.stop(sys, paths)
        _back_up(sys, paths, folders, backup, old)
        _write(paths, journal, SWITCH)
        _switch(paths)
        _write(paths, journal, START)
        service.start(sys, paths)
        _write(paths, journal, HEALTHY)
    except (StepFailed, OSError, KeyboardInterrupt) as error:
        if journal.phase == HEALTHY:
            raise
        _drop_unneeded_backup(sys, paths, journal)
        problem = "It was stopped." if isinstance(error, KeyboardInterrupt) else error
        sys.say(f"The upgrade to TeamAI {to} did not work. {problem}\nGoing back to TeamAI {old}.")
        did_not_run = journal.phase == START and not isinstance(error, KeyboardInterrupt)
        text = _go_back(ctx, journal) or f"TeamAI {old} runs again, with everything as it was before the upgrade."
        if did_not_run:
            raise SaysWhatNext(
                f"{text}\nWhat went wrong is above, and in {paths.log}. Another try with TeamAI {to} would most "
                f"likely end the same way. So wait for a newer release, which the same command will offer you, or "
                f"report this one: {service.PROBLEMS}") from error
        raise StepFailed(text) from error
    hand_over(paths, "finish-upgrade")


def _replace(ctx: "Ctx", old: str, to: str) -> None:
    ctx.sys.say(f"The installation of TeamAI {old} was not finished and it never ran, so there is nothing to go "
                f"back to: TeamAI {to} takes its place, with your settings, and the installation goes on.")
    _ask(ctx.sys, ctx.paths)
    _prepare_next(ctx)
    journal = Journal(old, to, "", REPLACE)
    _write(ctx.paths, journal, REPLACE)
    service.stop(ctx.sys, ctx.paths)
    _finish_replacing(ctx.paths)
    hand_over(ctx.paths, "install")


def _finish_replacing(paths: Paths) -> None:
    _switch(paths)
    delete(paths.previous)
    _forget(paths)


def _ask(sys: System, paths: Paths) -> None:
    if not service.agree_to_stop(sys, paths):
        raise StepFailed("Stopped before anything was changed. Run it again when that work is over.")


def _prepare_next(ctx: "Ctx") -> None:
    from . import merge  # the program folders have not moved yet
    ctx.sys.say("Taking your settings over to the new version.")
    merge.merge_settings(ctx.sys, ctx.paths)
    sync(ctx.sys, ctx.paths.root)
    delete(ctx.paths.previous)  # one that an earlier upgrade could not delete


def _switch(paths: Paths) -> None:
    """Safe to repeat after a stop between the two."""
    if paths.next.exists():
        if paths.app.exists():
            os.rename(paths.app, paths.previous)
        os.rename(paths.next, paths.app)
        sync_folder(paths.root)


def _needs_operator_setup(ctx: "Ctx") -> bool:
    old, new = ctx.paths.app, ctx.paths.next
    return ((old / _SETUP_SCRIPT).read_bytes() != (new / _SETUP_SCRIPT).read_bytes()
            or "codex" in ctx.state.agents and pinned_codex(old) != pinned_codex(new))


def pinned_codex(program: Path) -> str:
    """The Codex version of the release in that folder. Read, because only one release can be imported."""
    text = (program / "backend/app/installer/subscription.py").read_text(encoding="utf-8")
    found = re.search(r'^CODEX_VERSION = "([^"]+)"', text, re.MULTILINE)
    return found[1] if found else ""


def hand_over(paths: Paths, command: str) -> None:
    """The program in `app` takes this one's place, and keeps the lock."""
    backend = paths.app / "backend"
    python = str(backend / ".venv/bin/python")
    try:
        os.chdir(backend)
        os.execv(python, [python, "-m", "app.installer", command])
    except OSError as error:
        raise StepFailed(f"The new version's program could not be started: {error}.") from error


def _numbers(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise StepFailed(f"{version!r} is not a version of TeamAI that the installer knows. Nothing was changed.")
    return tuple(int(part) for part in version.split("."))


# --- the backup ---

def _folders(paths: Paths, backup: Path) -> list[_Folder]:
    found = []
    for name in ("data", "config", "tickets", "operator_files"):
        named = getattr(paths, name)
        path = Path(os.path.realpath(named))
        if named.is_symlink() and not path.exists():
            raise StepFailed(f"{named} is a link to {path}, which is not there. If it is on another disk, connect "
                             "that first. Nothing was changed.")
        found.append(_Folder(name, path, path.is_dir(), backup))
    return found


def _check_names(paths: Paths, folders: list[_Folder], backup: Path) -> None:
    """What this upgrade makes, and may delete, is its own."""
    for place in (backup, _partial(backup), _settings_since(backup), *(folder.work for folder in folders)):
        if os.path.lexists(place):
            raise StepFailed(f"{place} is already there, from an earlier upgrade at the same time of the clock. Try "
                             "again in a moment. Nothing was changed.")


def _check_folders(folders: list[_Folder]) -> dict[_Folder, int | None]:
    """The size of each, or None where only root can tell. Also that they can be copied and swapped."""
    sizes = {}
    for folder in folders:
        if not folder.present:
            continue
        parent = folder.path.parent
        if os.path.ismount(folder.path) or not folder.as_root and not os.access(parent, os.W_OK | os.X_OK):
            raise StepFailed(f"{folder.path} cannot be moved, because it is a disk of its own or {parent} is not "
                             "yours, so the upgrade could not be undone. Nothing was changed.")
        sizes[folder] = _size(folder)
    return sizes


def _check_space(paths: Paths, sizes: dict[_Folder, int | None]) -> None:
    """For the backup, and for the copy that putting it back would make."""
    needed: dict[int, tuple[int, Path]] = {}

    def count(place: Path, size: int) -> None:
        while not place.exists():
            place = place.parent
        disk = place.stat().st_dev
        needed[disk] = needed.get(disk, (0, place))[0] + size, place

    for folder, size in sizes.items():
        count(paths.backups, size or 0)
        count(folder.path.parent, size or 0)
    for size, place in needed.values():
        available = free(place)
        if available < size + size // 10 + MARGIN:
            raise StepFailed(f"The backup of your data needs {gigabytes(size + size // 10 + MARGIN)} GB free on the "
                             f"disk that holds {place}, and there are {gigabytes(available)}. Make some space and "
                             "try again. Nothing was changed.")


def free(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def gigabytes(size: int) -> str:
    return f"{size / 1e9:.1f}"


def _measure(sys: System, folder: _Folder) -> int:
    done = sys.run_approved(folder.commands()["measure"], timeout=None)
    size = re.match(r"\d+", done.out)  # it also complains when a file goes away meanwhile
    if not size:
        raise StepFailed(f"The size of {folder.path} could not be read: {done.err.strip()}. Nothing was changed.")
    return int(size[0]) * (1024 if mac.HERE else 1)


def _size(folder: _Folder) -> int | None:
    """None when the person's account cannot see everything in the Operator's files. In the other
    folders, which that account copies, that is an error."""
    total, waiting = 0, [str(folder.path)]
    while waiting:
        here = waiting.pop()
        try:
            entries = list(os.scandir(here))
        except FileNotFoundError:  # TeamAI still runs
            continue
        except PermissionError:
            if folder.as_root:
                return None
            raise _unreadable(here) from None
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except PermissionError:
                if folder.as_root:
                    return None
                raise _unreadable(entry.path) from None
            total += max(info.st_size, info.st_blocks * 512)
            if stat.S_ISDIR(info.st_mode):
                waiting.append(entry.path)
            elif (stat.S_ISREG(info.st_mode) and not folder.as_root and not os.access(entry.path, os.R_OK)
                  and os.path.lexists(entry.path)):
                raise _unreadable(entry.path)
    return total


def _unreadable(path: str) -> StepFailed:
    return StepFailed(f"Your account cannot read {path}, so it cannot be backed up. Nothing was changed.")


def _partial(backup: Path) -> Path:
    return backup.with_name(f"{backup.name}.partial")


def _back_up(sys: System, paths: Paths, folders: list[_Folder], backup: Path, version: str) -> None:
    """The folder gets its name, without .partial, when all of it is on the disk."""
    partial = _partial(backup)
    paths.backups.mkdir(parents=True, exist_ok=True)
    paths.backups.chmod(0o700)
    partial.mkdir()
    partial.chmod(0o700)
    for folder in folders:
        if folder.present and folder.as_root:
            _as_root(sys, folder, "save")
        elif folder.present:
            _copy(sys, folder.path, partial / folder.name)
    _copy_settings(sys, paths.app, partial / "settings")
    if paths.unit.exists():
        _copy(sys, paths.unit, partial / paths.unit.name)
    write_private(partial / "backup.json", json.dumps({
        "version": version,
        "folders": {f.name: {"path": str(f.path), "present": f.present} for f in folders}}, indent=2) + "\n")
    sync(sys, partial)
    os.rename(partial, backup)
    sync_folder(paths.backups)


def _copy_settings(sys: System, program: Path, target: Path) -> None:
    """Those that live in the program folder."""
    target.mkdir(mode=0o700)
    for name in (".env", "config", ".claude/agents/teamai"):
        if (program / name).exists():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            _copy(sys, program / name, target / name)


def _settings_since(backup: Path) -> Path:
    """Beside the backup: the settings of the version that is replaced, when they are kept."""
    return backup.with_name(f"{backup.name}.settings")


def _drop_unneeded_backup(sys: System, paths: Paths, journal: Journal) -> None:
    """Nothing has moved yet, so it is a copy of what is there. It goes first: it may fill the disk."""
    if not _changed(paths, journal):
        for folder in (_partial(Path(journal.backup)), Path(journal.backup)):
            delete_or_say(sys, folder)


def _read_backup(backup: Path) -> list[_Folder]:
    try:
        listed = json.loads((backup / "backup.json").read_text(encoding="utf-8"))["folders"]
        return [_Folder(name, Path(entry["path"]), entry["present"], backup) for name, entry in listed.items()]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise StepFailed(f"The backup {backup} is not complete, so it is not put back. Nothing was changed: "
                         f"{error}") from error


def _trim_backups(sys: System, paths: Paths, newest: Path) -> None:
    """Leaves this one and the latest before it. Only folders that an upgrade made count, and not those
    that the person was told of."""
    if not paths.backups.is_dir():
        return
    others = sorted((folder for folder in paths.backups.iterdir()
                     if BACKUP_NAME.fullmatch(folder.name) and folder != newest
                     and not (folder / _KEPT).exists()), reverse=True)
    whole = [folder for folder in others if folder.suffix != ".partial"]
    for folder in others:
        if folder not in whole[:KEPT_BACKUPS - newest.is_dir()]:
            delete_or_say(sys, folder)


# --- going back ---

def recover(ctx: "Ctx") -> None:
    """Puts an interrupted upgrade right. Safe to run again after a stop at any point."""
    sys, paths = ctx.sys, ctx.paths
    sys.log_may_fail = True  # TeamAI may be stopped
    journal = read_journal(paths)
    if journal is None:
        sys.say("There is no interrupted upgrade.")
    elif journal.phase == HEALTHY:
        sys.say(f"TeamAI {journal.new} already ran, so the upgrade is finished now.")
        hand_over(paths, "finish-upgrade")
    elif journal.phase == REPLACE:
        _finish_replacing(paths)
        sys.say(f"TeamAI {journal.new} is in place.")
    else:
        _drop_unneeded_backup(sys, paths, journal)
        sys.say(f"The upgrade to TeamAI {journal.new} was interrupted.")
        if _new_is_in_place(paths, journal):
            sys.say(f"Looking whether TeamAI {journal.new} works.")
            if not (problem := service.why_not_working(sys, paths)):
                _go_forward(sys, paths, journal)
                return
            sys.say(f"TeamAI {journal.new} does not work: {problem}")
        if _changed(paths, journal):
            if journal.phase != RESTORED:
                _agree_to_go_back(sys, paths, journal)
            journal.keep = True
        sys.say(f"Going back to TeamAI {journal.old}.")
        # With the files in order the installer can go on, also to a release that repairs what is wrong.
        sys.say(_go_back(ctx, journal) or f"TeamAI {journal.old} runs again.")


def _new_is_in_place(paths: Paths, journal: Journal) -> bool:
    """And nothing was put back yet."""
    return (journal.phase in (SWITCH, START) and paths.previous.exists() and paths.app.exists()
            and service.installed_version(paths) == journal.new)


def _go_forward(sys: System, paths: Paths, journal: Journal) -> None:
    if journal.operator_setup or not service.unit_is_current(paths):  # finishing then restarts TeamAI
        _ask(sys, paths)
    _write(paths, journal, HEALTHY)
    sys.say(f"TeamAI {journal.new} works, so the upgrade is finished now, and everything made since stays. The backup "
            f"from before the upgrade is in {journal.backup}.")
    hand_over(paths, "finish-upgrade")


def _agree_to_go_back(sys: System, paths: Paths, journal: Journal) -> None:
    backup = Path(journal.backup)
    moves = [f"  {folder.path} goes to {folder.work if folder.replaced.exists() else folder.replaced}"
             for folder in _read_backup(backup) if os.path.lexists(folder.path)]
    if paths.previous.exists() and paths.app.exists():
        moves.append(f"  the settings in {paths.app} go to {_settings_since(backup)}")
    sys.say(f"Going back to TeamAI {journal.old} puts back the backup from before the upgrade, {backup}. What was made "
            "or changed since is not in it. So what is there now is set aside, not deleted:\n" + "\n".join(moves))
    if not sys.yes(f"Go back to TeamAI {journal.old}?", default=False):
        raise StepFailed("Nothing was changed. The upgrade still has to be put right.")
    _ask(sys, paths)


def _changed(paths: Paths, journal: Journal) -> bool:
    """Whether a program folder has moved: from then on the new version may have started."""
    return journal.phase in (START, BACK, RESTORED) or journal.phase == SWITCH and paths.previous.exists()


def _go_back(ctx: "Ctx", journal: Journal) -> str:
    """A StepFailed says that the files are not in order yet, and leaves the journal. Otherwise the upgrade
    is over, and what this returns is why the old version does not start, or nothing."""
    sys, paths, backup = ctx.sys, ctx.paths, Path(journal.backup)
    changed = _changed(paths, journal)
    folders = _read_backup(backup) if changed else []
    resumed = journal.phase == RESTORED  # the old version may have run since, and changed its data
    if changed and not resumed:
        sys.approve("Some of the Operator's files belong to its own user, so putting them back needs administrator "
                    "rights:", [command for folder in folders if folder.as_root and folder.present
                                for action, command in folder.commands().items() if action not in ("measure", "save")])
        try:
            _put_back(sys, paths, journal, folders)
        except (StepFailed, OSError) as error:
            raise StepFailed(f"Going back to TeamAI {journal.old} was not finished: {error}\n"
                             f"Nothing was deleted. The backup is in {backup}.") from error
    ctx.state = State.load(paths)
    problem = ""
    try:
        service.start(sys, paths, keep_unit=True)
    except (StepFailed, OSError) as error:
        kept = ("Your data was not changed." if not changed else
                ("" if resumed else "Its data is as it was before the upgrade. ")
                + f"The backup from before the upgrade stays in {backup}.")
        problem = f"TeamAI {journal.old} is back in its place, but it does not start. {error}\n{kept}"
    for folder in folders:
        _clean(sys, folder, journal.keep or bool(problem))
    if _settings_since(backup).exists():
        sys.say(f"The settings as they were then are kept in {_settings_since(backup)}.")
    if not problem:
        _trim_backups(sys, paths, backup)
    elif changed:
        _mark_as_kept(sys, backup)
    _forget(paths)
    os.chdir("/")  # this program may run from there
    delete_or_say(sys, paths.next)  # the next try downloads it anew
    return problem


def _mark_as_kept(sys: System, backup: Path) -> None:
    try:
        write_private(backup / _KEPT, "The old version did not start with this. Delete it when you do not need it.\n")
    except StepFailed as error:
        sys.say(f"{error} A later upgrade may delete that backup.")


def _put_back(sys: System, paths: Paths, journal: Journal, folders: list[_Folder]) -> None:
    """The program goes first: if the computer restarts in between, the new version must not start on
    folders that are already back."""
    _write(paths, journal, BACK)
    service.stop(sys, paths)
    if paths.previous.exists():
        if paths.app.exists():
            if journal.keep:  # the next download deletes app.next
                since = _settings_since(Path(journal.backup))
                delete(since)  # one cut short
                _copy_settings(sys, paths.app, since)
                sync(sys, since)
            os.rename(paths.app, paths.next)
        os.rename(paths.previous, paths.app)
        sync_folder(paths.root)
    for folder in folders:
        if folder.present or not folder.as_root:
            _put_folder_back(sys, folder)
    unit = Path(journal.backup) / paths.unit.name
    if unit.exists():
        write_private(paths.unit, unit.read_text(encoding="utf-8"))
    _write(paths, journal, RESTORED)


def _put_folder_back(sys: System, folder: _Folder) -> None:
    """Safe to repeat. `replaced` is there once the copy is whole and the folder has moved aside."""
    if not folder.replaced.exists():
        if folder.work.exists():  # a copy cut short
            _do(sys, folder, "delete")
        if not folder.present and not folder.path.exists():
            return  # as it was; the folder above it may not be there either
        _do(sys, folder, "make")
        if folder.present:
            _do(sys, folder, "copy")
            sync(sys, folder.work)
        if folder.path.exists():
            _do(sys, folder, "aside")
    elif folder.path.exists() and folder.copy.exists() and not folder.as_root:
        # TeamAI started with the computer meanwhile, found no folder and made one.
        number = 2
        while (other := folder.work / f"replaced-{number}").exists():
            number += 1
        os.rename(folder.path, other)
    if folder.copy.exists():
        _do(sys, folder, "back")


def _do(sys: System, folder: _Folder, action: str) -> None:
    if folder.as_root:
        _as_root(sys, folder, action)
    elif action == "delete":
        delete(folder.work)
    elif action == "make":
        folder.work.mkdir(mode=0o700)
    elif action == "copy":
        _copy(sys, folder.backup / folder.name, folder.copy)
    else:
        source, target = {"aside": (folder.path, folder.replaced), "back": (folder.copy, folder.path)}[action]
        os.rename(source, target)
    if action in ("aside", "back"):  # the journal may be on another disk
        sync_folder(folder.work)
        sync_folder(folder.path.parent)


def _clean(sys: System, folder: _Folder, keep: bool) -> None:
    if not folder.work.exists():
        return
    if keep and folder.replaced.exists():
        several = len(list(folder.work.glob("replaced*"))) > 1  # see _put_folder_back
        sys.say(f"What was in {folder.path} until now is kept in {folder.work if several else folder.replaced}. "
                "Delete it when you do not need it.")
        return
    if not folder.as_root:
        delete_or_say(sys, folder.work)
        return
    try:
        sys.approve("This deletes the Operator's files that were replaced:", [folder.commands()["delete"]])
        _as_root(sys, folder, "delete")
    except (Declined, StepFailed):
        sys.say(f"{folder.work} was not deleted. It is no longer needed.")


# --- the journal ---

def read_journal(paths: Paths) -> Journal | None:
    try:
        record = json.loads(paths.journal.read_text(encoding="utf-8"))
        journal = Journal(record["from"], record["to"], record["backup"], record["phase"],
                          record["operator_setup"], record["keep"])
        texts = (journal.old, journal.new, journal.backup)
        if journal.phase not in PHASES or not all(isinstance(text, str) for text in texts):
            raise ValueError("it does not say how far the upgrade got")
        return journal
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StepFailed(f"The record of the interrupted upgrade, {paths.journal}, cannot be read, so nothing was "
                         f"changed: {error!r}") from error


def _write(paths: Paths, journal: Journal, phase: str) -> None:
    """On the disk when this returns."""
    record = {**asdict(journal), "phase": phase}
    record = {"from": record.pop("old"), "to": record.pop("new"), **record}
    write_private(paths.journal, json.dumps(record, indent=2) + "\n")
    sync_folder(paths.root)
    journal.phase = phase


def operator_is_set_up(paths: Paths, journal: Journal) -> None:
    """`finish-upgrade`, cut off after this, does not set it up again."""
    journal.operator_setup = False
    _write(paths, journal, journal.phase)


def clean_up(sys: System, paths: Paths, journal: Journal) -> None:
    """The end of an upgrade that worked. The backup holds the old settings, and nothing needs the old
    program."""
    delete_or_say(sys, paths.previous)
    _trim_backups(sys, paths, Path(journal.backup))
    _forget(paths)


def _forget(paths: Paths) -> None:
    paths.journal.unlink(missing_ok=True)
    sync_folder(paths.root)


# --- files ---

def _copy(sys: System, source: Path, target: Path) -> None:
    command = ["cp", "-a", "--reflink=auto", "-T", "--", str(source), str(target)]
    done = sys.run(mac.copy_command(source, target, share=True) if mac.HERE else command, timeout=None)
    if done.code:
        raise StepFailed(f"{source} could not be copied: {done.err.strip()}")


def _as_root(sys: System, folder: _Folder, action: str) -> None:
    done = sys.run_approved(folder.commands()[action], timeout=None)
    if done.code:
        raise StepFailed(f"The Operator's files, {folder.path}, could not be copied or moved: {done.err.strip()}")


def sync(sys: System, folder: Path) -> None:
    """What is in the folder's file system is on the disk when this returns."""
    if mac.HERE:
        try:
            mac.sync_volume(folder)
        except OSError as error:
            raise StepFailed(f"{folder} could not be written to the disk: {error.strerror}") from error
        return
    done = sys.run(["sync", "-f", str(folder)], timeout=None)
    if done.code:
        raise StepFailed(f"{folder} could not be written to the disk: {done.err.strip()}")


def sync_folder(folder: Path) -> None:
    """The same for the names in it."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        mac.flush(fd)
    finally:
        os.close(fd)


def delete(path: Path) -> None:
    """Also folders that are closed to writing."""
    if not path.exists():
        return
    path.chmod(0o700)
    for here, names, _ in os.walk(path):
        for name in names:
            if not os.path.islink(os.path.join(here, name)):
                os.chmod(os.path.join(here, name), 0o700)
    shutil.rmtree(path)


def delete_or_say(sys: System, path: Path) -> None:
    try:
        delete(path)
    except OSError as error:
        sys.say(f"{path} is no longer needed, but it could not be deleted: {error.strerror}.")
