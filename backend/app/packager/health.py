"""TeamAI hears its deployed packages: an instance is a name, the package it runs and a health secret.
Its signed failure and heartbeat posts, and its silences, become incidents; each incident wakes the
workflow's Operator and messages the owner once."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.nodes.builtin.operator import PACKAGE

log = logging.getLogger(__name__)

TICK_S = 60  # how often silence is looked for
SILENT_BEATS = 3  # missed heartbeats before an instance is silent
DEFAULT_INTERVAL_S = 300  # a package's heartbeat_s default, until its first heartbeat says otherwise
INTERVAL_MAX_S = 7 * 86400
ERROR_MAX = 8000  # what a package sends at most
NOTIFY_ERROR_CHARS = 200
ANOTHER_PACKAGE = "this health post is from another package"

Notify = Callable[[str, str], Awaitable[None]]


class InstanceExists(Exception):
    pass


class HealthRefused(ValueError):
    """A health post this instance cannot take; raised before anything is written."""


async def make_instance(state, name: str, slug: str, version: int) -> str:
    """Make the instance and its health secret; the secret is returned once and kept only in
    package-secrets.json. Raises InstanceExists when the name is taken."""
    async with state.package_instances_lock:  # the secrets file is an unlocked read-modify-write
        if not await state.run_store.package_instance_add(name, slug, version, time.time(), DEFAULT_INTERVAL_S):
            raise InstanceExists(name)
        secret = secrets.token_urlsafe(32)
        state.package_secrets.set(name, secret)
    return secret


async def delete_instance(state, name: str) -> bool:
    """False when there was no such instance."""
    async with state.package_instances_lock:
        if not await state.run_store.package_instance_delete(name):
            return False
        state.package_secrets.delete(name)
    return True


def _gist(error: str) -> str:
    """A failure's error as one bot-message line: a traceback's last line (the exception), any other
    error with its whitespace folded, cut at NOTIFY_ERROR_CHARS with an ellipsis."""
    lines = [ln.strip() for ln in error.splitlines() if ln.strip()]
    text = lines[-1] if "Traceback (most recent call last)" in error and lines else " ".join(error.split())
    return text if len(text) <= NOTIFY_ERROR_CHARS else text[: NOTIFY_ERROR_CHARS - 1] + "…"


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


FIELD_MAX = 128  # a node or run id from a package, as the wake and the bot message carry it


def _field(value: Any) -> str | None:
    """A package's node or run id, on one line and at most FIELD_MAX characters; None when absent."""
    if value is None:
        return None
    return " ".join(str(value).split())[:FIELD_MAX] or None


def _same_package(package: Any, row: dict) -> bool:
    if not isinstance(package, dict):
        return False
    version = package.get("version")
    return package.get("slug") == row["slug"] and type(version) is int and version == row["version"]


class PackageHealth:
    def __init__(self, store, wake, notify: Notify, clock: Callable[[], float] = time.time,
                 started_at: float | None = None) -> None:
        self.store = store
        self.wake = wake
        self.notify = notify
        self.clock = clock  # wall-clock epoch seconds, like last_beat_at
        self.started_at = clock() if started_at is None else started_at
        # One state change per instance at a time (a check and its write are separate awaits), and its
        # notices in order; per instance, so one hanging bot send never holds up another instance.
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def heartbeat(self, name: str, body: dict) -> None:
        """Raises HealthRefused for a heartbeat this instance cannot take; nothing is recorded then.
        The wake and the bot message go out under the lock, so the notices of one instance keep
        their order."""
        package = body.get("package")
        interval = body.get("interval_s")
        last_ok = body.get("last_ok_at")
        if not isinstance(package, dict):
            raise HealthRefused("a heartbeat names its package")
        if not _number(interval) or not 0 < interval <= INTERVAL_MAX_S:
            raise HealthRefused("a heartbeat's interval_s is a number of seconds")
        if last_ok is not None and not _number(last_ok):
            raise HealthRefused("a heartbeat's last_ok_at is a time or null")
        async with self._lock(name):
            row = await self.store.package_instance_get(name)
            if row is None:
                return
            if not _same_package(package, row):
                raise HealthRefused(ANOTHER_PACKAGE)
            fields: dict[str, Any] = {"last_beat_at": self.clock(), "interval_s": interval, "last_ok_at": last_ok}
            failure_open = row["incident_event_at"] is not None and not (
                last_ok is not None and last_ok > row["incident_event_at"])  # both the package's clock
            if row["state"] == "silent":
                # back; a failure the silence interrupted stays open until a good run after it
                fields["state"] = "failing" if failure_open else "ok"
            elif row["state"] == "failing" and not failure_open:
                fields["state"] = "ok"  # a good run since the failure: closed without a word
            if fields.get("state") == "ok":
                fields["incident_event_at"] = None
            await self.store.package_instance_update(name, **fields)
            if row["state"] == "silent":
                await self._tell(row, {"instance": name, "event": "back"},
                                 f"package {name} (v{row['version']}) is back")

    async def failure(self, name: str, body: dict) -> None:
        """Raises HealthRefused, before anything is recorded, for a failure that names another package
        than the instance's (one that names none is taken)."""
        error = str(body.get("error") or "the node failed")[:ERROR_MAX]
        run_id, node = _field(body.get("run_id")), _field(body.get("node"))
        async with self._lock(name):
            now = self.clock()
            row = await self.store.package_instance_get(name)
            if row is None:
                return
            if "package" in body and not _same_package(body["package"], row):
                raise HealthRefused(ANOTHER_PACKAGE)
            if row["state"] == "failing":  # the open incident covers it
                await self.store.package_instance_update(name, failures=row["failures"] + 1)
                return
            # from ok, or from silent: a failure post is a sign of life, and its notice is the only one
            at = body.get("at") if _number(body.get("at")) else now  # the package's clock, like last_ok_at
            await self.store.package_instance_update(name, state="failing", incident_at=now,
                                                     incident_event_at=at, failures=1, last_beat_at=now)
            value = {"instance": name, "event": "failure"}
            value |= {k: v for k, v in (("run_id", run_id), ("node", node)) if v is not None}
            value["error"] = error
            text = f"package {name} (v{row['version']}): {node or 'a node'} failed: {_gist(error)}"
            await self._tell(row, value, text)

    async def tick(self) -> None:
        """Mark silent every instance with no heartbeat for SILENT_BEATS intervals while TeamAI was up.
        Silence is timed on TeamAI's clock, from the last post received: an instance never heard from is
        never silent."""
        for listed in await self.store.package_instances_list():
            name = listed["name"]
            async with self._lock(name):  # each instance in turn, read again under its lock
                now = self.clock()
                row = await self.store.package_instance_get(name)
                if row is None or row["state"] == "silent" or row["last_beat_at"] is None:
                    continue  # a new instance is not silent before it has been heard once
                last = row["last_beat_at"]
                if now - max(last, self.started_at) <= SILENT_BEATS * row["interval_s"]:
                    continue
                fields: dict[str, Any] = {"state": "silent", "incident_at": now}
                if row["state"] == "ok":
                    fields["incident_event_at"] = None  # no failure open under this silence
                await self.store.package_instance_update(name, **fields)
                minutes = int((now - last) // 60)
                await self._tell(row, {"instance": name, "event": "silent"},
                                 f"package {name} (v{row['version']}) is silent: no heartbeat for {minutes} min")

    async def run_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad tick must not end the watch
                log.exception("package health: the silence check failed")

    async def _tell(self, row: dict, value: dict, text: str) -> None:
        """One wake to the workflow's Operator and one bot message to the owner."""
        slug = row["slug"]
        try:
            await self.wake.enqueue(slug, "", PACKAGE, None, value, await self.wake.mode(slug))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the owner is still told
            log.exception("package %s: the %s wake was not queued", row["name"], value["event"])
        await self.notify(slug, text)
