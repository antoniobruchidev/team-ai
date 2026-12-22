"""Puts one part of the Operator's archive back. A program of its own, for the system's Python and with
the standard library only: uninstall.py starts it as the Operator's user, or as the person with the
Operator's group, with the archive on standard input:

    python3 -I unpack.py <folder> <part>        such as /var/lib/harness repos

The archive may be old or altered, and the Operator may have put anything at the destination. So all is
unpacked into a new folder that is closed to others, and then moved into place in whole units, each only
where nothing has its name. No link is followed on the way. A file gets no setuid or setgid.

It prints what it did as JSON: how many units were put back, and the names of those that were there
already and of the entries that were left out."""
import errno
import json
import os
import secrets
import shutil
import stat
import sys
import tarfile
from collections.abc import Iterator

STAGE = ".teamai-restore-"  # in the destination, so that moving is only a rename
NAMES = 20  # of each kind that are printed
WORK, SESSIONS = "operator", ".codex/sessions"  # the person's files; and those where each file is a unit
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Refused(Exception):
    """This entry is not unpacked."""


def entries(tar: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    """Each once. tarfile would keep them all, which for millions of files fills the memory."""
    while (member := tar.next()) is not None:
        yield member
        tar.members.clear()


class Names:
    def __init__(self) -> None:
        self.count, self.first = 0, []

    def add(self, name: str) -> None:
        self.count += 1
        if len(self.first) < NAMES:
            self.first.append(name)


def _open_folder(top: int, parts: list[str], make: int | None = None) -> int:
    """Through no link. Those that are missing are made with this mode, if it is given."""
    here = os.dup(top)
    try:
        for name in parts:
            try:
                below = os.open(name, _FOLDER, dir_fd=here)
            except FileNotFoundError:
                if make is None:
                    raise
                os.mkdir(name, 0o700, dir_fd=here)
                below = os.open(name, _FOLDER, dir_fd=here)
                os.fchmod(below, make)
            os.close(here)
            here = below
        return here
    except BaseException:
        os.close(here)
        raise


def _is_there(top: int, parts: list[str]) -> bool:
    """Or something in its way."""
    try:
        parent = _open_folder(top, parts[:-1])
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        os.lstat(parts[-1], dir_fd=parent)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(parent)


class Unpacking:
    def __init__(self, destination: int, stage: int, part: str) -> None:
        self.destination, self.stage, self.part = destination, stage, part
        self.there, self.left_out, self.restored = Names(), Names(), 0
        self.units: dict[str, bool] = {}  # whether it is there already
        self.incomplete: set[str] = set()

    def read(self, tar: tarfile.TarFile) -> None:
        for member in entries(tar):
            if not member.name.startswith(f"{self.part}/"):
                continue
            parts = member.name[len(self.part) + 1:].split("/")
            try:
                if {"", ".", ".."} & set(parts):
                    raise Refused
                if not self._skip(parts, member.isdir()):
                    self._unpack(tar, member, parts)
            except (Refused, FileExistsError, NotADirectoryError):
                self.left_out.add(member.name)
            except OSError as error:
                if error.errno not in (errno.ELOOP, errno.ENAMETOOLONG):  # ELOOP: a link on the way
                    raise
                self.left_out.add(member.name)

    def _skip(self, parts: list[str], is_folder: bool) -> bool:
        if self.part == SESSIONS:
            if is_folder or not _is_there(self.destination, parts):
                return False
            self.there.add(f"{self.part}/{'/'.join(parts)}")
            return True
        if parts[0] not in self.units:
            self.units[parts[0]] = _is_there(self.destination, parts[:1])
            if self.units[parts[0]]:
                self.there.add(f"{self.part}/{parts[0]}")
        return self.units[parts[0]]

    def _unpack(self, tar: tarfile.TarFile, member: tarfile.TarInfo, parts: list[str]) -> None:
        if not (member.isreg() or member.isdir() or member.issym() or member.islnk()):
            raise Refused
        mode = member.mode & 0o777
        if member.isdir():
            keep = member.mode & stat.S_ISGID if self.part == WORK else 0  # there the group shares files
            folder = _open_folder(self.stage, parts, 0o750)
            os.fchmod(folder, mode | 0o700 | keep)
            os.close(folder)
            return
        parent = _open_folder(self.stage, parts[:-1], 0o750)
        try:
            if member.issym():
                if self.part == WORK and not self._stays_inside(parts, member.linkname):
                    raise Refused
                os.symlink(member.linkname, parts[-1], dir_fd=parent)
            elif member.islnk():
                self._link(member.linkname, parts, parent)
            else:
                file = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                with open(file, "wb") as target:
                    shutil.copyfileobj(tar.extractfile(member), target)
                    target.flush()
                    os.fchmod(file, mode)
                    os.utime(file, (member.mtime, member.mtime))
        finally:
            os.close(parent)

    @staticmethod
    def _stays_inside(parts: list[str], target: str) -> bool:
        """In its unit. A `..` after a name could lead out through another link."""
        steps = target.split("/")
        up = next((i for i, step in enumerate(steps) if step != ".."), len(steps))
        return not target.startswith("/") and ".." not in steps[up:] and up <= len(parts) - 2

    def _link(self, target: str, parts: list[str], parent: int) -> None:
        there = target.removeprefix(f"{self.part}/").split("/")
        if not target.startswith(f"{self.part}/") or {"", ".", ".."} & set(there):
            raise Refused
        try:
            folder = _open_folder(self.stage, there[:-1])
        except FileNotFoundError:
            self.incomplete.add(parts[0])  # it is in a unit that is not unpacked
            raise Refused from None
        try:
            if not stat.S_ISREG(os.lstat(there[-1], dir_fd=folder).st_mode):
                raise Refused
            os.link(there[-1], parts[-1], src_dir_fd=folder, dst_dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            self.incomplete.add(parts[0])
            raise Refused from None
        finally:
            os.close(folder)

    def move(self) -> None:
        if self.part == SESSIONS:
            self._move_files(self.stage, self.destination, self.part)
            return
        for name in sorted(os.listdir(self.stage)):
            if name in self.incomplete:
                self.left_out.add(f"{self.part}/{name}")
            else:
                self._move(name, self.stage, self.destination, self.part)

    def _move_files(self, source: int, destination: int, shown: str) -> None:
        for name in sorted(os.listdir(source)):
            info = os.lstat(name, dir_fd=source)
            if not stat.S_ISDIR(info.st_mode):
                self._move(name, source, destination, shown)
                continue
            below = os.open(name, _FOLDER, dir_fd=source)
            try:
                into = _open_folder(destination, [name], stat.S_IMODE(info.st_mode) & 0o777)
            except OSError:
                self.there.add(f"{shown}/{name}")
            else:
                try:
                    self._move_files(below, into, f"{shown}/{name}")
                finally:
                    os.close(into)
            finally:
                os.close(below)

    def _move(self, name: str, source: int, destination: int, shown: str) -> None:
        """Neither way replaces a file, or goes through a link that has the name."""
        try:
            if _is_there(destination, [name]):
                raise FileExistsError
            if stat.S_ISDIR(os.lstat(name, dir_fd=source).st_mode):
                os.rename(name, name, src_dir_fd=source, dst_dir_fd=destination)
            else:
                os.link(name, name, src_dir_fd=source, dst_dir_fd=destination, follow_symlinks=False)
            self.restored += 1
        except (FileExistsError, NotADirectoryError):
            self.there.add(f"{shown}/{name}")


def restore(folder: str, part: str, archive) -> dict:
    top = os.open(folder, _FOLDER)
    try:
        destination = _open_folder(top, part.split("/"), 0o700)
    except OSError as error:
        raise OSError(f"{folder}/{part} cannot be used: {error.strerror}") from error
    for name in os.listdir(destination):  # from a run that was cut off
        if name.startswith(STAGE) and stat.S_ISDIR(os.lstat(name, dir_fd=destination).st_mode):
            shutil.rmtree(name, dir_fd=destination)
    name = STAGE + secrets.token_hex(8)
    os.mkdir(name, 0o700, dir_fd=destination)
    try:
        unpacking = Unpacking(destination, os.open(name, _FOLDER, dir_fd=destination), part)
        with tarfile.open(fileobj=archive, mode="r|") as tar:
            unpacking.read(tar)
        unpacking.move()
    finally:
        shutil.rmtree(name, dir_fd=destination)
    return {"restored": unpacking.restored,
            **{key: [names.count, names.first] for key, names in
               (("there", unpacking.there), ("left_out", unpacking.left_out))}}


def main() -> int:
    os.umask(0o077)
    try:
        print(json.dumps(restore(sys.argv[1], sys.argv[2], sys.stdin.buffer)))
        return 0
    except (OSError, tarfile.TarError) as error:
        print(str(error).encode("ascii", "backslashreplace").decode(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
