"""The package's job queue: each accepted post is a job, kept in runs.sqlite so it outlives a restart,
and run by at most `max_runs` workers at once."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any

from app.nodes.builtin.webhook_input import TYPE, given_body

log = logging.getLogger(__name__)

RUNS_KEEP = 200  # runs kept in runs.sqlite; older ended ones are pruned after each run
INTERRUPTED = "the package stopped while this run was going"
NOT_STARTED = "the package stopped before this job's run started"


class QueueFull(Exception):
    """As many jobs wait as the queue holds."""


def new_job_id() -> str:
    return f"j-{secrets.token_hex(6)}"


class JobQueue:
    def __init__(self, engine, max_runs: int, max_queued: int) -> None:
        self.engine = engine
        self.max_runs = max_runs
        self.max_queued = max_queued
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._lock = asyncio.Lock()  # a count and its insert, together
        self._workers: list[asyncio.Task] = []

    async def start(self) -> None:
        """Requeue the jobs still queued, end the ones a stop left running (reporting their runs),
        then start the workers."""
        store = self.engine.run_store
        for job in await store.package_jobs("running"):
            await store.package_job_set(job["id"], "done")
            await self.engine.report_failure(job["run_id"], None, INTERRUPTED if job["run_id"] else NOT_STARTED)
        for job in await store.package_jobs("queued"):
            self._queue.put_nowait(job["id"])
        self._workers = [asyncio.create_task(self._work(), name=f"package-worker-{i}")
                         for i in range(self.max_runs)]

    async def close(self) -> None:
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

    async def submit(self, body: Any) -> str:
        """Queue a job for this body; its id. Raises QueueFull at the cap."""
        store = self.engine.run_store
        async with self._lock:
            if await store.package_jobs_count("queued") >= self.max_queued:
                raise QueueFull("the queue is full")
            job_id = new_job_id()
            await store.package_job_add(job_id, body, time.time())
            self._queue.put_nowait(job_id)
        return job_id

    async def _work(self) -> None:
        while True:
            job_id = await self._queue.get()
            try:
                await self._run(job_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one job must not stop its worker
                log.exception("job %s failed", job_id)

    async def _run(self, job_id: str) -> None:
        engine, store = self.engine, self.engine.run_store
        job = await store.package_job_get(job_id)
        if job is None or job["state"] != "queued":
            return
        await store.package_job_set(job_id, "running")
        try:
            record = await engine.manager.start(engine.workflow, types={TYPE: given_body(job["body"])})
        except Exception as exc:  # noqa: BLE001 - a run that cannot start ends its job, reported
            await store.package_job_set(job_id, "done")
            await engine.report_failure(None, None, f"the run did not start: {exc}")
            return
        events = engine.manager.subscribe(record.id)  # no await since start: no event is missed
        try:
            await store.package_job_set(job_id, "running", record.id)
            while await events.get() is not None:
                pass
        finally:
            engine.manager.unsubscribe(record.id, events)
        try:
            await store.runs_prune(RUNS_KEEP)
        finally:
            await store.package_job_set(job_id, "done")
