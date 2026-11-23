"""The package's job queue: each accepted post is a job, kept in runs.sqlite so it outlives a restart,
and run by at most `max_runs` workers at once."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextvars import ContextVar
from typing import Any

from app.nodes.builtin.webhook_input import TYPE, given_body
from app.package.steps import prune_scratch
from app.store.runs import _TERMINAL, RunStore, _serialized

log = logging.getLogger(__name__)

RUNS_KEEP = 200  # runs kept in runs.sqlite; older ended ones are pruned after each run
INTERRUPTED = "the package stopped while this run was going"
REQUEUES_MAX = 2  # graceful-stop requeues of one job; the next stop ends it, reported
STOPPED_TOO_OFTEN = "the package was stopped 3 times while this job ran"


# The job whose run is being created: PackageRunStore writes the run's id on it in the same commit.
CURRENT_JOB: ContextVar[str | None] = ContextVar("package_current_job", default=None)


class PackageRunStore(RunStore):
    """A run created for a job is on that job from its first commit: a crash right after it still
    knows which run the job had."""

    async def _run_created(self, run_id: str) -> None:
        if (job_id := CURRENT_JOB.get()) is not None:
            await self.db.execute("UPDATE package_jobs SET run_id = ? WHERE id = ? AND run_id IS NULL", (run_id, job_id))

    @_serialized
    async def run_ids(self) -> set[str]:
        async with self.db.execute("SELECT id FROM runs") as cur:
            return {row[0] for row in await cur.fetchall()}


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
        """End the jobs a stop left running: one whose run had not ended is reported; one that never got
        a run, or whose run a graceful shutdown stopped, is queued again (its sender already had its 202).
        Then requeue the queued jobs and start the workers."""
        store = self.engine.run_store
        for job in await store.package_jobs("running"):
            if job["run_id"] is None:  # its run was never created (the id is written with the run)
                await store.package_job_set(job["id"], "queued")
                continue
            try:
                run = await store.get_run(job["run_id"])
            except KeyError:  # pruned: it had ended
                await store.package_job_set(job["id"], "done")
                continue
            if run.status == "stopped" and run.stop_reason == self.engine.manager.SHUTDOWN_REASON:
                if job["requeues"] < REQUEUES_MAX:
                    await store.package_job_requeue(job["id"])  # a new run is made for it
                else:  # a stop that keeps coming back (a restart loop) must not run it forever
                    await store.package_job_set(job["id"], "done")
                    await self.engine.report_failure(job["run_id"], None, STOPPED_TOO_OFTEN)
                continue
            await store.package_job_set(job["id"], "done")
            status = run.status
            if status == "interrupted" or status not in _TERMINAL:
                await self.engine.report_failure(job["run_id"], None, INTERRUPTED)
        for job in await store.package_jobs("queued"):
            self._queue.put_nowait(job["id"])
        self._workers = [asyncio.create_task(self._work(), name=f"package-worker-{i}")
                         for i in range(self.max_runs)]

    async def close(self) -> None:
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

    async def submit(self, body: Any, post_id: str | None = None) -> str:
        """Queue a job for this body, with its post id remembered in the same commit; the job's id.
        Raises QueueFull at the cap."""
        store = self.engine.run_store
        async with self._lock:
            if await store.package_jobs_count("queued") >= self.max_queued:
                raise QueueFull("the queue is full")
            job_id = new_job_id()
            await store.package_job_add(job_id, body, time.time(), post_id)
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
        token = CURRENT_JOB.set(job_id)  # the run's id lands on the job as the run is created
        try:
            record = await engine.manager.start(engine.workflow, types={TYPE: given_body(job["body"])})
        except Exception as exc:  # noqa: BLE001 - a run that cannot start ends its job, reported
            await store.package_job_set(job_id, "done")
            await engine.report_failure(None, None, f"the run did not start: {exc}")
            return
        finally:
            CURRENT_JOB.reset(token)
        events = engine.manager.subscribe(record.id)  # no await since start: no event is missed
        try:
            while await events.get() is not None:
                pass
        finally:
            engine.manager.unsubscribe(record.id, events)
        try:
            await store.runs_prune(RUNS_KEEP)
            engine.box_agents.prune(await store.run_ids())
            await prune_scratch(engine.home.data_dir, store)  # a pruned run's agent steps' folders go with it
        finally:
            await store.package_job_set(job_id, "done")
