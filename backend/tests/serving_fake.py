"""A fake service and the node that serves it, for API tests of serving runs."""

import asyncio

from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.serving.proxy import Exposure


class FakeService:
    """Never prints; exits only when stopped."""

    def __init__(self):
        self.addresses = {"address": "http://127.0.0.1:9"}
        self.exit: asyncio.Future = asyncio.get_running_loop().create_future()

    async def wait_exit(self) -> int:
        return await asyncio.shield(self.exit)

    async def stop(self) -> None:
        if not self.exit.done():
            self.exit.set_result(-15)

    async def lines(self):
        await asyncio.shield(self.exit)
        return
        yield  # an async generator with no lines


class _Cfg(BaseModel):
    port: int | None = None


class Serve(NodeType):
    """Starts a FakeService; `port` opens one loopback port to it."""
    name = "serve"
    title = "Serve"
    family = "test"
    outputs = [Port("address", "text")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        exposed = [Exposure(config.port, "machine", 9)] if config.port else []
        addresses = await ctx.services.start(ctx, FakeService(), exposed=exposed)
        return {"address": addresses["address"]}
