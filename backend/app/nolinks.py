"""Files in folders that sandboxed code may write in, while it runs: a folder that was just looked at can be a link the
moment after, the Storage folder itself included. Here a path is opened folder by folder and no link is followed,
whenever it was put there; what comes after goes through the open folder (Folder), never by the path again.

Callers give a real path (real_path), which they checked: a link the owner made is resolved by then.
tests/test_storage_access.py fails when backend code reaches a Storage folder another way."""
from __future__ import annotations

import errno
import os
import secrets
import shutil
import stat
import sys
import threading
import unicodedata
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import BinaryIO

FOLDER = os.O_RDONLY | os.O_DIRECTORY  # to list it: this needs the right to read it
# To work in it by names: on Linux this needs no right to read it.
SEARCH = os.O_DIRECTORY | getattr(os, "O_PATH", os.O_RDONLY)
PATH_MAX = 4096
MAC = sys.platform == "darwin"
F_GETPATH = 50
NOFOLLOW_ANY = getattr(os, "O_NOFOLLOW_ANY", 0x20000000)  # a Mac's: no link anywhere on the path
TRIES = 16  # of real_path, while what it looks at changes
HELD = 32  # folders a walk keeps open at once, beside the one it started in


class PathChanged(OSError):
    """Where a path leads could not be told: something on it kept changing. Nothing may be done with that path."""

    def __init__(self, path: Path | str):
        super().__init__(errno.ESTALE, "the path keeps changing", os.fspath(path))

    def __str__(self) -> str:
        return f"{self.filename} keeps changing, so TeamAI does not use it; try again"


def real_path(path: Path | str) -> Path:
    """Where `path` leads, its links resolved, for a path on which a run may change something meanwhile. PathChanged
    when that cannot be told. os.path.realpath alone is not enough there: when a link becomes a folder during the call,
    it raises on Python 3.11 and 3.12, and later ones take the name as it is, link or not.

    On a Mac it is the path's one true spelling too. A Mac's disk takes ~/library for ~/Library, and shows the home
    folder a second time under /System/Volumes/Data: what is judged, approved and given to a run must be one text."""
    return (_looking.get() or _look)(path)


def _look(path: Path | str) -> Path:
    for _ in range(TRIES):
        try:
            found = os.path.realpath(path)
            if os.path.realpath(found) == found:  # no link is left on it
                return Path(_true_spelling(found) if MAC else found)
        except OSError:
            pass
    raise PathChanged(path)


def _true_spelling(path: str) -> str:
    """`path`, which has no link on it, as the Mac's disk names it. What is not there yet, or may not be opened, keeps
    the name given, below its folder's true one. OSError (ELOOP) when a link was put there since."""
    at, rest = path, []
    while at != "/":
        try:
            return os.path.join(_name_on_disk(at), *reversed(rest))
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise
            at, name = os.path.split(at)
            rest.append(name)
    return path


def _name_on_disk(path: str) -> str:
    """macOS's own name for what is there, opened with no link followed."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | NOFOLLOW_ANY)
    try:
        found = os.fstat(fd)
        if found.st_nlink > 1 and not stat.S_ISDIR(found.st_mode):  # macOS would give any one of its names
            raise OSError(errno.EMLINK, "a file with several names", path)
        return name_of(fd)
    finally:
        os.close(fd)


def name_of(fd: int) -> str:
    """On a Mac: where what is open as `fd` is now, in its true spelling."""
    import fcntl

    return os.fsdecode(fcntl.fcntl(fd, F_GETPATH, bytes(1024)).split(b"\0", 1)[0])


def other_spelling(path: Path | str, real: Path | str) -> bool:
    """Whether on a Mac these two may be the same name in other letters. No proof: a disk that tells capitals apart can
    have a link from one to the other. For words to the owner only."""
    def plain(p: Path | str) -> str:
        return unicodedata.normalize("NFD", os.path.normpath(p)).casefold().removeprefix("/system/volumes/data/").strip("/")

    return MAC and plain(path) == plain(real)


_looking: ContextVar[Callable[[Path | str], Path] | None] = ContextVar("looking", default=None)


@contextmanager
def one_lookup() -> Iterator[None]:
    """Inside, real_path() looks each path up once and then gives the same answer again, a PathChanged too: what is
    shown, compared, approved and used together is then one and the same folder. For code with no await in it."""
    if _looking.get() is not None:  # part of a larger one
        yield
        return
    found: dict[str, Path | PathChanged] = {}

    def once(path: Path | str) -> Path:
        key = os.fspath(path)
        if key not in found:
            try:
                found[key] = _look(path)
            except PathChanged as exc:
                found[key] = exc
        if isinstance(found[key], PathChanged):
            raise PathChanged(path)
        return found[key]

    with _look_with(once):
        yield


@contextmanager
def _look_with(how: Callable[[Path | str], Path]) -> Iterator[None]:
    token = _looking.set(how)
    try:
        yield
    finally:
        _looking.reset(token)


def as_written(path: Path | str) -> Path:
    """`path` as it is written, links and all. Only the system's own links are resolved, such as /home -> /var/home or
    macOS's /tmp: they lie where only root may write, in folders that only root may write in, so no run can have put
    them there, before or after an update. real_path() gives the same exactly when no other link lies on the path.

    On a Mac the names in those folders get their true spelling, and real_path() gives the same when the rest is spelled
    as on the disk too. The rest is not looked up: a run can change the capitals of a name, and what the owner wrote must
    stay one text whatever a run does."""
    if not os.path.isabs(path):
        return Path(os.path.normpath(path))
    left = [p for p in os.path.normpath(path).split("/") if p][::-1]
    at, links = "/", 0
    while left and links < 40 and _only_root_writes(at):
        name = left.pop()
        try:
            found = os.path.dirname(at) if name == ".." else os.path.join(at, name)
            if MAC:
                found = _own_name(found)
            if not stat.S_ISLNK(os.lstat(found).st_mode):
                at = found
                continue
            target = os.readlink(found)
        except OSError:
            left.append(name)
            break
        links += 1
        left += [p for p in target.split("/") if p not in ("", ".")][::-1]
        if target.startswith("/"):
            at = "/"
    return Path(at, *left[::-1])


def path_problem(*paths: Path | str) -> str | None:
    """Why one of these cannot be a Storage folder's path: with a line break in it, its approval could read as the
    approval of another path. The message does not repeat the path."""
    if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for p in paths for c in os.fspath(p)):
        return "the folder's path has a line break or another control character in it; rename the folder or choose another"
    return None


def _own_name(path: str) -> str:
    try:
        return _name_on_disk(path)
    except OSError:  # not ours to open: real_path() leaves it as given too
        return path


def _only_root_writes(folder: str) -> bool:
    """Whether nobody but root may change what is in this folder. False when TeamAI itself runs as root."""
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    return os.geteuid() != 0 and info.st_uid == 0 and not info.st_mode & 0o022


def nothing_looked_up():
    """Inside, real_path() gives as_written(). Only to compare texts: never to open or judge a folder."""
    return _look_with(as_written)


def open_unlinked(path: Path | str, flags: int, mode: int = 0o600, within: int | None = None) -> int:
    """A descriptor of `path`, or of a path below the open folder `within`. OSError when there is nothing, or a link
    (ELOOP)."""
    flags |= os.O_CLOEXEC
    if within is None:
        path = os.path.abspath(path)
    parts = [p for p in str(path).split("/") if p not in ("", ".")]
    if ".." in parts:
        raise OSError(errno.EINVAL, "'..' in a path", str(path))
    if sys.platform == "darwin":  # in one step, and "" is no path to it
        return os.open(path or ".", flags | NOFOLLOW_ANY, mode, dir_fd=within)
    step = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open("/" if within is None else ".", step | os.O_DIRECTORY, dir_fd=within)
    try:
        for n, name in enumerate(parts or ["."], 1):
            try:
                nxt = os.open(name, step | os.O_DIRECTORY if n < len(parts) else flags | os.O_NOFOLLOW, mode, dir_fd=fd)
            except NotADirectoryError:
                if stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise OSError(errno.ELOOP, "there is a link on the way", str(path)) from None
                raise
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


class Folder:
    """An open folder, and the one way the backend reaches what is in a Storage folder.

    It is opened once, by a real path that was checked, with no link followed; from then on everything goes through the
    open folder. What a run does to the path later (another folder or a link put there) changes nothing. The names
    given to its methods are plain names in the folder itself; `rel` is a path below it, and a link on such a path is
    followed only when it leads to something in the folder too."""

    def __init__(self, path: Path | str):
        self.path = Path(os.path.abspath(path))  # where it was when it was opened: for texts, and links that name it
        self.fd = open_unlinked(self.path, SEARCH)

    def __enter__(self) -> Folder:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def __str__(self) -> str:
        return str(self.path)

    def close(self) -> None:
        fd, self.fd = getattr(self, "fd", -1), -1
        if fd >= 0:
            os.close(fd)

    # --- paths below it

    def resolve(self, rel: str) -> str:
        """`rel` with its links resolved, as a path below the folder ("" for the folder itself). OSError when it leads
        out. Only a name to open next: what is there may change at any moment."""
        if "\0" in rel or rel.startswith("/"):
            raise OSError(errno.EINVAL, "not a path below the folder", rel)
        done: list[str] = []
        todo, links = rel.split("/")[::-1], 0
        while todo:
            name = todo.pop()
            if name in ("", "."):
                continue
            if name == "..":
                if not done:
                    raise OSError(errno.EXDEV, "it leads out of the folder", rel)
                done.pop()
                continue
            target = self._link("/".join(done), name)
            if target is None:
                done.append(name)
                continue
            links += 1
            if links > 40:
                raise OSError(errno.ELOOP, "too many links", rel)
            if target.startswith("/"):
                if not Path(target).is_relative_to(self.path):  # it may name the folder by way of a link of the owner
                    target = os.fspath(real_path(target))
                if not Path(target).is_relative_to(self.path):
                    raise OSError(errno.EXDEV, "it leads out of the folder", rel)
                done, target = [], os.fspath(Path(target).relative_to(self.path))
            todo += target.split("/")[::-1]
        return "/".join(done)

    def _link(self, parent: str, name: str) -> str | None:
        """What the link `name` in the folder `parent` below this one holds; None when it is no link, or not there."""
        try:
            fd = open_unlinked(parent or ".", SEARCH, within=self.fd)
        except FileNotFoundError:
            return None
        try:
            return os.readlink(name, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno == errno.EINVAL:
                return None
            raise
        finally:
            os.close(fd)

    def place(self, rel: str) -> str:
        """Where a new or existing entry `rel` lies: the links of the folders on the way resolved, not its own."""
        parent, _, name = rel.rstrip("/").rpartition("/")
        if name in ("", ".", "..") or "\0" in rel or rel.startswith("/"):
            raise OSError(errno.EINVAL, "not a path below the folder", rel)
        return f"{found}/{name}" if (found := self.resolve(parent)) else name

    def sub(self, rel: str, make: bool = False) -> Folder:
        """The folder at `rel` (from resolve(): no link is followed), made when missing with `make`."""
        found = Folder.__new__(Folder)
        found.path, found.fd = self.path, open_unlinked(".", SEARCH, within=self.fd)
        try:
            for name in (p for p in rel.split("/") if p not in ("", ".")):
                if make and found.look(name) is None:
                    try:
                        os.mkdir(name, dir_fd=found.fd)
                    except FileExistsError:
                        pass
                fd = open_unlinked(name, SEARCH, within=found.fd)
                found.close()
                found.path, found.fd = found.path / name, fd
        except BaseException:
            found.close()
            raise
        return found

    def open_file(self, rel: str) -> BinaryIO:
        """The regular file at `rel` (from resolve(): no link is followed), for reading. OSError for anything else."""
        fd = open_unlinked(rel or ".", os.O_RDONLY | os.O_NONBLOCK, within=self.fd)  # a FIFO would wait for a writer
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(errno.EINVAL, "not a regular file", rel)
        return os.fdopen(fd, "rb")

    # --- the names right in it

    def names(self) -> list[str]:
        fd = open_unlinked(".", FOLDER, within=self.fd)
        try:
            return os.listdir(fd)
        finally:
            os.close(fd)

    def look(self, name: str) -> os.stat_result | None:
        """What `name` is, a link itself included; None when there is nothing."""
        try:
            return os.stat(_plain(name), dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def new_file(self, prefix: str, suffix: str = "") -> tuple[BinaryIO, str]:
        """A new file under a name of its own, for the owner's eyes only."""
        name = f"{prefix}{secrets.token_hex(8)}{suffix}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        return os.fdopen(os.open(_plain(name), flags, 0o600, dir_fd=self.fd), "wb"), name

    def append(self, name: str, data: bytes) -> None:
        """Add to the file `name`, made when missing. OSError when it is a link."""
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        with os.fdopen(os.open(_plain(name), flags, 0o644, dir_fd=self.fd), "ab") as f:
            f.write(data)

    def rename(self, old: str, new: str) -> None:
        """`old` becomes `new`; a file or link of that name goes, never what the link leads to."""
        os.replace(_plain(old), _plain(new), src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def write_file(self, name: str, data: bytes, prefix: str) -> None:
        """Put `data` in place as `name`, whole: a link there is replaced, never written through."""
        out, tmp = self.new_file(prefix)
        try:
            with out:
                out.write(data)
                os.fchmod(out.fileno(), 0o644)
            self.rename(tmp, name)
        except BaseException:
            self.drop(tmp)
            raise

    def drop(self, name: str) -> bool:
        """Remove `name`, a link itself and not what it leads to; False when there was nothing."""
        try:
            os.unlink(_plain(name), dir_fd=self.fd)
            return True
        except FileNotFoundError:
            return False

    def drop_tree(self, name: str) -> None:
        """Remove the folder `name` with all that is in it, following no link."""
        shutil.rmtree(_plain(name), dir_fd=self.fd)

    def touch(self, name: str) -> None:
        os.utime(_plain(name), dir_fd=self.fd, follow_symlinks=False)

    # --- all of it

    def free(self) -> int:
        """Bytes free on its disk."""
        return shutil.disk_usage(self.fd).free

    def walk(self, stop: threading.Event | None = None, others: bool = False) -> Iterator[tuple[str, os.stat_result]]:
        """(path below it, stat) of every regular file, at any depth; with `others` also of links, sockets and such."""
        yield from _walk(self.fd, stop, others)  # not returned: this keeps the folder open as long as it goes on

    def size(self, stop: threading.Event | None = None) -> int:
        """Bytes in the files below it; ends early once `stop` is set."""
        return sum(st.st_size for _, st in self.walk(stop))


def _plain(name: str) -> str:
    """`name`, which must be one name and no path."""
    if "/" in name or name in ("", ".", ".."):
        raise OSError(errno.EINVAL, "not a plain name", name)
    return name


class StoragePath:
    """Where a Storage folder is: a real path that was checked. It is no path to the os and pathlib functions on
    purpose (they raise TypeError): between two uses of a path a run can put a link there, so open() it once, and do
    everything through the Folder."""

    __slots__ = ("_path",)

    def __init__(self, path: Path | str | StoragePath):
        self._path = path._path if isinstance(path, StoragePath) else Path(path)

    def open(self) -> Folder:
        return Folder(self._path)

    def around(self, other: StoragePath) -> bool:
        """Whether `other` is this folder or lies in it."""
        return self._path == other._path or self._path in other._path.parents

    def for_mount(self) -> Path:
        """For a sandbox Mount only: the sandbox opens it with no link followed, as Folder does."""
        return self._path

    def for_making(self) -> Path:
        """To make a managed folder that is not there yet: no run can write in the folders above it."""
        return self._path

    def __str__(self) -> str:
        return str(self._path)

    def __repr__(self) -> str:
        return f"StoragePath({str(self._path)!r})"

    def __eq__(self, other: object) -> bool:
        return self._path == (other._path if isinstance(other, StoragePath) else other)

    def __hash__(self) -> int:
        return hash(self._path)


class _Level:
    """One folder on the way down in _walk(): `fd` while it is open, `me` to know it again, `todo` still to enter."""

    __slots__ = ("rel", "fd", "me", "todo")

    def __init__(self, rel: str, fd: int):
        st = os.fstat(fd)
        self.rel, self.fd, self.me, self.todo = rel, fd, (st.st_dev, st.st_ino), []


def _reopen(level: _Level, below: int, top: int) -> int:
    """The folder of `level` again: the one above the open folder `below`, or else by its path under `top`. A run may
    have moved either since, so it must be the same folder."""
    for path, within in (("..", below), (level.rel or ".", top)):
        try:
            fd = os.open("..", FOLDER | os.O_CLOEXEC, dir_fd=within) if path == ".." else open_unlinked(path, FOLDER, within=within)
        except OSError:
            continue
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) == level.me:
            return fd
        os.close(fd)
    raise FileNotFoundError(errno.ENOENT, "the folder is gone", level.rel)


def _walk(within: int, stop: threading.Event | None, others: bool) -> Iterator[tuple[str, os.stat_result]]:
    """Folder.walk() of the open folder `within`. What cannot be read, or lies deeper than a path can name, is left
    out. Each folder is opened from the one above it, so a deep tree costs no more than a flat one; at
    most HELD of them stay open, and the others are found again on the way up."""
    try:
        levels = [_Level("", open_unlinked(".", FOLDER, within=within))]
    except OSError:
        return
    top = levels[0].fd
    try:
        yield from _files(levels[0], others)
        while levels and not (stop is not None and stop.is_set()):
            here = levels[-1]
            if here.todo:
                rel = f"{here.rel}/{here.todo[-1]}" if here.rel else here.todo[-1]
                try:
                    below = _Level(rel, open_unlinked(here.todo.pop(), FOLDER, within=here.fd))
                except OSError:
                    continue
                levels.append(below)
                if len(levels) > HELD + 1:  # the first stays open: it is `top`
                    far = levels[-HELD - 1]
                    if far.fd >= 0:
                        os.close(far.fd)
                        far.fd = -1
                yield from _files(below, others)
                continue
            levels.pop()
            try:
                while levels and levels[-1].fd < 0:
                    try:
                        levels[-1].fd = _reopen(levels[-1], here.fd, top)
                    except OSError:
                        levels.pop()  # moved away or closed to us: what is left in it cannot be read
            finally:
                if here.fd != top:
                    os.close(here.fd)
    finally:
        for level in levels:
            if level.fd not in (-1, top):
                os.close(level.fd)
        os.close(top)


def _files(level: _Level, others: bool) -> Iterator[tuple[str, os.stat_result]]:
    """The files right in the open folder of `level`; its folders go to `todo`."""
    try:
        with os.scandir(level.fd) as entries:
            for e in entries:
                path = f"{level.rel}/{e.name}" if level.rel else e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if len(os.fsencode(path)) < PATH_MAX:
                            level.todo.append(e.name)
                    elif others or e.is_file(follow_symlinks=False):
                        yield path, e.stat(follow_symlinks=False)
                except OSError:
                    pass
    except OSError:
        pass
