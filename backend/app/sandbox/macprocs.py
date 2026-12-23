"""What the Mac sandbox asks macOS about its processes, and the guard that ends them when the backend dies.

A run is recognised by its Seatbelt profile, not by its parent or process group: every profile allows looking up
names made for that run alone, and a profile holds for everything the run starts and can never be taken off. So a
child that left its group, or whose parent has gone, is still found. Nothing here imports the app: the guard runs
this file on its own (`python -I -S macprocs.py <mark> <folder> <name start>`).
"""
from __future__ import annotations

import ctypes
import os
import shutil
import signal
import stat
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PROC_UID_ONLY = 4
PROC_PIDLISTFDS = 1
PROC_PIDTASKINFO = 4
PROC_PIDFDVNODEINFO = 1
PROC_PIDFDSOCKETINFO = 3
FDTYPE_VNODE = 1
FDTYPE_SOCKET = 2
AF_INET, AF_INET6 = 2, 30  # as macOS numbers them
FILTER_GLOBAL_NAME = 2
NOT = ".not"  # looking up <mark>.not is allowed by no profile of ours
CLEAN_ROUNDS = 5  # looks without finding a process before a run counts as gone


@dataclass(frozen=True)
class Usage:
    memory: int  # bytes, as Activity Monitor's Memory column
    threads: int
    cpu_s: float
    started: int = 0  # when, on the system's clock: tells two processes with the same number apart


class Procs:
    """The process calls of macOS (libproc and the sandbox library). OSError or AttributeError off a Mac."""

    def __init__(self) -> None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        self._list = lib.proc_listpids
        self._list.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        self._rusage = lib.proc_pid_rusage
        self._rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self._info = lib.proc_pidinfo
        self._info.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        self._fdinfo = lib.proc_pidfdinfo
        self._fdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self._check = lib.sandbox_check  # variadic: the types of the fixed arguments must be declared
        self._check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self._check.restype = ctypes.c_int
        self._by_name = FILTER_GLOBAL_NAME | ctypes.c_int.in_dll(lib, "SANDBOX_CHECK_NO_REPORT").value
        base = (ctypes.c_uint32 * 2)()
        lib.mach_timebase_info(base)
        self._tick_s = base[0] / base[1] / 1e9
        self._uid = os.getuid()
        self._room = 8192

    def pids(self) -> list[int]:
        """Every process of this user."""
        while True:
            buf = (ctypes.c_int * self._room)()
            size = self._list(PROC_UID_ONLY, self._uid, buf, ctypes.sizeof(buf))
            if size <= 0:
                raise OSError(ctypes.get_errno(), "proc_listpids failed")
            count = size // ctypes.sizeof(ctypes.c_int)
            if count < self._room:
                return [p for p in buf[:count] if p > 0]
            self._room *= 2

    def _lookup(self, pid: int, name: str) -> int:
        return self._check(pid, b"mach-lookup", self._by_name, ctypes.c_char_p(name.encode()))

    def belongs(self, pid: int, mark: str) -> bool:
        """The process runs under a profile with this mark. One without a sandbox may look up everything, so
        the second name, which none of our profiles allows, must be refused."""
        return self._lookup(pid, mark) == 0 and self._lookup(pid, mark + NOT) == 1

    def usage(self, pid: int) -> Usage | None:
        """None for a process that is gone."""
        buf = ctypes.create_string_buffer(96)  # rusage_info_v0
        if self._rusage(pid, 0, buf) != 0:
            return None
        user, system = struct.unpack_from("<QQ", buf, 16)
        memory, started = struct.unpack_from("<QQ", buf, 72)
        task = ctypes.create_string_buffer(96)  # proc_taskinfo
        threads = 1
        if self._info(pid, PROC_PIDTASKINFO, 0, task, 96) == 96:
            threads = max(1, struct.unpack_from("<i", task, 84)[0])
        return Usage(memory, threads, (user + system) * self._tick_s, started)

    def _fds(self, pid: int, wanted: int) -> list[int]:
        room = 256
        while True:
            buf = ctypes.create_string_buffer(8 * room)
            size = max(0, self._info(pid, PROC_PIDLISTFDS, 0, buf, len(buf)))
            if size < len(buf):
                break
            room *= 8
        pairs = (struct.unpack_from("<iI", buf, offset) for offset in range(0, size - 7, 8))
        return [fd for fd, kind in pairs if kind == wanted]

    def deleted_files(self, pid: int) -> dict[tuple[int, int], int]:
        """(device, inode) -> bytes on disk of the files it holds open that have no name any more."""
        found = {}
        for fd in self._fds(pid, FDTYPE_VNODE):
            info = ctypes.create_string_buffer(176)  # vnode_fdinfo: 24 bytes of the file, then its stat
            if self._fdinfo(pid, fd, PROC_PIDFDVNODEINFO, info, 176) != 176:
                continue
            device, mode, links, inode = struct.unpack_from("<IHHQ", info, 24)
            (blocks,) = struct.unpack_from("<q", info, 24 + 96)
            if links == 0 and stat.S_ISREG(mode):
                found[(device, inode)] = blocks * 512
        return found

    def exposed_ports(self, pid: int) -> set[int]:
        """The ports of its TCP and UDP sockets that are bound to an address other than the loopback's."""
        found = set()
        for fd in self._fds(pid, FDTYPE_SOCKET):
            info = ctypes.create_string_buffer(1024)  # socket_fdinfo
            if self._fdinfo(pid, fd, PROC_PIDFDSOCKETINFO, info, len(info)) < 328:
                continue
            (family,), (port,) = struct.unpack_from("<i", info, 184), struct.unpack_from("<i", info, 268)
            if family not in (AF_INET, AF_INET6) or port == 0:
                continue
            address = info.raw[312:328]
            v4 = info.raw[288] & 1 and address[:12] in (bytes(12), bytes(10) + b"\xff\xff")
            loopback = address[12] == 127 if v4 else address == bytes(15) + b"\x01"
            if not loopback:
                found.add(((port & 0xFF) << 8) | ((port >> 8) & 0xFF))  # kept in network order
        return found

    def signal(self, pid: int, number: int) -> None:
        try:
            os.kill(pid, number)
        except (ProcessLookupError, PermissionError):
            pass

    def kill_all(self, mark: str, seconds: float) -> bool:
        """SIGKILL every process with the mark until none is left; False when some still are after `seconds`.
        It looks again without a pause while it finds any: a chain of short-lived processes must be caught."""
        end = time.monotonic() + seconds
        others: set[int] = set()
        clean = rounds = 0
        while True:
            rounds += 1
            if rounds % 200 == 0:
                others.clear()  # a process number may be used again
            found = False
            for pid in self.pids():
                if pid in others:
                    continue
                if self.belongs(pid, mark):
                    self.signal(pid, signal.SIGKILL)
                    found = True
                else:
                    others.add(pid)
            clean = 0 if found else clean + 1
            if clean >= CLEAN_ROUNDS:
                return True
            if time.monotonic() >= end:
                return False
            if not found:
                others.clear()
                time.sleep(0.002)


def folder_bytes(root: Path) -> int:
    """What the files under root take on the disk, links not followed; every entry counts for at least a block."""
    total, todo = 0, [str(root)]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                        total += max(512, e.stat(follow_symlinks=False).st_blocks * 512)
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _open_up(root: Path) -> None:
    """Take off what keeps the owner from deleting the tree: closed folders, locked files, access lists."""
    if sys.platform == "darwin":
        subprocess.run(["/bin/chmod", "-RhN", str(root)], capture_output=True)

    def free(path: str, folder: bool) -> None:
        try:
            if hasattr(os, "lchflags"):
                os.lchflags(path, 0)
            if folder:
                os.chmod(path, 0o700)
        except OSError:
            pass

    free(str(root), True)
    for at, folders, files in os.walk(root):  # top down, and never through a link
        for name in folders:
            path = os.path.join(at, name)
            free(path, not os.path.islink(path))
        for name in files:
            free(os.path.join(at, name), False)


def wipe(root: Path) -> bool:
    """Delete a scratch folder whatever its code did to it. Only once none of its processes is left."""
    if root.is_symlink():
        root.unlink()
        return True
    shutil.rmtree(root, ignore_errors=True)
    if root.exists():
        _open_up(root)
        shutil.rmtree(root, ignore_errors=True)
    return not root.exists()


def scratch_folders(root: Path, start: str) -> list[Path]:
    """This user's own scratch folders whose names begin so. The folder they are in is open to every user."""
    found = []
    try:
        with os.scandir(root) as entries:
            for e in entries:
                if e.name.startswith(start) and e.is_dir(follow_symlinks=False) \
                        and e.stat(follow_symlinks=False).st_uid == os.getuid():
                    found.append(Path(e.path))
    except OSError:
        pass
    return found


def guard(mark: str, root: Path, start: str) -> None:
    """Wait until the backend that holds the other end of stdin is gone, then end its runs and their folders."""
    for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, signal.SIG_IGN)
    procs = Procs()
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    while sys.stdin.buffer.read(4096):
        pass
    for _ in range(30):
        if procs.kill_all(mark, 10):
            break
        time.sleep(1)
    for folder in scratch_folders(root, start):
        wipe(folder)


if __name__ == "__main__":
    guard(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
