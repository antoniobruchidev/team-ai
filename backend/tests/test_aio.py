"""The shared end of a connection handler's child tasks."""
import asyncio
import gc

import anyio
import pytest

from app.aio import end_tasks


async def _forever():
    await asyncio.Event().wait()


async def test_a_childs_cancellation_stays_with_the_child():
    running, ended = asyncio.create_task(_forever()), asyncio.create_task(asyncio.sleep(0, "x"))
    await asyncio.sleep(0.01)
    await end_tasks(running, None, ended)
    assert running.cancelled() and ended.result() == "x"
    await end_tasks()
    await end_tasks(None)


async def test_it_waits_for_a_childs_own_cleanup():
    cleaned = []

    async def child():
        try:
            await _forever()
        finally:
            await asyncio.sleep(0.01)
            cleaned.append(True)

    task = asyncio.create_task(child())
    await asyncio.sleep(0)
    await end_tasks(task)
    assert cleaned == [True]


@pytest.mark.parametrize("steps", range(6))
async def test_the_callers_own_cancellation_propagates_as_its_own(steps):
    """At each point of the wait: with gather, a child's CancelledError comes out in its place."""
    loop, seen = asyncio.get_running_loop(), []

    async def caller():
        child = asyncio.create_task(_forever())
        await asyncio.sleep(0)

        def later(n):
            if n:
                loop.call_soon(later, n - 1)
            else:
                scope.cancel()

        with anyio.CancelScope() as scope:
            later(steps)
            try:
                await end_tasks(child)
                await _forever()
            except asyncio.CancelledError as exc:
                seen.append(exc.args)
                raise
        return "the scope knew its own cancel"

    assert await asyncio.wait_for(asyncio.create_task(caller()), 5) == "the scope knew its own cancel"
    assert seen and "cancel scope" in seen[0][0]


@pytest.mark.parametrize("cut_off", [False, True])
async def test_a_childs_exception_is_not_reported_as_never_retrieved(cut_off):
    reported = []
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context["message"]))

    async def child():
        try:
            await _forever()
        finally:
            await asyncio.sleep(0.01)
            raise RuntimeError("made up")

    async def caller():
        task = asyncio.create_task(child())
        await asyncio.sleep(0)
        await end_tasks(task)

    task = asyncio.create_task(caller())
    if cut_off:  # the caller is gone before its child ends
        await asyncio.sleep(0.005)
        task.cancel()
    await asyncio.wait({task})
    assert task.cancelled() is cut_off
    await asyncio.sleep(0.03)
    del task
    gc.collect()
    assert reported == []
