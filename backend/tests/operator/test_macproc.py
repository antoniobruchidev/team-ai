"""Processes on macOS, where there is no /proc: the kernel's record is read right, and a wrong one is refused."""

import os
import struct
import sys

import pytest

from app.operator import macproc
from app.operator.agents import server_proc
from app.operator.mcp_server import proc_parent


def record(pid=4242, ppid=77, ruid=501, euid=0, sec=1_790_000_000, usec=123456, name=b"sudo", stat=2) -> bytes:
    raw = bytearray(macproc.SIZE)
    struct.pack_into("<qi", raw, 0, sec, usec)
    raw[36] = stat
    struct.pack_into("<i", raw, 40, pid)
    raw[243:243 + len(name)] = name
    struct.pack_into("<I", raw, 392, ruid)
    struct.pack_into("<I", raw, 420, euid)
    struct.pack_into("<i", raw, 560, ppid)
    return bytes(raw)


def test_a_record_is_read():
    assert macproc.parse(record()) == macproc.Proc(pid=4242, ppid=77, ruid=501, euid=0,
                                                   start=1_790_000_000_123_456, name="sudo", zombie=False)
    assert macproc.parse(record(stat=5)).zombie


@pytest.fixture
def mac(monkeypatch):
    """server_proc and the MCP server as on a Mac, whose kernel knows these processes."""
    table: dict[int, bytes] = {}

    def read(op: int, arg: int = 0) -> bytes:
        return b"".join(table.values()) if op == macproc.ALL else table.get(arg, b"")

    monkeypatch.setattr(macproc, "_read", read)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(server_proc, "_user_uid", lambda user: 350)
    return table


def test_the_operators_processes_are_found_below_sudo_and_its_monitor(mac):
    me = os.getuid()
    for pid, ppid, uid in ((10, 1, 0), (11, 10, 0), (12, 11, 350), (13, 12, 350), (14, 1, 350)):
        mac[pid] = record(pid=pid, ppid=ppid, ruid=me if pid == 10 else uid, euid=uid)
    assert server_proc.children(10) == [11]
    assert server_proc.user_pids(10, "harness-operator") == [12]  # the topmost, and not one of another session
    assert proc_parent(12) == 11 and proc_parent(99) is None


def test_a_reused_pid_is_not_our_server(mac):
    mac[10] = record(pid=10, ruid=os.getuid())
    start = server_proc.start_time(10)
    assert server_proc.is_our_server(10, start, "harness-operator")
    mac[10] = record(pid=10, ruid=os.getuid(), usec=123457)  # a microsecond later: another process
    assert not server_proc.is_our_server(10, start, "harness-operator")


@pytest.mark.parametrize("change", [{"ruid": 4_000_000}, {"euid": 501}, {"name": b"sleep"}, {"stat": 5}])
def test_only_a_sudo_that_the_owner_started_is_our_server(mac, change):
    good = {"pid": 10, "ruid": os.getuid(), "euid": 0, "name": b"sudo"}
    mac[10] = record(**good)
    start = server_proc.start_time(10)
    mac[10] = record(**good | change)
    assert not server_proc.is_our_server(10, start, "harness-operator")


@pytest.mark.parametrize("raw", [b"", b"\0" * 100, record(pid=11), record(pid=10) + b"\0" * 8])
def test_an_answer_that_is_not_as_known_tells_nothing(mac, raw):
    """A macOS that changes the record must not make a wrong process look like ours."""
    mac[10] = raw
    assert server_proc.start_time(10) is None and server_proc._pid_uids(10) is None
    assert server_proc._pid_uid(10) is None and server_proc._comm(10) is None and proc_parent(10) is None
    assert not server_proc.is_our_server(10, None, "harness-operator")
