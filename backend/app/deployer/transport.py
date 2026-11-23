"""TeamAI's own SSH key, pinned host keys and the two ways to reach a deploy command: over SSH
(a remote host) and through sudo (this machine). Both run the deploy command's verbs and read its
one JSON answer. No shell is ever involved: argv lists only."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_VERB_ITEM = re.compile(r"^[A-Za-z0-9._-]+$")
SERVER_NAME = re.compile(r"[a-z][a-z0-9-]{0,15}")  # always fullmatch: `$` would let a newline through
LOCAL_COMMAND = "/usr/local/lib/teamai/teamai-deploy"
STDOUT_MAX = 2 * 1024 * 1024  # a server's answer; past it the child is killed
STDERR_MAX = 64 * 1024
TEXT_MAX = 4096  # an error or log text stored, sent or woken
_CHUNK = 65536
_CUT = " [cut]"


def clip(text: str, limit: int = TEXT_MAX) -> str:
    """`text` at most `limit` characters: a longer one is cut and says so."""
    text = str(text)
    return text if len(text) <= limit else text[: limit - len(_CUT)] + _CUT


def clip_lines(lines, limit: int = TEXT_MAX) -> list[str]:
    """The last lines that fit `limit` characters together, each clipped: the newest are kept."""
    out: list[str] = []
    total = 0
    for line in reversed([clip(str(ln), limit) for ln in lines or []]):
        if total + len(line) > limit:
            break
        out.append(line)
        total += len(line)
    return out[::-1]


class TransportError(Exception):
    pass


class HostKeyChanged(TransportError):
    pass


class _TooMuch(Exception):
    pass


@dataclass
class Result:
    code: int
    out: bytes
    err: bytes


def _check_verb(verb: list[str]) -> None:
    # ssh joins the items with spaces for the far shell, so nothing but plain words may pass.
    for item in verb:
        if not isinstance(item, str) or not _VERB_ITEM.match(item) or item.startswith("-"):
            raise ValueError(f"verb item not allowed: {item!r}")


_HOST_NAME = re.compile(r"^[A-Za-z0-9.-]+$")


def check_address(addr: str) -> str:
    """An IP literal (IPv6 bare, no brackets) or a plain host name; anything else is refused."""
    if isinstance(addr, str):
        try:
            ipaddress.ip_address(addr)
            return addr
        except ValueError:
            pass
        if _HOST_NAME.match(addr) and addr[0] not in "-.":
            return addr
    raise ValueError(f"address not allowed: {addr!r}")


def _hostport(address: str, port: int) -> str:
    return f"[{address}]:{port}" if ":" in address else f"{address}:{port}"


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


class DeployKey:
    def __init__(self, dir: Path):
        self.dir = Path(dir)
        self.private_path = self.dir / "deploy_ed25519"

    def ensure(self) -> None:
        _private_dir(self.dir)
        if not self.private_path.exists():
            try:
                proc = subprocess.run(
                    ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "teamai",
                     "-f", str(self.private_path)],
                    capture_output=True, timeout=30,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise TransportError(f"could not make the deploy key: {exc}") from exc
            if proc.returncode != 0 or not self.private_path.exists():
                raise TransportError("could not make the deploy key")
        os.chmod(self.private_path, 0o600)

    def public(self) -> str:
        return Path(str(self.private_path) + ".pub").read_text().strip()


def known_hosts_path(dir: Path, server: str) -> Path:
    """`<dir>/known_hosts/<server>`; the parent is made 0700. `server` must be a server name."""
    if not isinstance(server, str) or not SERVER_NAME.fullmatch(server):
        raise ValueError(f"server name not allowed: {server!r}")
    parent = Path(dir) / "known_hosts"
    _private_dir(parent)
    return parent / server


def write_known_hosts(path: Path, line: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(line.rstrip("\n") + "\n")
    os.chmod(path, 0o600)


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """End a child that is still running: SIGTERM, a short grace, then SIGKILL; never hangs."""
    if proc.returncode is None:
        for sig, grace in ((proc.terminate, 2.0), (proc.kill, 2.0)):
            try:
                sig()
            except ProcessLookupError:
                break
            try:
                await asyncio.wait_for(proc.wait(), grace)
                break
            except asyncio.TimeoutError:
                continue
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        transport.close()


async def _drain(stream, cap: int) -> bytes:
    buf = bytearray()
    while chunk := await stream.read(_CHUNK):
        buf += chunk
        if len(buf) > cap:
            raise _TooMuch()
    return bytes(buf)


async def _feed(proc, stdin: bytes) -> None:
    try:
        if stdin:
            proc.stdin.write(stdin)
            await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):  # the child stopped reading: its answer says why
        pass
    finally:
        try:
            proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass


async def _talk(proc, stdin: bytes) -> tuple[bytes, bytes]:
    """communicate(), with stdout read up to STDOUT_MAX and stderr up to STDERR_MAX."""
    tasks = [asyncio.ensure_future(_drain(proc.stdout, STDOUT_MAX)),
             asyncio.ensure_future(_drain(proc.stderr, STDERR_MAX)),
             asyncio.ensure_future(_feed(proc, stdin))]
    try:
        out, err, _ = await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    await proc.wait()
    return out, err


async def _exec(argv: list[str], stdin: bytes = b"", timeout: float = 600, label: str | None = None) -> Result:
    """Run `argv`; `label` names who answered in the "too much output" error (else the binary)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "LC_ALL": "C"},
        )
    except OSError as exc:
        raise TransportError(f"could not run {argv[0]}: {exc}") from exc
    try:
        out, err = await asyncio.wait_for(_talk(proc, stdin), timeout)
    except asyncio.TimeoutError:
        await asyncio.shield(_stop(proc))
        raise TransportError(f"timed out after {timeout:g} s") from None
    except _TooMuch:
        await asyncio.shield(_stop(proc))
        raise TransportError(f"{label or argv[0]} sent too much output") from None
    except BaseException:
        await asyncio.shield(_stop(proc))
        raise
    return Result(proc.returncode if proc.returncode is not None else -1, out, err)


async def scan_host_key(address: str, port: int) -> tuple[str, str]:
    address = check_address(address)
    res = await _exec(["ssh-keyscan", "-T", "10", "-t", "ed25519", "-p", str(port), address],
                      timeout=30)
    lines = [ln for ln in res.out.decode(errors="replace").splitlines()
             if ln.strip() and not ln.startswith("#")]
    if not lines:
        raise TransportError(f"no ed25519 host key from {_hostport(address, port)}")
    line = lines[0]
    fp = await _exec(["ssh-keygen", "-lf", "-"], stdin=(line + "\n").encode(), timeout=30)
    m = re.search(r"SHA256:\S+", fp.out.decode(errors="replace"))
    if fp.code != 0 or not m:
        raise TransportError(f"no ed25519 host key from {_hostport(address, port)}")
    return line, m.group(0)


class SshTransport:
    def __init__(self, key: DeployKey, address: str, port: int, known_hosts: Path, name: str | None = None):
        self.key = key
        self.address = check_address(address)
        self.port = port
        self.known_hosts = known_hosts
        self.name = name  # the server's: errors say who sent too much

    def argv(self, verb: list[str]) -> list[str]:
        return [
            "ssh", "-F", "/dev/null", "-i", str(self.key.private_path), "-p", str(self.port),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={self.known_hosts}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no",  # the pin never changes
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
            f"team-ai@{self.address}", "--", *verb,
        ]

    async def run(self, verb: list[str], stdin: bytes = b"", timeout: float = 600) -> Result:
        _check_verb(verb)
        res = await _exec(self.argv(verb), stdin, timeout, label=self.name or _hostport(self.address, self.port))
        if res.code == 255:
            err = res.err.decode(errors="replace")
            if ("Host key verification failed" in err
                    or "REMOTE HOST IDENTIFICATION HAS CHANGED" in err):
                raise HostKeyChanged(
                    f"the host key of {_hostport(self.address, self.port)} is not the one pinned")
            where = _hostport(self.address, self.port)
            tailscale = next((ln.strip() for ln in err.splitlines() if ln.startswith("tailscale:")), None)
            if tailscale:  # Tailscale SSH takes port 22 on the tailnet address: it never reaches sshd or our key
                raise TransportError(clip(
                    f"could not reach {where}: Tailscale SSH answered instead of the server's own sshd "
                    f"({tailscale}). TeamAI logs in with its key through sshd: on the server run "
                    "`tailscale set --ssh=false`, or use an address where port 22 is the server's sshd"))
            last = next((ln for ln in reversed(err.splitlines()) if ln.strip()), "")
            raise TransportError(clip(f"could not reach {where}: {last.strip()}"))
        return res


class LocalTransport:
    def argv(self, verb: list[str]) -> list[str]:
        return ["sudo", "-n", "-u", "team-ai", LOCAL_COMMAND, *verb]

    async def run(self, verb: list[str], stdin: bytes = b"", timeout: float = 600) -> Result:
        _check_verb(verb)
        res = await _exec(self.argv(verb), stdin, timeout, label="local")
        if res.code == 1 and b"a password is required" in res.err:
            raise TransportError("this machine is not set up: run Set up this machine")
        return res


def parse(result: Result) -> dict:
    try:
        data = json.loads(result.out.decode())
    except (ValueError, UnicodeDecodeError):
        data = None
    if result.code == 2 and isinstance(data, dict) and "error" in data:
        raise TransportError(clip(str(data["error"])))
    if result.code != 0 or not isinstance(data, dict):
        raise TransportError("the deploy command answered something else")
    return data
