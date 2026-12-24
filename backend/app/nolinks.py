"""Files in folders that sandboxed code may write in, while it runs: a folder that was just looked at can be a link the
moment after. Here a path is opened folder by folder and no link is followed, whenever it was put there; what comes
after goes through the open folder, never by the path again.

Callers give a real path (os.path.realpath), which they checked: a link the owner made is resolved by then."""
from __future__ import annotations

import errno
import os
import secrets
import stat
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

FOLDER = os.O_RDONLY | os.O_DIRECTORY
PATH_MAX = 4096
HELD = 32  # folders walk() keeps open at once, beside the one it started in


def open_unlinked(path: Path | str, flags: int, mode: int = 0o600, within: int | None = None) -> int:
    """A descriptor of `path`, or of a path below the open folder `within`. OSError when there is nothing, or a link
    (ELOOP)."""
    flags |= os.O_CLOEXEC
    if within is None:
        path = os.path.abspath(path)
    if sys.platform == "darwin":
        return os.open(path, flags | os.O_NOFOLLOW_ANY, mode, dir_fd=within)
    step = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
    parts = [p for p in str(path).split("/") if p not in ("", ".")]
    if ".." in parts:
        raise OSError(errno.EINVAL, "'..' in a path", str(path))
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


@contextmanager
def folder(path: Path | str) -> Iterator[int]:
    """The open folder at `path`, for the calls that take a dir_fd."""
    fd = open_unlinked(path, FOLDER)
    try:
        yield fd
    finally:
        os.close(fd)


def make_folders(path: Path) -> None:
    """mkdir -p that goes through no link."""
    try:
        os.close(open_unlinked(path, FOLDER))
    except FileNotFoundError:
        make_folders(path.parent)
        with folder(path.parent) as up:
            try:
                os.mkdir(path.name, dir_fd=up)
            except FileExistsError:
                pass


def open_file(path: Path | str) -> BinaryIO:
    """The regular file at `path`, open for reading. OSError for anything else."""
    fd = open_unlinked(path, os.O_RDONLY | os.O_NONBLOCK)  # a FIFO would wait for a writer
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return os.fdopen(fd, "rb")


def look(name: str, within: int) -> os.stat_result | None:
    """What `name` in an open folder is, a link itself included; None when there is nothing."""
    try:
        return os.stat(name, dir_fd=within, follow_symlinks=False)
    except FileNotFoundError:
        return None


def new_file(within: int, prefix: str, suffix: str = "") -> tuple[BinaryIO, str]:
    """A new file under a name of its own in an open folder, for the owner's eyes only."""
    name = f"{prefix}{secrets.token_hex(8)}{suffix}"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=within)
    return os.fdopen(fd, "wb"), name


def drop(name: str, within: int) -> None:
    """Remove `name` from an open folder, if it is there: a link goes itself."""
    try:
        os.unlink(name, dir_fd=within)
    except FileNotFoundError:
        pass


def write_file(within: int, name: str, data: bytes, prefix: str) -> None:
    """Put `data` in place as `name` in an open folder, whole: a link there is replaced, never written through."""
    out, tmp = new_file(within, prefix)
    try:
        with out:
            out.write(data)
            os.fchmod(out.fileno(), 0o644)
        os.replace(tmp, name, src_dir_fd=within, dst_dir_fd=within)
    except BaseException:
        drop(tmp, within)
        raise


class _Level:
    """One folder on the way down in walk(): `fd` while it is open, `me` to know it again, `todo` still to enter."""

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


def walk(root: Path | str, stop: threading.Event | None = None) -> Iterator[tuple[str, os.stat_result]]:
    """(relative path, stat) of every regular file under `root`; what cannot be read, or lies deeper than a path can
    name, is left out. Each folder is opened from the one above it, so a deep tree costs no more than a flat one; at
    most HELD of them stay open, and the others are found again on the way up."""
    try:
        levels = [_Level("", open_unlinked(root, FOLDER))]
    except OSError:
        return
    top = levels[0].fd
    try:
        yield from _files(levels[0])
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
                yield from _files(below)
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


def _files(level: _Level) -> Iterator[tuple[str, os.stat_result]]:
    """The files right in the open folder of `level`; its folders go to `todo`."""
    try:
        with os.scandir(level.fd) as entries:
            for e in entries:
                path = f"{level.rel}/{e.name}" if level.rel else e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if len(os.fsencode(path)) < PATH_MAX:
                            level.todo.append(e.name)
                    elif e.is_file(follow_symlinks=False):
                        yield path, e.stat(follow_symlinks=False)
                except OSError:
                    pass
    except OSError:
        pass
