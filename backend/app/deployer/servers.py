"""Servers TeamAI deploys to: the wizard's steps (scan, confirm the host key, test) and the
transport for a connected one. TeamAI pins only the host key the owner confirmed: confirm writes
the line stored at scan time, never one scanned again."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import pwd
import tempfile
from pathlib import Path

from app.deployer.remote.teamai_deploy import HELPER_VERSION
from app.deployer.setup import setup_script
from app.deployer.transport import (
    SERVER_NAME, HostKeyChanged, LocalTransport, SshTransport, TransportError, _stop,
    known_hosts_path, parse, scan_host_key, write_known_hosts,
)

LOCAL = "local"
USABLE = ("connected", "setup_old")
INFO_TIMEOUT_S = 60
LOCAL_SETUP_TIMEOUT_S = 900  # the owner types a password, then packages install


class NotFound(Exception):
    pass


class Busy(Exception):
    pass


class Conflict(Exception):
    pass


def valid_name(name: object) -> bool:
    return isinstance(name, str) and bool(SERVER_NAME.fullmatch(name)) and name != LOCAL


ADDRESS = "<address>"
# An IPv4 or IPv6 literal, bare, bracketed or with a :port; checked with ipaddress before it is hidden.
_IP_LITERAL = re.compile(
    r"(?<![\w.\[])(?:\[(?P<b>[0-9A-Fa-f:.]+)\](?::\d{1,5})?"
    r"|(?P<v4>\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?"
    r"|(?P<v6>[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:\.\d{1,3}){0,3}))(?![\w\]]|[.:][0-9A-Za-z])")


def _ip(literal: str):
    try:
        return ipaddress.ip_address(literal)
    except ValueError:
        return None


def _hide_ip(m: re.Match) -> str:
    literal = m.group("b") or m.group("v4") or m.group("v6")
    whole, tail = m.group(0), ""
    ip = _ip(literal)
    if ip is None and m.group("v6"):  # "2001:db8::9: down": the trailing ':' is the sentence's, not the address's
        core = literal.rstrip(":.")
        tail, ip = whole[len(core):], _ip(core)
    if ip is None or ip.is_loopback:
        return whole
    return ADDRESS + tail


def hide_addresses(text: str, rows, ips: bool = True) -> str:
    """`text` with each server's stored address, bare, bracketed (IPv6) or with a `:port`, replaced
    by the server's name, then (`ips`) every other IP literal but loopback by `<address>`: what the
    Operator reads never holds an address."""
    for row in sorted(rows, key=lambda r: -len(str(r.get("address") or ""))):
        address = str(row.get("address") or "")
        if not address:
            continue
        a = re.escape(address)
        pattern = rf"(?<![\w-])(?<!\d\.)(?:\[{a}\]|{a})(?::\d{{1,5}})?(?![\w-]|\.\w)"
        text = re.sub(pattern, lambda _m, n=row["name"]: n, text, flags=re.IGNORECASE)
    return _IP_LITERAL.sub(_hide_ip, text) if ips else text


def hide_in(value, rows, ips: bool = True):
    """hide_addresses through every string of a JSON-like value."""
    if isinstance(value, str):
        return hide_addresses(value, rows, ips)
    if isinstance(value, list):
        return [hide_in(v, rows, ips) for v in value]
    if isinstance(value, dict):
        return {k: hide_in(v, rows, ips) for k, v in value.items()}
    return value


async def hide_for_operator(state, value, ips: bool = True):
    """`value` as the Operator may read it: every stored server's address replaced by its name and
    every other IP literal but loopback by `<address>`. `ips=False`: the names only (the owner's)."""
    return hide_in(value, await state.run_store.deploy_servers_list(), ips)


def public_row(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "host_key"}


def deploy_dir(state) -> Path:
    return state.settings.tokens_dir / "deploy"


def pin_path(state, name: str) -> Path:
    return known_hosts_path(deploy_dir(state), name)


def lock(state, name: str) -> asyncio.Lock:
    """One wizard step at a time per server: a scan cannot land between a confirm's read and write.
    `local` has its own, for this machine's setup. Any other name must be a valid server name (else
    NotFound), so a path string never adds an entry."""
    if name != LOCAL and not valid_name(name):
        raise NotFound(name)
    if not hasattr(state, "deploy_server_locks"):
        state.deploy_server_locks = {}
    return state.deploy_server_locks.setdefault(name, asyncio.Lock())


def _server_name(name: str) -> None:
    if not valid_name(name):
        raise NotFound(name)


async def _row(state, name: str) -> dict:
    row = await state.run_store.deploy_server_get(name) if valid_name(name) else None
    if row is None:
        raise NotFound(name)
    return row


def _ssh(state, row: dict, known_hosts: Path) -> SshTransport:
    return SshTransport(state.deploy_key, row["address"], row["port"], known_hosts, name=row["name"])


async def info(transport) -> dict:
    """The deploy command's `info` answer through `transport`, checked for its helper version."""
    answer = parse(await transport.run(["info"], timeout=INFO_TIMEOUT_S))
    if not isinstance(answer.get("helper"), int) or isinstance(answer.get("helper"), bool):
        raise TransportError("the deploy command answered something else")
    return answer


def _connected_state(info: dict) -> str:
    return "setup_old" if info["helper"] < HELPER_VERSION else "connected"


def local_owner() -> str:
    return pwd.getpwuid(os.getuid()).pw_name


async def script_for(state, name: str) -> str:
    """The setup script for `name` (ensures TeamAI's key); for `local`, the form for this machine."""
    if name != LOCAL:
        await _row(state, name)
    await asyncio.to_thread(state.deploy_key.ensure)
    public = state.deploy_key.public()
    return setup_script(public, local_owner=local_owner() if name == LOCAL else None)


async def scan(state, name: str) -> str:
    _server_name(name)  # before the lock: `local` and bad names add no entry
    async with lock(state, name):
        row = await _row(state, name)
        line, fingerprint = await scan_host_key(row["address"], row["port"])
        await state.run_store.deploy_server_update(name, host_key=line, fingerprint=fingerprint, state="scanned")
        return fingerprint


async def confirm(state, name: str, fingerprint: str) -> tuple[dict, dict]:
    """Pin the scanned line when `fingerprint` is the one shown, then run `info` through that pin.
    The pin goes live only once `info` answered through it; a refused one leaves no file."""
    _server_name(name)  # before the lock: `local` and bad names add no entry
    async with lock(state, name):
        row = await _row(state, name)
        if not row.get("host_key") or not row.get("fingerprint"):
            raise Conflict("scan the server's host key first")
        if fingerprint != row["fingerprint"]:
            raise Conflict("that is not the fingerprint TeamAI scanned")
        pin = pin_path(state, name)
        draft = pin.with_name(pin.name + ".draft")
        await asyncio.to_thread(write_known_hosts, draft, row["host_key"])
        try:
            answer = await info(_ssh(state, row, draft))
        except HostKeyChanged:
            draft.unlink(missing_ok=True)
            raise Conflict("the server's host key is not the one scanned: scan it again") from None
        except BaseException:
            draft.unlink(missing_ok=True)
            raise
        os.replace(draft, pin)
        await state.run_store.deploy_server_update(name, state=_connected_state(answer), helper=answer["helper"])
        return public_row(await _row(state, name)), answer


async def test(state, name: str) -> dict:
    """Run `info` through the pin; the server's state follows the answer."""
    _server_name(name)  # before the lock: `local` and bad names add no entry
    async with lock(state, name):
        row = await _row(state, name)
        if row["state"] in ("new", "scanned") or not pin_path(state, name).exists():
            raise Conflict("finish the setup first: scan and confirm the host key")
        try:
            answer = await info(_ssh(state, row, pin_path(state, name)))
        except HostKeyChanged as exc:
            await state.run_store.deploy_server_update(name, state="host_key_changed")
            return {**public_row(await _row(state, name)), "error": str(exc)}
        except TransportError as exc:
            await state.run_store.deploy_server_update(name, state="unreachable")
            return {**public_row(await _row(state, name)), "error": str(exc)}
        await state.run_store.deploy_server_update(name, state=_connected_state(answer), helper=answer["helper"])
        return {**public_row(await _row(state, name)), "info": answer}


async def local_state() -> str:
    try:
        await _info_local()
    except (TransportError, ValueError):
        return "new"
    return "connected"


async def _info_local() -> dict:
    return parse(await LocalTransport().run(["info"], timeout=15))


async def transport_for(state, name: str) -> SshTransport | LocalTransport:
    """The way to reach `name`: sudo for this machine, else SSH through its pin, only once the
    server is connected (or connected with an old setup). `local` checks no state: sudo's NOPASSWD
    rule is the gate, and LocalTransport says "not set up" when sudo asks for a password."""
    if name == LOCAL:
        return LocalTransport()
    row = await state.run_store.deploy_server_get(name) if valid_name(name) else None
    if row is None or row["state"] not in USABLE:
        raise TransportError(f"{name} is not connected")
    return _ssh(state, row, pin_path(state, name))


class NoPolkitAgent(Exception):
    pass


async def setup_local(state) -> dict:
    """Run this machine's setup script as root through pkexec (the desktop password prompt).
    One at a time: a second call while one runs raises Busy, never a second root script."""
    guard = lock(state, LOCAL)
    if guard.locked():  # no await between this check and the acquire: nothing can slip in
        raise Busy("the setup is already running")
    async with guard:
        return await _setup_local(state)


async def _setup_local(state) -> dict:
    script = await script_for(state, LOCAL)
    fd, path = tempfile.mkstemp(prefix="teamai-setup-", suffix=".sh")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(script)
        try:
            proc = await asyncio.create_subprocess_exec(
                "pkexec", "/bin/bash", path,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env={**os.environ, "LC_ALL": "C"},
            )
        except OSError as exc:
            raise NoPolkitAgent(f"could not run pkexec: {exc}") from exc
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), LOCAL_SETUP_TIMEOUT_S)
        except asyncio.TimeoutError:
            await asyncio.shield(_stop(proc))
            return {"ok": False, "output": f"timed out after {LOCAL_SETUP_TIMEOUT_S} s"}
        except BaseException:
            await asyncio.shield(_stop(proc))
            raise
    finally:
        Path(path).unlink(missing_ok=True)
    if proc.returncode in (126, 127):
        raise NoPolkitAgent("the password prompt was dismissed or no polkit agent answered")
    lines = out.decode(errors="replace").splitlines()[-20:]
    return {"ok": proc.returncode == 0, "output": "\n".join(lines)}
