"""What macOS tells about a process, without /proc: the kernel's own record of it (sysctl kern.proc), which any
user may read of any process, as `ps` shows it. Standard library only: the MCP server runs this as the
Operator's user, in an environment without the backend's packages.

The record is `struct kinfo_proc` of <sys/sysctl.h>, the same on Apple and Intel chips. An answer of another
size, or about another pid, is taken as no answer: then no process is found, and none is signalled."""

import ctypes
import struct
from dataclasses import dataclass

SIZE = 648  # of one kinfo_proc
ALL, BY_PID = 0, 1  # KERN_PROC_ALL, KERN_PROC_PID
_CTL_KERN, _KERN_PROC = 1, 14
_ZOMBIE = 5  # SZOMB


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    ruid: int
    euid: int
    start: int  # microseconds since 1970: with the pid it names one process
    name: str
    zombie: bool


def parse(raw: bytes) -> Proc | None:
    if len(raw) != SIZE:
        return None
    sec, usec = struct.unpack_from("<qi", raw, 0)  # kp_proc.p_starttime
    pid, = struct.unpack_from("<i", raw, 40)       # kp_proc.p_pid
    ruid, = struct.unpack_from("<I", raw, 392)     # kp_eproc.e_pcred.p_ruid
    euid, = struct.unpack_from("<I", raw, 420)     # kp_eproc.e_ucred.cr_uid
    ppid, = struct.unpack_from("<i", raw, 560)     # kp_eproc.e_ppid
    name = raw[243:260].split(b"\0", 1)[0].decode(errors="replace")  # kp_proc.p_comm
    return Proc(pid=pid, ppid=ppid, ruid=ruid, euid=euid, start=sec * 1_000_000 + usec, name=name,
                zombie=raw[36] == _ZOMBIE)


def _read(op: int, arg: int = 0) -> bytes:
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 4)(_CTL_KERN, _KERN_PROC, op, arg)
    for _ in range(5):  # processes that start between the two calls may need more room
        size = ctypes.c_size_t(0)
        if libc.sysctl(mib, 4, None, ctypes.byref(size), None, ctypes.c_size_t(0)):
            return b""
        size.value += 32 * SIZE
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) == 0:
            return buf.raw[:size.value]
    return b""


def info(pid: int) -> Proc | None:
    proc = parse(_read(BY_PID, pid)) if pid > 0 else None
    return proc if proc is not None and proc.pid == pid else None


def children(pid: int) -> list[int]:
    raw = _read(ALL)
    if len(raw) % SIZE:
        return []
    procs = (parse(raw[i:i + SIZE]) for i in range(0, len(raw), SIZE))
    return sorted(p.pid for p in procs if p is not None and p.ppid == pid and p.pid != pid)
