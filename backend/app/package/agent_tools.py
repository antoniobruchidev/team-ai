"""The tools a package's agent gets from its profile: `web` (fetch_url, and the provider's own web
search on Anthropic) and `files` (a scratch folder of its own)."""

from __future__ import annotations

import asyncio
import os
import stat
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

import httpcore
import httpx

from app.agents.profiles import Profile
from app.package.agent_loop import AgentTool, ToolFailed
from app.providers.base import ToolSpec
from app.sandbox.hostproxy import NotPublic, default_resolve, public_address
from app.serving.manager import machine_addresses

FETCH_TIMEOUT_S = 20.0  # the whole fetch, redirects included
FETCH_MAX_BYTES = 1024 * 1024
FETCH_MAX_CHARS = 50_000
MAX_REDIRECTS = 3
ACCEPT_ENCODING = "gzip, deflate"  # what _read_body can inflate within its cap
FILE_MAX_BYTES = 1024 * 1024
FOLDER_MAX_BYTES = 50 * 1024 * 1024
LIST_MAX = 1000
ENTRIES_MAX = 10_000  # files and folders in one step's folder
DEPTH_MAX = 16  # levels of a path in it
TEXT_TYPES = ("text/", "application/json", "application/xml", "application/xhtml+xml", "application/javascript",
              "application/rss+xml", "application/atom+xml", "+json", "+xml")

# Module-level so tests can swap them: how a name resolves, and this machine's own addresses.
resolve = default_resolve
own_addresses = machine_addresses


async def checked_address(host: str) -> str:
    """The address to connect to for `host`, once every address it resolves to is public."""
    try:
        return await public_address(host, resolve=lambda h: resolve(h), blocked=lambda: own_addresses())
    except NotPublic as refused:
        raise ToolFailed(refused.reason) from None


class _PublicOnly(httpcore.AsyncNetworkBackend):
    """Connects to the address the check passed, resolved and checked at connect time, so a name that
    resolves again to a private address (DNS rebinding) is refused. TLS keeps the URL's host (SNI and
    certificate check), and the Host header is the URL's."""

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None, socket_options=None) -> httpcore.AsyncNetworkStream:
        try:
            address = await checked_address(host)
        except ToolFailed as refused:
            raise httpcore.ConnectError(str(refused)) from None
        return await self._inner.connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                             socket_options=socket_options)

    async def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options=None):
        raise httpcore.ConnectError("unix sockets are not reached")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


_CORE_ERRORS: tuple[tuple[type[Exception], type[httpx.TransportError]], ...] = (
    (httpcore.TimeoutException, httpx.TimeoutException),
    (httpcore.ConnectError, httpx.ConnectError),
    (httpcore.NetworkError, httpx.NetworkError),
    (httpcore.ProtocolError, httpx.ProtocolError),
    (httpcore.UnsupportedProtocol, httpx.UnsupportedProtocol),
)


def _as_httpx(exc: Exception, request: httpx.Request) -> Exception:
    for core, ours in _CORE_ERRORS:
        if isinstance(exc, core):
            return ours(str(exc) or type(exc).__name__, request=request)
    return exc


class _CoreStream(httpx.AsyncByteStream):
    def __init__(self, stream, request: httpx.Request) -> None:
        self._stream = stream
        self._request = request

    async def __aiter__(self):
        try:
            async for chunk in self._stream:
                yield chunk
        except Exception as exc:  # noqa: BLE001 - mapped to httpx's errors, others raised as they are
            raise _as_httpx(exc, self._request) from exc

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            await self._stream.aclose()


class PublicTransport(httpx.AsyncBaseTransport):
    """An httpx transport whose own connection pool can only connect through _PublicOnly: nothing in
    httpx can swap the backend out from under it, so the check cannot silently go away."""

    def __init__(self) -> None:
        self._pool = httpcore.AsyncConnectionPool(ssl_context=httpx.create_ssl_context(),
                                                  network_backend=_PublicOnly())

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        core = httpcore.Request(
            method=request.method,
            url=httpcore.URL(scheme=request.url.raw_scheme, host=request.url.raw_host, port=request.url.port,
                             target=request.url.raw_path),
            headers=request.headers.raw, content=request.stream, extensions=request.extensions)
        try:
            response = await self._pool.handle_async_request(core)
        except Exception as exc:  # noqa: BLE001 - mapped to httpx's errors, others raised as they are
            raise _as_httpx(exc, request) from exc
        return httpx.Response(status_code=response.status, headers=response.headers,
                              stream=_CoreStream(response.stream, request), extensions=response.extensions)

    async def aclose(self) -> None:
        await self._pool.aclose()


def public_transport() -> PublicTransport:
    return PublicTransport()


def _check_url(url: httpx.URL) -> None:
    """https, to port 443, with no user info: what the sandbox's host proxy lets out too."""
    if url.scheme != "https":
        raise ToolFailed("only https URLs are fetched")
    if url.userinfo:
        raise ToolFailed("a URL with a user name or password is not fetched")
    if url.port not in (None, 443):
        raise ToolFailed("only port 443 is fetched")
    if not url.host:
        raise ToolFailed("the URL has no host")


def _inflater(encoding: str):
    """A zlib decompressor for the response's Content-Encoding, None for identity; ToolFailed otherwise."""
    encoding = encoding.strip().lower()
    if encoding in ("", "identity"):
        return None
    if encoding == "gzip":
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    if encoding == "deflate":
        return zlib.decompressobj(32 + zlib.MAX_WBITS)  # zlib-wrapped (the standard), or gzip
    raise ToolFailed(f"a page encoded as {encoding} is not read")


def _over() -> ToolFailed:
    return ToolFailed(f"the page is over {FETCH_MAX_BYTES // 1024} KB")


async def _read_body(response: httpx.Response) -> bytes:
    """The body as it is meant to be read, at most FETCH_MAX_BYTES: a compressed one is inflated a
    bounded piece at a time, so a small bomb never grows past the cap in memory."""
    inflater = _inflater(response.headers.get("content-encoding", ""))
    body = bytearray()

    def take(data: bytes) -> None:
        body.extend(data)
        if len(body) > FETCH_MAX_BYTES:
            raise _over()

    try:
        async for chunk in response.aiter_raw():
            if inflater is None:
                take(chunk)
                continue
            data = chunk
            while data:
                take(inflater.decompress(data, FETCH_MAX_BYTES + 1 - len(body)))
                data = inflater.unconsumed_tail
        if inflater is not None:
            take(inflater.flush(FETCH_MAX_BYTES + 1 - len(body)))
    except zlib.error as exc:
        raise ToolFailed(f"the page does not inflate: {exc}") from None
    return bytes(body)


def _is_text(content_type: str) -> bool:
    kind = content_type.split(";", 1)[0].strip().lower()
    return not kind or any(kind.startswith(t) or kind.endswith(t) for t in TEXT_TYPES)


async def fetch_url(url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str:
    try:
        target = httpx.URL(url)
    except (httpx.InvalidURL, TypeError) as exc:
        raise ToolFailed(f"not a URL: {exc}") from None
    try:
        async with asyncio.timeout(FETCH_TIMEOUT_S), httpx.AsyncClient(
                transport=transport or public_transport(), trust_env=False, follow_redirects=False,
                timeout=FETCH_TIMEOUT_S) as client:
            for hop in range(MAX_REDIRECTS + 1):
                _check_url(target)
                await checked_address(target.host)  # each hop, before a byte is sent
                headers = {"accept-encoding": ACCEPT_ENCODING}
                async with client.stream("GET", target, headers=headers) as response:
                    if response.is_redirect:
                        if hop == MAX_REDIRECTS:
                            raise ToolFailed(f"more than {MAX_REDIRECTS} redirects")
                        target = response.url.join(response.headers["location"])
                        continue
                    if not _is_text(response.headers.get("content-type", "")):
                        raise ToolFailed(f"{response.headers['content-type']} is not text")
                    body = await _read_body(response)
                    text = body.decode(response.encoding or "utf-8", errors="replace")
                    if len(text) > FETCH_MAX_CHARS:
                        text = text[:FETCH_MAX_CHARS] + f"\n[cut at {FETCH_MAX_CHARS} characters]"
                    return f"HTTP {response.status_code} {response.url}\n\n{text}"
    except TimeoutError:
        raise ToolFailed(f"the fetch took over {FETCH_TIMEOUT_S:g} s") from None
    except httpx.HTTPError as exc:
        raise ToolFailed(f"the fetch failed: {exc}") from None
    raise AssertionError("unreachable")


# ---- files, confined to the scratch folder

def _parts(path: Any) -> list[str]:
    if not isinstance(path, str) or not path.strip():
        raise ToolFailed("a path is a non-empty string")
    pure = PurePosixPath(path)
    if pure.is_absolute():
        raise ToolFailed("a path is relative to your folder, not absolute")
    parts = [p for p in pure.parts if p != "."]
    if not parts or ".." in parts:
        raise ToolFailed("a path stays inside your folder: no ..")
    if len(parts) > DEPTH_MAX:
        raise ToolFailed(f"a path is at most {DEPTH_MAX} levels deep")
    return parts


def _open_dir(scratch: Path, parts: list[str], *, make: bool) -> int:
    """A descriptor of the folder `parts` names under scratch, every level opened without following a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(scratch, flags)
    except OSError as exc:
        raise ToolFailed(f"your folder cannot be opened: {exc.strerror}") from None
    try:
        for part in parts:
            if make:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                inner = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                raise ToolFailed(f"{part} is not a folder of yours ({exc.strerror})") from None
            os.close(fd)
            fd = inner
    except BaseException:
        os.close(fd)
        raise
    return fd


def _usage(scratch: Path) -> tuple[int, int]:
    """The bytes of the regular files under scratch, and how many entries it holds (links are counted,
    never followed)."""
    total = entries = 0
    for root, dirs, files in os.walk(scratch, followlinks=False):
        entries += len(dirs) + len(files)
        for name in files:
            try:
                info = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total, entries


def _missing(scratch: Path, parts: list[str]) -> int:
    """How many of the path's levels do not exist yet (what writing it would create)."""
    here = scratch
    for i, part in enumerate(parts):
        here = here / part
        if not os.path.lexists(here):
            return len(parts) - i
    return 0


def _read(scratch: Path, path: Any) -> str:
    *folders, name = _parts(path)
    fd = _open_dir(scratch, folders, make=False)
    try:
        try:
            # O_NONBLOCK: a fifo planted in the folder must not hang the open
            f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError as exc:
            raise ToolFailed(f"{path} cannot be read ({exc.strerror})") from None
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(f).st_mode):
        os.close(f)
        raise ToolFailed(f"{path} is not a file")
    with os.fdopen(f, "rb") as handle:
        data = handle.read(FILE_MAX_BYTES + 1)
    if len(data) > FILE_MAX_BYTES:
        raise ToolFailed(f"{path} is over {FILE_MAX_BYTES // 1024} KB")
    return data.decode("utf-8", errors="replace")


def _write(scratch: Path, path: Any, text: Any) -> str:
    if not isinstance(text, str):
        raise ToolFailed("text is a string")
    data = text.encode()
    if len(data) > FILE_MAX_BYTES:
        raise ToolFailed(f"a file is at most {FILE_MAX_BYTES // 1024} KB")
    parts = _parts(path)
    *folders, name = parts
    used, entries = _usage(scratch)  # judged before anything is made
    if entries + _missing(scratch, parts) > ENTRIES_MAX:
        raise ToolFailed(f"your folder holds at most {ENTRIES_MAX} files and folders")
    try:
        before = os.lstat(scratch.joinpath(*parts))
    except FileNotFoundError:
        before = None
    except OSError as exc:
        raise ToolFailed(f"{path} cannot be written ({exc.strerror})") from None
    if before is not None and not stat.S_ISREG(before.st_mode):
        raise ToolFailed(f"{path} is not a file")
    if used - (before.st_size if before else 0) + len(data) > FOLDER_MAX_BYTES:
        raise ToolFailed(f"your folder is at most {FOLDER_MAX_BYTES // (1024 * 1024)} MB")
    fd = _open_dir(scratch, folders, make=True)
    try:
        try:
            f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
        except OSError as exc:
            raise ToolFailed(f"{path} cannot be written ({exc.strerror})") from None
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(f).st_mode):  # swapped since the check above
        os.close(f)
        raise ToolFailed(f"{path} is not a file")
    os.ftruncate(f, 0)
    with os.fdopen(f, "wb") as handle:
        handle.write(data)
    return f"wrote {len(data)} bytes to {path}"


def _list(scratch: Path) -> str:
    lines = []
    for root, dirs, files in os.walk(scratch, followlinks=False):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                lines.append(f"{os.path.relpath(full, scratch)}  {info.st_size} bytes")
            if len(lines) >= LIST_MAX:
                return "\n".join(lines + [f"[only the first {LIST_MAX} files]"])
    return "\n".join(lines) or "(no files)"


def _object(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def file_tools(scratch: Path) -> list[AgentTool]:
    async def list_files(args: dict) -> str:
        return await asyncio.to_thread(_list, scratch)

    async def read_file(args: dict) -> str:
        return await asyncio.to_thread(_read, scratch, args.get("path"))

    async def write_file(args: dict) -> str:
        return await asyncio.to_thread(_write, scratch, args.get("path"), args.get("text"))

    path = {"type": "string", "description": "relative to your folder"}
    return [
        AgentTool(ToolSpec(name="list_files", description="The files in your folder, with their sizes.",
                           input_schema=_object({}, [])), list_files),
        AgentTool(ToolSpec(name="read_file", description="A text file of your folder (at most 1 MB).",
                           input_schema=_object({"path": path}, ["path"])), read_file),
        AgentTool(ToolSpec(name="write_file",
                           description="Write a text file in your folder (1 MB a file, 50 MB in all).",
                           input_schema=_object({"path": path, "text": {"type": "string"}}, ["path", "text"])),
                  write_file),
    ]


def fetch_tool() -> AgentTool:
    async def call(args: dict) -> str:
        url = args.get("url")
        if not isinstance(url, str):
            raise ToolFailed("url is a string")
        return await fetch_url(url)

    return AgentTool(ToolSpec(
        name="fetch_url",
        description=(f"GET an https page on the public internet and read it as text (up to {MAX_REDIRECTS} "
                     f"redirects, 1 MB, the first {FETCH_MAX_CHARS} characters)."),
        input_schema=_object({"url": {"type": "string"}}, ["url"])), call)


def profile_tools(profile: Profile, scratch: Path, *, provider_kind: str) -> tuple[list[AgentTool], list[str]]:
    """The agent's tools, and the provider's own (server) tools, as its profile allows them."""
    tools: list[AgentTool] = []
    server: list[str] = []
    if "web" in profile.tools:
        tools.append(fetch_tool())
        if provider_kind == "anthropic":
            server.append("web_search")
    if "files" in profile.tools:
        tools += file_tools(scratch)
    return tools, server
