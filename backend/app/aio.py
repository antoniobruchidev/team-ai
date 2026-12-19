"""The shared end of a connection handler's child tasks."""

import asyncio


async def end_tasks(*tasks: asyncio.Task | None) -> None:
    """Cancel these tasks and wait until they have ended, whatever they end with. Not `gather`: a
    caller cancelled while it waits there gets a child's CancelledError in place of its own, which
    the scope that cancelled it doesn't recognise. Such a cancel also skips what follows this call,
    so do the handler's other cleanup before it."""
    live = [t for t in tasks if t is not None]
    for task in live:
        task.add_done_callback(_look)
        task.cancel()
    if live:
        await asyncio.wait(live)


def _look(task: asyncio.Task) -> None:
    """An exception nobody looked at is reported by asyncio as never retrieved."""
    if not task.cancelled():
        task.exception()
