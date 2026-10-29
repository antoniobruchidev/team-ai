"""Every GitHub Codespace TeamAI makes: created, waited for, commanded over ssh, kept awake and deleted here."""

import asyncio
import json
import os
import re
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.config import Settings
from app.github.service import EXPOSED, GitHubError, GitHubService, _clean_token
from app.tokens import _write_secret

REF = re.compile(r"^(?!.*\.\.)(?![-/])[A-Za-z0-9._/-]{1,200}$")
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
JOB = re.compile(r"^[a-z0-9-]{1,60}$")
MAX_CODESPACES = 2
START_TIMEOUT_S = 600
POLL_S = 5
IDLE_MINUTES = 30
KEEP_RETENTION_MINUTES = 1440
_NO_PUSH = "unset GITHUB_TOKEN GH_TOKEN; git config --global credential.helper ''; "

Ssh = Callable[[list[str], dict[str, str], str | None, float], Awaitable[tuple[int, str]]]


class CodespaceError(Exception):
    """A Codespace failure. The message never contains a token."""


async def _gh_ssh(argv: list[str], env: dict[str, str], stdin: str | None, timeout: float) -> tuple[int, str]:
    full_env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")} | env
    proc = await asyncio.create_subprocess_exec(
        *argv, env=full_env, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None), timeout,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise CodespaceError(f"command timed out after {timeout:g} seconds") from None
    return proc.returncode or 0, out.decode(errors="replace")


class CodespaceService:
    def __init__(
        self, settings: Settings, github: GitHubService, *, ssh: Ssh | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self._settings = settings
        self._github = github
        self._ssh = ssh or _gh_ssh
        self._clock = clock
        self._lock = asyncio.Lock()

    # --- token ---------------------------------------------------------------------------------

    @property
    def _token_file(self) -> Path:
        return self._settings.tokens_dir / "codespaces_token"

    def configure_token(self, token: str) -> None:
        try:
            token = _clean_token(token)
        except GitHubError as e:
            raise CodespaceError(str(e)) from None
        _write_secret(self._token_file, token)

    def forget_token(self) -> None:
        self._token_file.unlink(missing_ok=True)

    def token_status(self) -> dict:
        return {"separate": self._token_file.is_file()}

    def _token(self) -> str:
        try:
            try:
                raw = self._token_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raw = ""
            token = _clean_token(raw) if raw.strip() else self._github._stored_token()
        except GitHubError as e:
            raise CodespaceError(str(e)) from None
        if token is None:
            raise CodespaceError("no GitHub token configured")
        return token

    # --- registry ------------------------------------------------------------------------------

    @property
    def _registry(self) -> Path:
        return self._settings.data_dir / "codespaces.json"

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self._registry.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, dict]) -> None:
        _write_secret(self._registry, json.dumps(data))

    def now(self) -> float:
        return self._clock()

    def record(self, job: str) -> dict | None:
        return self._load().get(job)

    def jobs(self) -> list[str]:
        return list(self._load())

    def set_extra(self, job: str, **values) -> None:
        data = self._load()
        if job in data:
            data[job]["extra"] = {**data[job].get("extra", {}), **values}
            self._save(data)

    # --- GitHub --------------------------------------------------------------------------------

    async def _api(self, method: str, path: str, **kw):
        try:
            r = await self._github._request(self._token(), method, path, **kw)
        except GitHubError as e:
            raise CodespaceError(str(e)) from None
        return r

    @staticmethod
    def _json(r) -> dict:
        try:
            data = r.json()
        except ValueError:
            raise CodespaceError("GitHub sent an unreadable answer") from None
        return data if isinstance(data, dict) else {}

    async def _delete(self, name: str) -> None:
        r = await self._api("DELETE", f"/user/codespaces/{name}")
        if r.status_code // 100 != 2 and r.status_code != 404:
            raise CodespaceError(f"GitHub answered {r.status_code}")

    async def _guard(self) -> None:
        if (await self._github.status())["exposed"]:
            raise CodespaceError(EXPOSED)

    async def start(
        self, job: str, ref: str, *, machine: str, minutes: int, keep: bool = False, repo: str | None = None,
    ) -> str:
        if not JOB.match(job):
            raise CodespaceError("invalid job name")
        if not REF.match(ref):
            raise CodespaceError("invalid ref")
        if repo is not None and not REPO.match(repo):
            raise CodespaceError("invalid repo")
        await self._guard()
        if repo is None:
            try:
                repo = "/".join(await self._github.repo())
            except GitHubError as e:
                raise CodespaceError(str(e)) from None
        async with self._lock:
            data = self._load()
            if job in data:
                raise CodespaceError(f"job {job} already has a Codespace")
            if len(data) >= MAX_CODESPACES:
                raise CodespaceError(
                    f"two TeamAI Codespaces are already running: {', '.join(data)}"
                )
            r = await self._api("POST", f"/repos/{repo}/codespaces", json={
                "ref": ref, "machine": machine, "display_name": f"teamai-{job}"[:48],
                "idle_timeout_minutes": IDLE_MINUTES,
                "retention_period_minutes": KEEP_RETENTION_MINUTES if keep else 0,
            })
            if r.status_code // 100 != 2:
                raise CodespaceError(f"GitHub answered {r.status_code}")
            name = self._json(r).get("name")
            if not isinstance(name, str) or not name:
                raise CodespaceError("GitHub did not return a Codespace name")
            now = self._clock()
            data = self._load()  # finish, reap or set_extra may have written during the POST
            data[job] = {"name": name, "job": job, "created_at": now, "deadline": now + minutes * 60, "extra": {}}
            self._save(data)
        try:
            await self._wait(name)
        except BaseException:
            await self._discard(job, name)
            raise
        return name

    async def _wait(self, name: str) -> None:
        started = self._clock()
        while True:
            r = await self._api("GET", f"/user/codespaces/{name}")
            if r.status_code // 100 != 2:
                raise CodespaceError(f"GitHub answered {r.status_code}")
            if self._json(r).get("state") == "Available":
                return
            if self._clock() - started >= START_TIMEOUT_S:
                raise CodespaceError("Codespace not available within 10 minutes")
            await asyncio.sleep(POLL_S)

    async def _discard(self, job: str, name: str) -> None:
        try:
            await asyncio.shield(self._delete(name))
        except (CodespaceError, asyncio.CancelledError):
            pass  # the registry entry stays so reap retries
        else:
            data = self._load()
            data.pop(job, None)
            self._save(data)

    async def finish(self, job: str) -> None:
        rec = self.record(job)
        if rec is None:
            return
        await self._delete(rec["name"])
        data = self._load()
        data.pop(job, None)
        self._save(data)

    # --- commands ------------------------------------------------------------------------------

    async def run(
        self, name: str, command: str, *, stdin: str | None = None, timeout_s: float = 3600, push: bool = True,
    ) -> tuple[int, str]:
        await self._guard()
        token = self._token()
        if not push:
            command = _NO_PUSH + command
        argv = ["gh", "codespace", "ssh", "-c", name, "--", "bash", "-lc", shlex.quote(command)]
        try:
            code, out = await self._ssh(argv, {"GH_TOKEN": token}, stdin, timeout_s)
        except CodespaceError:
            raise
        except Exception as e:  # never format it: it may carry the environment
            raise CodespaceError(f"ssh failed ({type(e).__name__})") from None
        return code, out.replace(token, "***")

    async def gh(self, *args: str, timeout_s: float = 60) -> tuple[int, str]:
        """Run `gh <args>` on this machine with the Codespaces token (port visibility and the like)."""
        await self._guard()
        token = self._token()
        try:
            code, out = await self._ssh(["gh", *args], {"GH_TOKEN": token}, None, timeout_s)
        except CodespaceError:
            raise
        except Exception as e:
            raise CodespaceError(f"gh failed ({type(e).__name__})") from None
        return code, out.replace(token, "***")

    @staticmethod
    def _expired(rec, now: float) -> bool:
        """A missing or malformed deadline counts as expired, so one bad record cannot stop all reaping."""
        try:
            return not float(rec.get("deadline")) > now
        except (AttributeError, TypeError, ValueError):
            return True

    async def keep_awake(self) -> None:
        await self._guard()
        now = self._clock()
        for rec in self._load().values():
            if isinstance(rec, dict) and isinstance(rec.get("name"), str) and not self._expired(rec, now):
                try:
                    await self.run(rec["name"], "true", timeout_s=60)
                except CodespaceError:
                    pass

    async def reap(self, alive: Callable[[str], bool]) -> list[str]:
        now = self._clock()
        gone = []
        for job, rec in list(self._load().items()):
            if self._expired(rec, now) or not alive(job):
                try:
                    await self.finish(job)
                except CodespaceError:
                    continue
                gone.append(job)
        return gone
